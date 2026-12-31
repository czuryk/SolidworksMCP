"""tests/stdio_session.py: a live test over stdio never leaves its server in the middle of an operation.

29.12.2026: live_face_anchor.py read the RUNNING answer of an export as its result, failed and ended with its server;
every session of the machine stood under quarantine until SolidWorks was restarted.
"""
import asyncio
import unittest
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.shared.memory import create_client_server_memory_streams

from stdio_session import ClientSession

TESTS = Path(__file__).resolve().parent


class FakeServer:
    """An export that runs for so many waits, and a worker that is busy for so many looks at the status."""

    def __init__(self, waits=0, busy=0):
        self.waits, self.busy, self.calls = waits, busy, []
        self.server = Server('fake')
        self.server.call_tool(validate_input=False)(self.answer)
        self.server.list_tools()(self.tools)

    async def tools(self):
        return [types.Tool(name=name, inputSchema={'type': 'object'})
                for name in ('export_model', 'wait_operation', 'get_executor_status')]

    async def answer(self, name, arguments):
        self.calls.append((name, arguments))
        if name == 'get_executor_status':
            self.busy -= 1
            return {'success': True, 'data': {'worker_busy': self.busy >= 0, 'pending_count': 0}}
        self.waits -= 1
        if self.waits >= 0:
            return {'success': True, 'data': {'status': 'RUNNING', 'operation_id': 'op1', 'elapsed_sec': 45., 'stage': 'x'}}
        return {'success': True, 'data': {'files': ['a.stl']}}


@asynccontextmanager
async def talking_to(fake):
    async with create_client_server_memory_streams() as (client, server), anyio.create_task_group() as group:
        group.start_soon(lambda: fake.server.run(*server, fake.server.create_initialization_options()))
        async with ClientSession(*client) as session:
            await session.initialize()
            yield session
        group.cancel_scope.cancel()


class StdioSessionTests(unittest.TestCase):
    def test_a_running_answer_is_collected(self):
        fake = FakeServer(waits=2)

        async def talk():
            async with talking_to(fake) as session:
                return (await session.call_tool('export_model', {'a': 1})).structuredContent
        answer = asyncio.run(talk())
        self.assertEqual(answer['data'], {'files': ['a.stl']})
        waited = {'operation_id': 'op1', 'wait_sec': 45}
        self.assertEqual([call for call in fake.calls if call[0] != 'get_executor_status'],
                         [('export_model', {'a': 1}), ('wait_operation', waited), ('wait_operation', waited)])

    def test_a_failed_test_waits_for_its_server(self):
        fake = FakeServer(busy=2)

        async def talk():
            async with talking_to(fake):
                raise AssertionError('the test failed')
        with self.assertRaises(BaseException) as raised:
            asyncio.run(talk())
        self.assertIn('the test failed', repr(raised.exception))
        self.assertEqual([name for name, _ in fake.calls], ['get_executor_status'] * 3)

    def test_the_live_tests_use_it(self):
        own = [path.name for path in sorted(TESTS.glob('live_*.py'))
               if 'stdio_client' in (text := path.read_text(encoding='utf-8')) and 'from stdio_session import ClientSession' not in text]
        self.assertEqual(own, [])


if __name__ == '__main__':
    unittest.main()
