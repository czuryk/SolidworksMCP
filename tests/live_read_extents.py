"""Opt-in: read the extents of saved parts with the current code, without rebuilding them.

    python tests/live_read_extents.py --output <new folder> part.SLDPRT [part.SLDPRT ...]
"""

import argparse
import json

from live_improvement_support import run_script


async def main(run, args):
    await run.ready()
    found = {}
    for path in args.parts:
        await run.expert('open_document', filepath=path)
        context = (await run.call('get_model_context', {}))['data']
        found[path] = {'bbox_method': context.get('bbox_method'),
                       'bbox_uncertainty_mm': context.get('bbox_uncertainty_mm'),
                       'bodies': {b['name']: b.get('bbox') for b in context.get('bodies') or []},
                       'extent_corrections': context.get('extent_corrections')}
        await run.call('expert_tools', {'action': 'call', 'name': 'close_document', 'arguments': {'filepath': path}},
                       allow_failure=True)
    run.report['extents'] = found
    run.save()
    print(json.dumps(found, indent=1))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', required=True)
    parser.add_argument('parts', nargs='+')
    run_script(main, parser.parse_args())
