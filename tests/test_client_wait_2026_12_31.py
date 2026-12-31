"""How long one call waits in the Claude desktop app, and what a client that gives
up a call teaches the server. COM-free; the state folder is a temporary one."""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import anyio
from mcp.shared.message import SessionMessage
from mcp.types import JSONRPCMessage, JSONRPCNotification, JSONRPCRequest

from solidworks_mcp import client_wait, server
from solidworks_mcp.automation.session_identity import process_parents

STORE = r'C:\Program Files\WindowsApps\Claude_20.10192.1.0_x64__pzs8sxrjxfjjc\app\claude.exe'
SITE = r'D:\Profiles\someone\AppData\Local\AnthropicClaude\app-0.12.55\claude.exe'
CODE = r'D:\Profiles\someone\AppData\Roaming\Claude\claude-code\2.1.358\claude.exe'
APP = {'name': 'local-agent-mode-solidworks', 'version': '1.0.0'}
NEW, OLD = (20, 10192, 1, 0), (19, 30000, 0, 0)
SDK_REASON = 'McpError: MCP error -32001: Request timed out'


def request(number, method, **params):
    return SessionMessage(JSONRPCMessage(JSONRPCRequest(jsonrpc='2.0', id=number, method=method, params=params)))


def notice(method, **params):
    return SessionMessage(JSONRPCMessage(JSONRPCNotification(jsonrpc='2.0', method=method, params=params)))


class State(unittest.TestCase):
    """A state folder of its own and no waiting settings of the machine."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        kept = {key: value for key, value in os.environ.items()
                if not key.startswith('SOLIDWORKS_MCP_') or 'WAIT' not in key}
        change = patch.dict('os.environ', {**kept, 'LOCALAPPDATA': folder.name}, clear=True)
        change.start()
        self.addCleanup(change.stop)

    def client(self, info, version=None):
        for change in (patch.object(server, '_client_info', return_value=info),
                       patch.object(client_wait, 'app_version', return_value=version)):
            change.start()
            self.addCleanup(change.stop)

    def waits(self):
        return server._default_wait(), server._wait_limit()


class Version(State):
    def test_it_stands_in_the_path_of_the_app(self):
        self.assertEqual(client_wait.version_in(STORE), NEW)
        self.assertEqual(client_wait.version_in(SITE), (0, 12, 55))

    def test_claude_code_is_not_the_app(self):
        for path in (CODE, r'D:\Profiles\someone\.local\bin\claude.exe', r'C:\Python311\python.exe', '', None):
            self.assertIsNone(client_wait.version_in(path), path)

    def read(self, paths):
        client_wait.app_version.cache_clear()
        self.addCleanup(client_wait.app_version.cache_clear)
        with patch.object(client_wait, 'starters', side_effect=paths if isinstance(paths, Exception) else None,
                          return_value=None if isinstance(paths, Exception) else paths):
            return client_wait.app_version()

    def test_a_launcher_may_stand_between(self):
        self.assertEqual(self.read([r'C:\Windows\py.exe', CODE, STORE]), NEW)

    def test_another_client_has_none(self):
        self.assertIsNone(self.read([r'C:\Windows\explorer.exe']))
        self.assertIsNone(self.read(OSError('no process table')))

    def test_the_programs_that_started_this_one(self):
        self.assertEqual(process_parents()[os.getpid()], os.getppid())
        paths = client_wait.starters()
        self.assertTrue(paths and os.path.isfile(paths[0]), paths)
        inside = subprocess.run([sys.executable, '-c', 'from solidworks_mcp import client_wait; print(client_wait.starters()[0])'],
                                capture_output=True, text=True, cwd=Path(__file__).parents[1], timeout=60)
        self.assertEqual(os.path.basename(inside.stdout.strip()).lower(), os.path.basename(sys.executable).lower())


class Waits(State):
    def test_an_app_that_holds_calls_waits_under_two_minutes(self):
        for version in (NEW, (19, 39161, 7, 0), (19, 39161), (21, 1)):
            self.client(APP, version)
            self.assertEqual(self.waits(), (115, 170), version)
        self.assertEqual(server._sync_wait(None), 115)
        self.assertEqual(server._sync_wait(900), 170)
        self.assertEqual(server._sync_wait(5), 5)
        note = server._client_transport()
        self.assertEqual(note['app_version'], '21.1')
        self.assertTrue(note['progress_extends_idle_timeout'])
        self.assertNotIn('call_limit_sec', note)

    def test_an_old_or_unknown_version_keeps_the_short_wait(self):
        for version in (OLD, (19, 39160, 9), (0, 12, 55), None):
            self.client(APP, version)
            self.assertEqual(self.waits(), (server.SYNC_WAIT_SEC, server.SYNC_WAIT_SEC), version)
        self.assertEqual(server._client_transport()['call_limit_sec'], 60)

    def test_other_clients_are_as_before(self):
        self.client({'name': 'codex-mcp-client', 'version': '0.9'}, NEW)
        self.assertEqual(self.waits(), (server.SYNC_WAIT_SEC, server.SYNC_WAIT_SEC))
        self.client({'name': 'claude-code', 'version': '2.1.358'}, NEW)
        self.assertEqual(self.waits(), (server.LONG_WAIT_SEC, server.MAX_WAIT_SEC))

    def test_settings_decide(self):
        self.client(APP, NEW)
        with patch.dict('os.environ', {'SOLIDWORKS_MCP_APP_WAIT_SEC': '45'}):
            self.assertEqual(self.waits(), (45, 45))
        with patch.dict('os.environ', {'SOLIDWORKS_MCP_APP_WAIT_SEC': '9999'}):
            self.assertEqual(self.waits(), (server.MAX_WAIT_SEC, server.MAX_WAIT_SEC))
        for wrong in ('', 'soon', '-5', '0', 'nan', 'inf'):
            with patch.dict('os.environ', {'SOLIDWORKS_MCP_APP_WAIT_SEC': wrong}):
                self.assertEqual(self.waits(), (115, 170), wrong)
        with patch.dict('os.environ', {'SOLIDWORKS_MCP_SYNC_WAIT_SEC': '45'}):
            self.assertEqual(self.waits(), (server.SYNC_WAIT_SEC, server.SYNC_WAIT_SEC))
        with patch.dict('os.environ', {'SOLIDWORKS_MCP_LONG_WAIT': '0'}):
            self.assertEqual(self.waits(), (server.SYNC_WAIT_SEC, server.SYNC_WAIT_SEC))
        with patch.dict('os.environ', {'SOLIDWORKS_MCP_LONG_WAIT': '1'}):
            self.assertEqual(self.waits(), (server.LONG_WAIT_SEC, server.MAX_WAIT_SEC))

    def test_the_schema_names_them(self):
        text = {tool.name: tool for tool in asyncio.run(server.list_tools())}['wait_operation'].inputSchema[
            'properties']['wait_sec']['description']
        for part in ('45', '170 (default 115)', '1200 (default 600)', 'RUNNING'):
            self.assertIn(part, text)

    def test_the_status_says_which_app_it_is(self):
        self.client(APP, NEW)
        answer = asyncio.run(server.call_tool('get_executor_status', {})).structuredContent['data']['client']
        self.assertEqual((answer['default_wait_sec'], answer['max_wait_sec'], answer['long_waits']), (115, 170, False))
        self.assertEqual(answer['transport']['app_version'], '20.10192.1.0')


class GaveUp(State):
    """A client that gives up a call for time says so in its cancellation."""

    def calls(self, info=APP):
        calls = client_wait.OpenCalls()
        calls.seen(request(0, 'initialize', clientInfo=info))
        return calls

    def cancel(self, calls, after, reason=SDK_REASON, number=7, tool='export_model'):
        with patch.object(client_wait.time, 'monotonic', return_value=1000.):
            calls.seen(request(number, 'tools/call', name=tool, arguments={}))
        with patch.object(client_wait.time, 'monotonic', return_value=1000. + after):
            return calls.seen(notice('notifications/cancelled', requestId=number, reason=reason))

    def test_a_cut_at_a_minute_brings_the_short_wait_back(self):
        self.client(APP, NEW)
        self.assertEqual(self.waits(), (115, 170))
        self.assertEqual(self.cancel(self.calls(), 60.)['after_sec'], 60)
        self.assertEqual(self.waits(), (45, 45))
        note = server._client_transport()
        self.assertEqual((note['call_limit_sec'], note['gave_up']['tool']), (60, 'export_model'))
        self.assertIn(str(client_wait.limits_file()), note['note'])
        # A later version of the app starts without that memory.
        self.client(APP, (20, 20000))
        self.assertEqual(self.waits(), (115, 170))

    def test_other_limits(self):
        self.client(APP, NEW)
        calls = self.calls()
        self.cancel(calls, 180.)
        self.assertEqual(self.waits(), (115, 135))
        self.cancel(calls, 100.)
        self.assertEqual(self.waits(), (75, 75))
        self.cancel(calls, 150.)                    # the shortest one counts
        self.assertEqual(self.waits(), (75, 75))
        self.cancel(calls, 2.)                      # a message that came late from a busy pipe
        self.assertEqual(self.waits(), (20, 20))

    def test_a_person_who_stops_a_call_changes_nothing(self):
        self.client(APP, NEW)
        calls = self.calls()
        for reason in ('AbortError: This operation was aborted', 'Error: The user stopped this', '', None):
            self.assertIsNone(self.cancel(calls, 60., reason))
        self.assertEqual(self.waits(), (115, 170))
        self.assertFalse(client_wait.limits_file().exists())

    def test_a_call_that_is_not_open_changes_nothing(self):
        calls = self.calls()
        self.assertIsNone(calls.seen(notice('notifications/cancelled', requestId=99, reason=SDK_REASON)))
        self.cancel(calls, 5., 'stopped')
        self.assertIsNone(calls.seen(notice('notifications/cancelled', requestId=7, reason=SDK_REASON)))

    def test_claude_code_with_a_short_tool_timeout(self):
        info = {'name': 'claude-code', 'version': '2.1.358'}
        self.client(info)
        self.cancel(self.calls(info), 100., 'McpError: MCP error -32001: Maximum total timeout exceeded')
        self.assertEqual(self.waits(), (75, 75))
        self.client({**info, 'version': '2.1.359'})
        self.assertEqual(self.waits(), (server.LONG_WAIT_SEC, server.MAX_WAIT_SEC))

    def test_a_damaged_file_is_no_limit_and_is_written_anew(self):
        self.client(APP, NEW)
        path = client_wait.limits_file()
        path.parent.mkdir(parents=True)
        for text in ('{', '[1]', '{"claude-app/20.10192.1.0": 5}', '{"claude-app/20.10192.1.0": {"after_sec": "x"}}'):
            path.write_text(text, encoding='utf-8')
            self.assertEqual(self.waits(), (115, 170), text)
        self.cancel(self.calls(), 60.)
        self.assertEqual(self.waits(), (45, 45))

    def test_the_file_stays_small(self):
        for number in range(client_wait.KEEP + 5):
            client_wait.remember(f'client/{number}', 60, 'export_model')
        kept = json.loads(client_wait.limits_file().read_text(encoding='utf-8'))
        self.assertEqual(len(kept), client_wait.KEEP)
        self.assertIn(f'client/{client_wait.KEEP + 4}', kept)

    def test_old_calls_do_not_pile_up(self):
        calls = self.calls()
        for number in range(1000):
            calls.seen(request(number, 'tools/call', name='get_executor_status', arguments={}))
        self.assertEqual(len(calls.calls), 256)
        self.assertIn(999, calls.calls)


class Messages(State):
    def test_the_session_gets_every_message_unchanged(self):
        async def scenario():
            send, receive = anyio.create_memory_object_stream(8)
            messages = [request(1, 'initialize', clientInfo=APP), ValueError('not a message'),
                        request(2, 'tools/call', name='export_model', arguments={'a': 1}),
                        notice('notifications/cancelled', requestId=2, reason=SDK_REASON)]
            for message in messages:
                await send.send(message)
            await send.aclose()
            calls = client_wait.OpenCalls()
            async with client_wait.Watched(receive, calls) as stream:
                got = [message async for message in stream]
            return messages, got, calls
        sent, got, calls = asyncio.run(scenario())
        self.assertEqual([id(item) for item in got], [id(item) for item in sent])
        self.assertEqual((calls.client, calls.calls), (APP, {}))        # each was read on its way

    def test_a_message_that_cannot_be_read_still_arrives(self):
        class Broken:
            def seen(self, message):
                raise RuntimeError('no')

        async def scenario():
            send, receive = anyio.create_memory_object_stream(1)
            await send.send(request(1, 'ping'))
            await send.aclose()
            async with client_wait.Watched(receive, Broken()) as stream:
                return [message async for message in stream]
        self.assertEqual(len(asyncio.run(scenario())), 1)


class Server(State):
    """The real server process over stdio; only tools without SolidWorks, a state folder of its own."""

    def talk(self, talk):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        from mcp.types import Implementation

        async def scenario():
            root = Path(__file__).parents[1]
            parameters = StdioServerParameters(command=sys.executable, args=['-u', str(root / 'solidworks_mcp_server.py')],
                                               env=dict(os.environ), cwd=root)
            async with stdio_client(parameters) as (reader, writer):
                async with ClientSession(reader, writer, client_info=Implementation(
                        name='local-agent-mode-test', version='1.0.0')) as session:
                    await session.initialize()
                    return await talk(session, writer)
        return asyncio.run(scenario())

    @staticmethod
    async def state(session):
        answer = await session.call_tool('get_executor_status', {})
        return answer.structuredContent['data']['client']

    def test_a_call_given_up_is_remembered_by_the_next_server(self):
        os.environ['SOLIDWORKS_MCP_LONG_WAIT'] = '1'        # the version of the app does not matter for this
        slow = ('for i in range(40):\n    r = 6 + .001*i\n'
                '    rod = model.revolve("Rod"+str(i), [(0, r), (40, r)], center_xz=(20*i, 0))\n'
                '    model.thread("T"+str(i), rod, radius=r, pitch=1.5, length=30, depth=.6, center=(20*i, 5, 0))\n')

        async def first(session, writer):
            before = await self.state(session)
            started = time.monotonic()
            await writer.send(request(9001, 'tools/call', name='execute_model_code',
                                      arguments={'mode': 'analyze', 'code': slow}))
            await anyio.sleep(1.5)
            await writer.send(notice('notifications/cancelled', requestId=9001, reason=SDK_REASON))
            spent = time.monotonic() - started
            return before, spent, await self.state(session)

        async def second(session, writer):
            return await self.state(session)

        before, spent, after = self.talk(first)
        self.assertEqual(before['max_wait_sec'], server.MAX_WAIT_SEC)
        given_up = after['transport']['gave_up']
        self.assertEqual(given_up['tool'], 'execute_model_code')
        self.assertAlmostEqual(given_up['after_sec'], spent, delta=1)
        self.assertEqual((after['default_wait_sec'], after['max_wait_sec']), (20, 20))
        self.assertEqual(self.talk(second)['transport']['gave_up'], given_up)


if __name__ == '__main__':
    unittest.main()
