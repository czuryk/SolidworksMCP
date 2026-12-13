"""Live: assembly programs on SW2026.

    python tests/live_assembly_program.py --output D:/.../assembly_program_a

Three fixture parts with shape programs in <output>/parts; an assembly program of four components (paths relative to
the assembly) is analyzed without SolidWorks, created in one call with its checks (no interference, the clearance of
a pin in its bore, the mass), its draft boxes compared with the native ones, edited by a patch that moves the lid
(only the lid moves), edited again to remove one pin and add another, and reverted. The report is
<output>/report.json.
"""
import time

from live_assembly_basic import FIXTURES
from live_common import call, run  # noqa: E402

PROGRAM = """asm = assembly('C4')
asm.part('block', 'parts/block.SLDPRT')
asm.part('lid', 'parts/lid.SLDPRT', at=(0, 20, 0))
pin = asm.define('pin', 'parts/pin.SLDPRT')
asm.place(pin, 'pin_a', at=(0, -12, 0), fixed=False)
asm.place(pin, 'pin_b', at=(0, 30, 30), rotate=('x', 90), fixed=False)
asm.check.no_interference()
asm.check.clearance('pin_a', 'block', min=0.08, max=0.15)
asm.check.mass(max_kg=1.0)
"""


async def main(output, report, save):
    parts = output / 'parts'
    parts.mkdir()
    for name, code in FIXTURES.items():
        built, _, text = await call('execute_model_code', {'mode': 'create', 'code': code, 'observe': False,
                                                           'output_path': str(parts / f'{name}.SLDPRT')})
        assert built.get('success'), text[:2000]
    target = str(output / 'c4.SLDASM')
    analyzed, _, _ = await call('execute_model_code', {'mode': 'analyze', 'code': PROGRAM, 'output_path': target})
    report['analyze'] = analyzed.get('data')
    created, create_sec, text = await call('execute_model_code', {'mode': 'create', 'code': PROGRAM,
                                                                  'output_path': target})
    report['create'] = {'data': created.get('data'), 'seconds': create_sec, 'text': text[:600]}
    names = {item['name']: item['component'] for item in (created.get('data') or {}).get('components') or []}
    facts, _, _ = await call('inspect_model', {'document_path': target, 'expected_revision': 'current'})
    native = {item['name']: item['bbox'] for item in (facts.get('data') or {}).get('components') or []}
    draft = {item['name']: item.get('box_mm') for item in (analyzed.get('data') or {}).get('components') or []}
    deltas = {name: max(abs(a - b) for a, b in zip(draft[name], native[names[name]]['min'] + native[names[name]]['max']))
              for name in draft if draft[name] and names.get(name) in native}
    report['box_deltas_mm'] = deltas
    patch = [{'old': "at=(0, 20, 0))", 'new': "at=(0, 21, 0))"}]
    preview, _, _ = await call('execute_model_code', {'mode': 'analyze', 'document_path': target, 'patch': patch})
    revision = created['data']['revision']
    started = time.perf_counter()
    moved, _, text = await call('execute_model_code', {'mode': 'edit', 'document_path': target,
                                                       'expected_revision': revision, 'patch': patch})
    edit_sec = time.perf_counter() - started
    report['edit_move'] = {'data': moved.get('data'), 'seconds': round(edit_sec, 2), 'text': text[:600]}
    swap = [{'old': "asm.place(pin, 'pin_b', at=(0, 30, 30), rotate=('x', 90), fixed=False)",
             'new': "asm.place(pin, 'pin_c', at=(30, 30, 0), fixed=False)"}]
    swapped, _, text = await call('execute_model_code', {'mode': 'edit', 'document_path': target,
                                                         'expected_revision': moved['data']['revision'],
                                                         'patch': swap})
    report['edit_swap'] = {'data': swapped.get('data'), 'text': text[:600]}
    reverted, _, text = await call('execute_model_code', {'mode': 'revert', 'document_path': target,
                                                          'expected_revision': swapped['data']['revision']})
    report['revert'] = {'data': reverted.get('data'), 'text': text[:400]}
    context, _, _ = await call('get_model_context', {'document_path': target})
    after_revert = [item['name'] for item in (context.get('data') or {}).get('assembly', {}).get('components') or []]
    report['after_revert'] = after_revert
    save()

    created_checks = {item['kind']: item for item in (created.get('data') or {}).get('checks') or []}
    native_overlaps = {tuple(sorted((item['a'], item['b']))) for item in
                       created_checks.get('no_interference', {}).get('overlaps') or []}
    draft_checks = {item['kind']: item for item in (analyzed.get('data') or {}).get('checks') or []}
    possible = {tuple(sorted(pair)) for pair in draft_checks.get('no_interference', {}).get('boxes_overlap') or []}
    checks = {
        'analyze needs no SolidWorks and lists four components': analyzed.get('success') and len(draft) == 4,
        'create builds the assembly in one call': created.get('success') and
            sorted(names) == ['block', 'lid', 'pin_a', 'pin_b'],
        'the checks of the program pass': (created.get('data') or {}).get('checks_passed') is True and
            0.08 <= created_checks['clearance']['clearance_mm'] <= 0.15 and created_checks['mass']['mass_kg'] > 0,
        'draft and native boxes agree to 0.01 mm': len(deltas) == 4 and max(deltas.values()) <= 0.01,
        'the draft names every native overlap': native_overlaps <= possible,
        'analyze with a patch shows the edit plan': ((preview.get('data') or {}).get('edit_plan') or {}).get('move')
            == ['lid'],
        'the edit moves only the lid': moved.get('success') and moved['data']['plan'] ==
            {'remove': [], 'add': [], 'move': ['lid'], 'fix': [], 'release': []},
        'the edit takes less than 15 s': edit_sec < 15,
        'an edit removes and adds components': swapped.get('success') and swapped['data']['plan']['remove'] ==
            ['pin_b'] and swapped['data']['plan']['add'] == ['pin_c'],
        'revert puts the earlier state back': reverted.get('success') and
            sorted(after_revert) == sorted(names[name] for name in ('block', 'lid', 'pin_a', 'pin_b')),
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED: ' + ', '.join(
        name for name, passed in checks.items() if not passed)
    save()


if __name__ == '__main__':
    run(main, __doc__)
