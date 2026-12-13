"""Live: a multibody part into parts and an assembly, on SW2026.

    python tests/live_split_to_assembly.py --output D:/.../split_a

A part of six bodies built by a shape program in <output> (a housing with two pockets, two inserts in them with a
clearance of 0.10 mm, two mirror-image wings, a badge with a face of its own colour) keeps a colour rule for the top
faces of the housing (set_face_colors keep=true) and is split by split_part_to_assembly into five part files and an
assembly: the volumes add up to the source, every body keeps its name and face colours, no file has any external
reference and each holds only its own bodies (at most half the size of the derived part, which holds the whole
source), the housing part keeps the colour rule and the others none, no part stays loaded once the assembly is
closed, inspect_model of the assembly finds no overlap and the inserts 0.10 +- 0.005 mm from the housing, the
assembly opens again without a dialog and export_model writes an STL per part; link="derived" keeps a live link.
The report is <output>/report.json.
"""
import json
import time

from live_common import CLOSE, call, expert, python, run  # noqa: E402

SOURCE = """model.prism('Block', [(-30, -20), (30, -20), (30, 20), (-30, 20)], 20, center=(0, 10, 0), axis='Y')
model.prism('PocketA', [(-5, -5), (5, -5), (5, 5), (-5, 5)], 10.5, center=(-15, 15.25, 0), axis='Y')
model.prism('PocketB', [(-5, -5), (5, -5), (5, 5), (-5, 5)], 10.5, center=(15, 15.25, 0), axis='Y')
model.combine('Housing', ['Block', 'PocketA', 'PocketB'], operation='difference')
model.prism('InsertA', [(-4.9, -4.9), (4.9, -4.9), (4.9, 4.9), (-4.9, 4.9)], 10.9, center=(-15, 15.55, 0), axis='Y')
model.prism('InsertB', [(-4.9, -4.9), (4.9, -4.9), (4.9, 4.9), (-4.9, 4.9)], 10.9, center=(15, 15.55, 0), axis='Y')
model.prism('WingL', [(-45, 0), (-33, 0), (-33, 8)], 6, center=(0, 0, 0), axis='Z')
model.mirror('WingR', ['WingL'], plane='Right')
model.prism('Badge', [(-6, -3), (6, -3), (6, 3), (-6, 3)], 2, center=(0, 21, 12), axis='Y')
model.appearance('Housing', (90, 140, 200))
model.appearance('Badge', (40, 40, 40))
model.appearance('Badge', (230, 30, 30), surface_kind='plane', bbox=((-7, 21.9, 8), (7, 22.1, 16)))
model.appearance('InsertA', (240, 200, 40))
model.appearance('InsertB', (40, 200, 120))
model.appearance('WingL', (150, 80, 200))
"""
GROUPS = {'housing': ['Housing'], 'insert_a': ['InsertA'], 'insert_b': ['InsertB'], 'wings': ['WingL', 'WingR'],
          'badge': ['Badge']}
RULE = {'rgb': [250, 230, 20], 'body': 'Housing', 'normal_dir': [0, 1, 0], 'label': 'housing_top'}

SAVE = """import json
from solidworks_mcp.automation.com_utils import com_get
mine = typed(typed(sw, 'ISldWorks').GetOpenDocumentByName(ARGS['path']), 'IModelDoc2')
saved = mine.Save3(1, 0, 0)
print(json.dumps({'saved': list(saved) if isinstance(saved, tuple) else saved, 'dirty': bool(mine.GetSaveFlag())}))
"""
# The assemblies closed alone: a part file the split left open (invisible) would stay loaded.
LEFT = """import json
from solidworks_mcp.automation.com_utils import com_get
def paths():
    return [str(com_get(d, 'GetPathName') or '') for d in list(com_get(sw, 'GetDocuments', default=None) or [])]
for d in list(com_get(sw, 'GetDocuments', default=None) or []):
    path = str(com_get(d, 'GetPathName') or '').lower()
    if path.startswith(ARGS['prefix']) and path.endswith('.sldasm'):
        sw.CloseDoc(str(com_get(d, 'GetTitle')))
print(json.dumps([p for p in paths() if any(p.lower().startswith(f) for f in ARGS['folders'])]))
"""

COLOURS = r"""import json
def colours(model):
    found = {}
    for b in list(typed(model, 'IPartDoc').GetBodies2(0, False) or []):
        b = typed(b, 'IBody2')
        values = set()
        for f in list(b.GetFaces() or []):
            mp = typed(f, 'IFace2').MaterialPropertyValues
            values.add(tuple(round(v, 3) for v in mp[:3]) if mp else None)
        found[b.Name] = sorted(str(v) for v in values)
    return found
if com_get(doc, 'GetType') == 1:
    print(json.dumps(colours(doc)))
else:
    merged = {}
    for c in components():
        merged.update(colours(c.GetModelDoc2()))
    print(json.dumps(merged))
"""


async def main(output, report, save):
    source = output / 'multi.SLDPRT'
    built, _, text = await call('execute_model_code', {'mode': 'create', 'code': SOURCE, 'output_path': str(source),
                                                       'observe': False})
    assert built.get('success'), text[:2000]
    painted, _, text = await expert('set_face_colors', {'rules': [RULE], 'keep': True, 'document_path': str(source)})
    assert painted.get('success'), text[:2000]
    saved, _, text = await expert('execute_python', {'code': SAVE, 'args': {'path': str(source)}})
    assert saved.get('success'), text[:2000]
    before = await python(COLOURS)
    split, seconds, text = await expert('split_part_to_assembly', {
        'document_path': str(source), 'groups': GROUPS, 'directory': str(output / 'parts'),
        'assembly_path': str(output / 'split.SLDASM')})
    report['split'] = {'data': split.get('data'), 'seconds': seconds, 'error': split.get('error_name')}
    assembly = str(output / 'split.SLDASM')
    after = await python(COLOURS)
    pairs = [{'id': name, 'a': {'component': f'{name}-1'}, 'b': {'component': 'housing-1'},
              'min_clearance_mm': .095, 'max_clearance_mm': .105} for name in ('insert_a', 'insert_b')]
    inspected, _, _ = await call('inspect_model', {'document_path': assembly, 'expected_revision': 'current',
                                                   'interference': {'min_clearance_mm': .05}, 'body_pairs': pairs})
    report['inspect'] = inspected.get('data')
    context, _, _ = await call('get_model_context', {'document_path': assembly})
    delivery, _, _ = await call('export_model', {'document_path': assembly,
                                                 'expected_revision': context['data']['revision'],
                                                 'directory': str(output / 'delivery')})
    report['export'] = delivery.get('data')
    derived, _, _ = await expert('split_part_to_assembly', {
        'document_path': str(source), 'groups': {'badge_linked': ['Badge']}, 'directory': str(output / 'derived'),
        'assembly_path': str(output / 'derived.SLDASM'), 'link': 'derived'})
    report['derived'] = derived.get('data')
    sizes = {name: (output / 'parts' / f'{name}.SLDPRT').stat().st_size for name in GROUPS}
    whole = (output / 'derived' / 'badge_linked.SLDPRT').stat().st_size
    report['sizes_kb'] = {'parts': {name: round(size / 1024, 1) for name, size in sizes.items()},
                          'derived': round(whole / 1024, 1), 'source': round(source.stat().st_size / 1024, 1)}
    left, _, text = await expert('execute_python', {'code': LEFT, 'args': {
        'prefix': str(output).lower(), 'folders': [str(output / 'parts').lower(), str(output / 'derived').lower()]}})
    report['left_loaded'] = json.loads((left.get('data') or {}).get('stdout', '').strip().splitlines()[-1]) \
        if left.get('success') else text[:600]
    rules = {}
    for name in ('housing', 'badge'):
        kept, _, _ = await expert('list_colour_rules', {'document_path': str(output / 'parts' / f'{name}.SLDPRT')})
        rules[name] = [rule.get('label') for rule in (kept.get('data') or {}).get('rules') or []]
    report['rules'] = rules
    await python(CLOSE % str(output).lower())
    started = time.perf_counter()
    reopened, _, _ = await expert('open_document', {'filepath': assembly})
    reopen_sec = time.perf_counter() - started
    health, _, _ = await expert('feature_health', {})
    report['reopen'] = {'success': reopened.get('success'), 'seconds': round(reopen_sec, 2),
                        'health': health.get('data')}
    report['colours'] = {'before': before, 'after': after}
    save()

    data = split.get('data') or {}
    parts = data.get('parts') or []
    body_pairs = (inspected.get('data') or {}).get('body_pairs') or []
    checks = {
        'five part files and the assembly': split.get('success') and len(parts) == 5 and
            all((output / 'parts' / f'{name}.SLDPRT').is_file() for name in GROUPS) and
            (output / 'split.SLDASM').is_file(),
        'the volumes add up to the source': abs((data.get('checks') or {}).get('volume_mm3', {}).get('delta', 1)) <= 1e-6,
        'every body keeps its name': sorted(body for part in parts for body in part['bodies']) ==
            sorted(body for group in GROUPS.values() for body in group) and data.get('left_out') == [],
        'face colours are kept': before == after,
        'no live link to the source': all(part['external_references']['live'] == 0 for part in parts),
        'no external reference at all': bool(parts) and all(part['external_references']['count'] == 0
                                                            for part in parts),
        'each part file holds only its own bodies': all(size <= .5 * whole for size in sizes.values()),
        'the housing part keeps its colour rule, the badge none': rules == {'housing': ['housing_top'], 'badge': []},
        'no part stays loaded once the assemblies are closed': report['left_loaded'] == [],
        'no overlap in the assembly': ((inspected.get('data') or {}).get('interference') or {}).get('overlaps') == [],
        'the inserts are 0.10 +- 0.005 mm from the housing': len(body_pairs) == 2 and
            all(pair['clearance_check']['passed'] for pair in body_pairs),
        'export writes an STL per part': delivery.get('success') and
            sorted(part['file'] for part in (delivery.get('data') or {}).get('parts') or []) ==
            sorted(f'{name}.SLDPRT' for name in GROUPS),
        'derived keeps a live link': (derived.get('data') or {}).get('parts', [{}])[0].get(
            'external_references', {}).get('live', 0) >= 1,
        'the assembly opens again without a dialog': reopened.get('success') and reopen_sec < 20,
        'feature_health after reopening': ((health.get('data') or {}).get('assembly') or {}).get('components') == 5,
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED: ' + ', '.join(
        name for name, passed in checks.items() if not passed)
    save()


if __name__ == '__main__':
    run(main, __doc__)
