"""Opt-in live: the real server over stdio, driven by a client that calls itself the bridge of the Claude desktop app.

    python tests/live_sta_executor.py --output D:/.../executor_a [--only round_trip busy short_wait long_call]

round_trip   create, views with a measured section, two edits, close and open: every CAD call on the same COM thread.
busy         while a script runs, the tools without SolidWorks answer at once, the context comes from its last answer and
             a CAD call is QUEUED and runs by itself.
short_wait   a call whose own wait ends first answers RUNNING; nothing is quarantined, the next CAD call works and
             wait_operation gives the whole result, also to a second server process (from the journal).
long_call    a build of over a minute comes back in its one call, with a progress
             notification at least every 15 s and from the same server process.

Until 31.12.2026 this file expected what 6.25.0 took away: a quarantined session after a call that waited too briefly.
The report is <output>/report.json. A server of its own is started from here, not from the app, so the version of the app
cannot be read: SOLIDWORKS_MCP_APP_WAIT_SEC says how long it waits.
"""
import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

import mcp
from mcp import StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import Implementation

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from solidworks_mcp import __version__ as VERSION
from stdio_session import ClientSession

WAIT_SEC = 115
PROGRAM = """H=model.parameter('H',40)
model.tube('Round',[(-15,0,0),(-15,H,0)],5)
model.rounded_prism('Flat',10,H,2,1,center=(15,H/2,0))
"""
# About a second a box: %d boxes in groups, one box of each group follows H.
LONG = """H=model.parameter('H',5)
groups=[]
for g in range(%d):
    rods=[model.rounded_prism('Rod'+str(24*g+i),1.2,(H if i==7 else 5)+.1*(i%%3),1+.1*(i%%4),0,center=(24*g+i,2.5,0))
          for i in range(24)]
    groups.append(model.combine('Group'+str(g),rods,expected_bodies=1))
model.combine('Frame',groups,expected_bodies=1)
"""
SCRIPT = "import time; time.sleep(%g); print(com_get(doc, 'GetTitle')); result = 'slept'"


class Client:
    def __init__(self, session, report):
        self.session, self.report = session, report

    async def raw(self, name, arguments, **options):
        """One call as it comes: a RUNNING or QUEUED answer is not collected."""
        started = time.monotonic()
        answer = await mcp.ClientSession.call_tool(self.session, name, arguments, **options)
        content, spent = answer.structuredContent or {}, time.monotonic() - started
        inner = arguments.get('name') if name == 'expert_tools' else arguments.get('mode')
        self.report['calls'].append({'tool': name, 'of': inner, 'sec': round(spent, 2),
                                     'success': content.get('success'), 'error_name': content.get('error_name'),
                                     'status': (content.get('data') or {}).get('status')})
        print(' ', name, inner or '', round(spent, 1), 's', content.get('success'), content.get('error_name'), flush=True)
        return content, spent, answer

    async def data(self, name, arguments):
        """The data of a call that has to succeed, waited for."""
        content, _, _ = await self.raw(name, arguments)
        while (content.get('data') or {}).get('status') in ('RUNNING', 'QUEUED'):
            content, _, _ = await self.raw('wait_operation', {'operation_id': content['data']['operation_id']})
        assert content.get('success'), json.dumps(content, default=str)[:3000]
        return content['data']

    async def expert(self, name, **arguments):
        return await self.data('expert_tools', {'action': 'call', 'name': name, 'arguments': arguments})

    async def status(self):
        return await self.data('get_executor_status', {})


async def round_trip(client, folder, facts):
    path = folder / 'Executor.SLDPRT'
    created = await client.data('execute_model_code', {'mode': 'create', 'code': PROGRAM, 'output_path': str(path),
                                                       'observe': False})
    assert created['executor']['status'] == 'COMPLETED', created['executor']
    threads = [(await client.status())['sta_thread_id']]
    revision = (await client.data('get_model_context', {}))['revision']
    _, _, answer = await client.raw('observe_model', {
        'document_path': str(path), 'expected_revision': revision, 'directory': str(folder / 'views'), 'width': 850,
        'sections': [{'component': 'Round', 'center': [-15, 20, 0], 'normal': [0, 1, 0], 'expected_radius': 5,
                      'tolerance_mm': .01}]})
    seen = answer.structuredContent
    assert seen['success'], seen
    facts['views'] = sum(1 for item in answer.content if item.type == 'image')
    facts['section'] = seen['data']['sections'][0]['radius_check']
    assert facts['views'] and facts['section']['passed'], facts
    for height in (44, 40):
        revision = (await client.data('get_model_context', {}))['revision']
        edited = await client.data('execute_model_code', {
            'mode': 'edit', 'document_path': str(path), 'expected_revision': revision, 'parameters': {'H': height},
            'observe': False})
        assert edited['parameters']['H'] == height and not edited.get('rebuilt_components'), edited
        threads.append((await client.status())['sta_thread_id'])
    await client.expert('close_document', document_path=str(path), save=False)
    await client.expert('open_document', filepath=str(path))
    context = await client.data('get_model_context', {})
    assert context['parameters']['H'] == 40 and len(context['bodies']) == 2, context
    facts['one_com_thread'] = len(set(threads)) == 1
    assert facts['one_com_thread'], threads
    return path


async def busy(client, folder, facts):
    from PIL import Image, ImageDraw
    picture = Image.new('RGB', (400, 300), 'white')
    ImageDraw.Draw(picture).rectangle((100, 50, 299, 249), fill='black')
    image = folder / 'reference.png'
    picture.save(image)
    slow = asyncio.create_task(client.expert('execute_python', code=SCRIPT % 8, command_in_progress=False))
    await asyncio.sleep(1.5)
    assert (await client.status())['worker_busy'], 'the script does not run yet'
    measured, spent, _ = await client.raw('measure_reference', {'image_path': str(image), 'queries': [
        {'id': 'width', 'kind': 'width_at_height', 'region': [50, 20, 350, 280], 'y': 150}]})
    assert measured['success'] and spent < 4, (spent, measured)
    facts['com_free_sec'] = round(spent, 2)
    context, spent, _ = await client.raw('get_model_context', {})
    assert context['success'] and context['data'].get('cache') and spent < 4, (spent, context)
    facts['cached_context_sec'] = round(spent, 2)
    queued, _, _ = await client.raw('expert_tools', {'action': 'call', 'name': 'get_document_info',
                                                     'arguments': {'execution_timeout_sec': .5}})
    assert queued['success'] and queued['data']['status'] == 'QUEUED', queued
    facts['queue_position'] = queued['data'].get('queue_position')
    ran = await client.data('wait_operation', {'operation_id': queued['data']['operation_id']})
    assert not slow.done() or slow.exception() is None
    facts['queued_call_answered_with'] = sorted(ran)[:6]
    assert (await slow)['result'] == 'slept'


async def short_wait(client, folder, facts):
    answer, spent, _ = await client.raw('expert_tools', {'action': 'call', 'name': 'execute_python', 'arguments': {
        'code': SCRIPT % 4, 'execution_timeout_sec': .4, 'command_in_progress': False}})
    assert answer['success'] and answer['data']['status'] == 'RUNNING' and spent < 3, (spent, answer)
    operation = answer['data']['operation_id']
    state = await client.status()
    assert state['worker_busy'] and not state['quarantined'], state
    whole = await client.data('wait_operation', {'operation_id': operation})
    assert whole['result'] == 'slept' and 'Executor' in whole['stdout'], whole
    assert not (await client.status())['quarantined']
    context = await client.data('get_model_context', {'detail': 'revision'})
    facts.update(operation_id=operation, revision=context['revision'])
    return operation


async def after_reconnect(client, operation, facts):
    """The same operation asked for by the next server process."""
    whole, _, _ = await client.raw('wait_operation', {'operation_id': operation})
    assert whole['success'] and whole['data']['result'] == 'slept', whole
    state = await client.status()
    assert not state['quarantined'] and not state['worker_busy'], state
    context = await client.data('get_model_context', {'detail': 'revision'})
    facts['after_reconnect'] = {'result': whole['data']['result'],
                                'same_revision': context['revision'] == facts['revision']}
    assert facts['after_reconnect']['same_revision'], (context, facts)


async def long_call(client, folder, facts, groups):
    path, notes = folder / 'Long.SLDPRT', []
    before = await client.status()
    assert before['client']['default_wait_sec'] == WAIT_SEC, before['client']

    async def progress(done, total, message):
        notes.append(time.monotonic())
    started = time.monotonic()
    answer, spent, _ = await client.raw('execute_model_code', {
        'mode': 'create', 'code': LONG % groups, 'output_path': str(path), 'observe': False}, progress_callback=progress)
    gaps = [b - a for a, b in zip([started, *notes], [*notes, time.monotonic()])]
    facts.update(components=25 * groups + 1, sec=round(spent, 1), in_one_call=answer['data'].get('status') != 'RUNNING',
                 notifications=len(notes), longest_silence_sec=round(max(gaps), 1))
    if answer['data'].get('status') == 'RUNNING':       # collected before anything is judged: nothing is left running
        await client.data('wait_operation', {'operation_id': answer['data']['operation_id']})
    after = await client.status()
    facts['same_server'] = before['server']['pid'] == after['server']['pid']
    await client.expert('close_document', document_path=str(path), save=False)
    print('  ', facts, flush=True)
    assert answer['success'] and facts['same_server'], (answer, facts)
    assert spent > 60, 'shorter than the old limit of a minute: give more --groups'
    assert facts['in_one_call'], facts
    assert facts['longest_silence_sec'] <= 15, facts


async def acceptance(output, only, groups):
    folder = Path(output).resolve()
    folder.mkdir(parents=True, exist_ok=False)
    report = {'status': 'IN_PROGRESS', 'version': VERSION, 'facts': {}, 'calls': []}
    # The MCP client hands only PATH and the like on: the settings of the server have to be given.
    environment = {**os.environ, 'SOLIDWORKS_MCP_APP_WAIT_SEC': str(WAIT_SEC),
                   'SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB': 'off'}
    parameters = StdioServerParameters(command=sys.executable, args=['-X', 'utf8', str(ROOT / 'solidworks_mcp_server.py')],
                                       cwd=str(ROOT), env=environment)
    app = Implementation(name='local-agent-mode-solidworks', version='1.0.0')

    async def server(work):
        async with stdio_client(parameters) as (reader, writer):
            async with ClientSession(reader, writer, client_info=app) as session:
                hello = await session.initialize()
                assert hello.serverInfo.version == VERSION, hello.serverInfo
                await work(Client(session, report))

    path = operation = None

    async def first(client):
        nonlocal path, operation
        for name, step in (('round_trip', round_trip), ('busy', busy), ('short_wait', short_wait)):
            if name in only:
                print(name, flush=True)
                facts = report['facts'].setdefault(name, {})
                found = await step(client, folder, facts)
                path = found if name == 'round_trip' else path
                operation = found if name == 'short_wait' else operation

    async def second(client):
        if operation:
            print('after a reconnect', flush=True)
            await after_reconnect(client, operation, report['facts']['short_wait'])
        if path:
            await client.expert('close_document', document_path=str(path), save=False)
        if 'long_call' in only:
            print('long_call', flush=True)
            await long_call(client, folder, report['facts'].setdefault('long_call', {}), groups)

    try:
        await server(first)
        await server(second)
        report['status'] = 'LIVE_STA_EXECUTOR_PASS'
        print(report['status'], flush=True)
    finally:
        (folder / 'report.json').write_text(json.dumps(report, indent=2, default=str), encoding='utf-8')


STEPS = ('round_trip', 'busy', 'short_wait', 'long_call')
if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', required=True, help='New folder; must not exist')
    parser.add_argument('--only', nargs='+', choices=STEPS, default=list(STEPS))
    parser.add_argument('--groups', type=int, default=3, help='Groups of 25 components of the long build')
    args = parser.parse_args()
    if {'busy', 'short_wait'} & set(args.only) and 'round_trip' not in args.only:
        args.only = ['round_trip', *args.only]      # they need its open part
    asyncio.run(acceptance(args.output, args.only, args.groups))
