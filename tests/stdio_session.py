"""The client session of the live tests that start a server of their own over stdio.

29.12.2026: an export answered RUNNING after 45 s, the test read that as the result, failed and ended. Its server ended
with it in the middle of the operation, and SolidWorks stood under quarantine for every session of the machine until it
was restarted. A session from here collects what still runs, and closes only when its server has nothing left to do.
"""
import anyio
import mcp

WAIT_SEC = 45


def _data(result):
    content = result.structuredContent
    data = content.get('data') if isinstance(content, dict) else None
    return data if isinstance(data, dict) else {}


class ClientSession(mcp.ClientSession):
    """mcp.ClientSession whose call_tool answers only finished operations."""

    async def call_tool(self, name, arguments=None, *args, **kwargs):
        result = await super().call_tool(name, arguments, *args, **kwargs)
        while _data(result).get('status') == 'RUNNING' and _data(result).get('operation_id'):
            data = _data(result)
            print(f"{name} still runs after {data.get('elapsed_sec')} s: {data.get('stage')}", flush=True)
            result = await super().call_tool('wait_operation', {'operation_id': data['operation_id'],
                                                                'wait_sec': WAIT_SEC})
        return result

    async def idle(self):
        """Wait until the server works on nothing and has nothing waiting."""
        while True:
            data = _data(await super().call_tool('get_executor_status', {}))
            if not data.get('worker_busy') and not data.get('pending_count'):
                return
            await anyio.sleep(1)

    async def __aexit__(self, *exc):
        # Also after a failed assertion or Ctrl+C; an answer that never comes means the server is gone.
        with anyio.CancelScope(shield=True):
            try:
                await self.idle()
            except (mcp.McpError, anyio.ClosedResourceError, anyio.BrokenResourceError) as error:
                print('The server does not answer any more:', error, flush=True)
        return await super().__aexit__(*exc)
