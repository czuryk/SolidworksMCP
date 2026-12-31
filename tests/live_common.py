"""Shared pieces of the live tests: the server dispatcher in this
process (its own STA executor, the code on disk), RUNNING answers collected, scripts through execute_python, the
active document read back, and the test parts closed before and after."""
import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from solidworks_mcp import server  # noqa: E402

CLOSE = """import json
from solidworks_mcp.automation.com_utils import com_get
# Every path first: closing an assembly also closes the parts only it holds, and their objects answer no more.
docs = list(com_get(sw, 'GetDocuments', default=None) or [])
paths = [str(com_get(doc, 'GetPathName', default='') or '') for doc in docs]
closed = [path for path in paths if path.lower().startswith(%r)]
closed.sort(key=lambda path: not path.lower().endswith('.sldasm'))
for path in closed:
    # By path: two open documents of one file name (other folders) made CloseDoc(title) close the other one.
    sw.CloseDoc(path)
print(json.dumps(closed))
"""
ACTIVE = """import json
from solidworks_mcp.automation.com_utils import com_get
active = sw.ActiveDoc
print(json.dumps(str(com_get(active, 'GetPathName') or '') if active is not None else None))
"""


# 6.46.0rc68: a live test holds the session lease while it runs, so no parallel session builds beside it.
LEASE = {}


def leased(name, arguments):
    """arguments with the token of the lease of this test: without it the call is refused (SESSION_LEASED)."""
    if LEASE.get('token') and name != 'restart_solidworks' and 'lease_token' not in arguments:
        return {**arguments, 'lease_token': LEASE['token']}
    return arguments


async def once(name, arguments):
    """One tool call as it answers, RUNNING and QUEUED not collected: for a call that is meant to hang."""
    return await server._dispatch_tool(name, leased(name, arguments))


async def call(name, arguments, quiet=False):
    """(structured result, wall seconds, text) of one tool call, RUNNING and QUEUED answers collected."""
    started = time.perf_counter()
    rendered = await once(name, arguments)
    result = rendered.structuredContent if hasattr(rendered, 'structuredContent') else None
    while result and result.get('success') and (result.get('data') or {}).get('status') in ('RUNNING', 'QUEUED'):
        rendered = await server._dispatch_tool('wait_operation', {'operation_id': result['data']['operation_id'],
                                                                  'wait_sec': 45})
        result = rendered.structuredContent
    text = rendered.content[0].text if getattr(rendered, 'content', None) else ''
    if not quiet:
        print(name, (result or {}).get('success'), round(time.perf_counter() - started, 1), 's',
              text[:200].replace('\n', ' '), flush=True)
    return result or {}, round(time.perf_counter() - started, 2), text


async def expert(name, arguments, quiet=False):
    return await call('expert_tools', {'action': 'call', 'name': name, 'arguments': arguments}, quiet)


async def python(code, quiet=True):
    """The last stdout line of a script, read as JSON."""
    result, _, text = await expert('execute_python', {'code': code}, quiet)
    assert result.get('success'), text[:3000]
    data = result.get('data') or {}
    # A long output comes clipped, the whole text is in the file the answer names.
    printed = Path(data['stdout_path']).read_text(encoding='utf-8') if data.get('stdout_path') else data.get('stdout', '')
    return json.loads(printed.strip().splitlines()[-1])


async def active_path():
    return await python(ACTIVE)


def same_path(a, b):
    return a is not None and b is not None and str(Path(a).resolve()).lower() == str(Path(b).resolve()).lower()


def run(main, doc):
    """argparse --output (a new folder), then main(output, report, save) with the parts under it closed around."""
    parser = argparse.ArgumentParser(description=doc, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', required=True, help='New folder; must not exist')
    args = parser.parse_args()
    output = Path(args.output).resolve()
    if output.exists():
        raise SystemExit('Output folder already exists: ' + str(output))
    output.mkdir(parents=True)
    report = {'started_at': time.time()}

    def save():
        (output / 'report.json').write_text(json.dumps(report, indent=2, default=str), encoding='utf-8')

    async def guarded():
        prefix = str(output).lower()
        lease = (await expert('session_lease', {'action': 'acquire', 'label': 'live test ' + Path(sys.argv[0]).stem,
                                                'ttl_sec': 1800, 'wait_sec': 30}, quiet=True))[0]
        if not lease.get('success'):
            raise SystemExit('SolidWorks is leased by another session: ' + str(lease.get('message')))
        LEASE['token'] = lease['data']['token']
        try:
            report['closed_before'] = await python(CLOSE % prefix)
            await main(output, report, save)
        finally:
            try:
                report['closed_after'] = await python(CLOSE % prefix)
            finally:
                # A lease left behind would hold every other session up until it runs out.
                await expert('session_lease', {'action': 'release', 'token': LEASE.pop('token')}, quiet=True)
                report['finished_at'] = time.time()
                save()
        print(report.get('status'), flush=True)
    try:
        asyncio.run(guarded())
    finally:
        server.cad_executor.close()
