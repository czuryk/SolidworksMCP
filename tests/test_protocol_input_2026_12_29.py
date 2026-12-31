"""The transport alone holds the pipe of the client (output_router.protocol_input).

29.12.2026: an export through a fresh server stood still for 90 s without using the processor. The transport waits in a
read of the client's pipe all the time; the Fortran runtime inside scipy.interpolate, scipy.signal and scipy.stats asks
the standard input something while it loads, and Windows answered only when the next message had come.
"""
import asyncio
import io
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from solidworks_mcp.automation import output_router

ROOT = Path(__file__).resolve().parents[1]

CHILD = '''
import sys, threading, time
from solidworks_mcp.automation import output_router
stream = output_router.protocol_input()
lines = []
def read():
    for line in stream:
        lines.append(line)
reader = threading.Thread(target=read)
reader.start()
time.sleep(.3)                                  # the read waits now
def load():
    import scipy.interpolate, scipy.signal      # noqa: F401
loader = threading.Thread(target=load, daemon=True)
loader.start(); loader.join()
empty = sys.stdin.read()                        # the standard input of the process ends at once
sys.stdout.buffer.write(('loaded ' + repr(empty) + '\\n').encode()); sys.stdout.flush()
reader.join()                                   # until the client closes its end
sys.stdout.buffer.write(repr(lines).encode('utf-8')); sys.stdout.flush()
'''


class ProtocolInputTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows pipes')
    def test_a_library_loads_while_the_transport_waits_for_a_message(self):
        child = subprocess.Popen([sys.executable, '-c', CHILD], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL)
        try:
            first = []
            waiter = threading.Thread(target=lambda: first.append(child.stdout.readline()), daemon=True)
            waiter.start()
            waiter.join(60)                     # no message is sent meanwhile: without the copy it never came
            self.assertEqual(first, [b"loaded ''\n"])
            child.stdin.write('{"a": "καλημέρα"}\n'.encode('utf-8') + b'\xff\n')
            child.stdin.close()                 # the end of the pipe ends the reader, and with it the server
            self.assertEqual(child.stdout.read().decode('utf-8'), repr(['{"a": "καλημέρα"}\n', '\ufffd\n']))
            self.assertEqual(child.wait(30), 0)
        finally:
            child.kill()
            child.stdout.close()
            child.stdin.close()

    def test_without_a_real_standard_input_the_transport_goes_on_as_before(self):
        for stand_in in (None, io.StringIO('')):
            with self.subTest(stand_in=stand_in), patch.object(sys, 'stdin', stand_in), \
                    self.assertLogs(output_router.logger, 'WARNING'):
                self.assertIsNone(output_router.protocol_input())

    def test_the_server_answers_over_its_pipes(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        from solidworks_mcp import __version__

        async def talk(folder):
            parameters = StdioServerParameters(
                command=sys.executable, args=['-X', 'utf8', str(ROOT / 'solidworks_mcp_server.py')], cwd=str(ROOT),
                env={**os.environ, 'LOCALAPPDATA': folder, 'SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB': 'off'})
            async with stdio_client(parameters) as (read, write), ClientSession(read, write) as session:
                started = await session.initialize()
                tools = await session.list_tools()
                # An offline tool in a thread of the server: a program with letters outside ASCII there and back.
                answer = await session.call_tool('execute_model_code', {
                    'mode': 'analyze', 'code': "model.prism('Box', [(0, 0), (4, 0), (4, 3)], 2)   # πρίσμα"})
                return started.serverInfo.version, len(tools.tools), answer.structuredContent
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            version, tools, answer = asyncio.run(asyncio.wait_for(talk(folder), 120))
        self.assertEqual((version, tools), (__version__, 17))
        self.assertTrue(answer['success'], answer)


if __name__ == '__main__':
    unittest.main()
