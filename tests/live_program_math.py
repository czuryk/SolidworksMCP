"""Live: sin, cos and sqrt of numbers in shape programs (6.44) on SW2026, and a part saved before 6.44.

    python tests/live_program_math.py --output D:/.../math_a

A part built from a program in the form older code compiled: model.sin, model.cos and model.sqrt of numbers are
expressions, as sin, cos and sqrt were before 6.44 (a tube whose end is H * sin(0.5) along X with H a parameter, a
plane at 10 * sin(0.5), a rounded prism 4 * sqrt(2) wide, a sectioned solid with sin and cos of numbers). Then:
- an edit to the same program written with sin, cos and sqrt (numbers now) rebuilds no component and leaves every
  body where it was: the part stores the program with expressions, the edit compiles the one with numbers;
- an edit of H (30 -> 40) moves the tube as the draft of the new program predicts: the equation follows H;
- a second part whose helper filters the corners of a hexagon by sin and takes abs() of them (numbers only) builds
  as drafted.
The report is <output>/report.json.
"""
from live_common import call, run  # noqa: E402
from solidworks_mcp.shape_draft import draft_components, draft_extents  # noqa: E402
from solidworks_mcp.shape_program import run_program  # noqa: E402

BEFORE = ("H = model.parameter('H', 30)\n"
          "model.tube('T', [(0, 0, 0), (H * model.sin(0.5), 3 * model.cos(0.2), model.sqrt(2.0))], 2)\n"
          "model.plane('P', origin=(10 * model.sin(0.5), 0, 0), normal=(0, 1, 0))\n"
          "model.rounded_prism('B', 4 * model.sqrt(2.0), 6, 4, 0, center=(0, 20 * model.cos(0.3), 0))\n"
          "model.sectioned_solid('L', [(0, 10 * model.sin(1.0), 8), (30, 12, 10 * model.cos(0.4))], axis='X', "
          "origin=(0, 40, 0))\n")
AFTER = BEFORE.replace('model.sin', 'sin').replace('model.cos', 'cos').replace('model.sqrt', 'sqrt')
# A helper that only works with numbers: the corners of a hexagon with y >= 0 (half of it), its height by abs().
HELPER = ("pts = [(10 * cos(radians(a)), 10 * sin(radians(a))) for a in range(0, 360, 60)]\n"
          "keep = [p for p in pts if p[1] >= 0]\n"
          "height = max(abs(p[1]) for p in keep)\n"
          "assert len(keep) == 4 and abs(height - 5 * sqrt(3)) < 1e-9\n"
          "loop = [('line', keep[i], keep[(i + 1) % len(keep)]) for i in range(len(keep))]\n"
          "model.extrude('Hex', model.outline('HexOutline', 'Top', loop), depth=3)\n")


def boxes(bodies):
    return {item['name']: list(item['bbox']['min']) + list(item['bbox']['max']) for item in bodies}


def drafted(source, parameters=None):
    program = run_program(source, parameters)
    return draft_extents(program, draft_components(program))['bodies']


def largest_gap(native, draft):
    return max(abs(a - b) for name in draft for a, b in zip(native[name], draft[name]))


async def every_body(path):
    """The boxes of all bodies: an edit lists the ones it changed."""
    context, _, text = await call('get_model_context', {'document_path': path}, quiet=True)
    assert context.get('success'), text[:3000]
    return boxes(context['data']['bodies'])


async def main(output, report, save):
    path = str(output / 'math.SLDPRT')
    created, wall, text = await call('execute_model_code', {'mode': 'create', 'output_path': path, 'code': BEFORE,
                                                            'observe': False})
    assert created.get('success'), text[:3000]
    data = created['data']
    before = boxes(data['bodies'])
    report['create'] = {'wall_sec': wall, 'bodies': before, 'warnings': data.get('warnings')}
    save()
    # The same program with numbers: nothing to rebuild, every body where it was.
    edited, wall, text = await call('execute_model_code', {'mode': 'edit', 'document_path': path,
                                                           'expected_revision': data['revision'], 'code': AFTER,
                                                           'observe': False})
    edit = edited.get('data') or {}
    report['edit_to_numbers'] = {'wall_sec': wall, 'success': edited.get('success'),
                                 'rebuilt': edit.get('rebuilt_components'), 'updated': edit.get('updated_components'),
                                 'updated_curve_count': edit.get('updated_curve_count'),
                                 'program_hash': [data.get('program_hash'), edit.get('program_hash')],
                                 'error': None if edited.get('success') else text[:3000]}
    save()
    assert edited.get('success'), text[:3000]
    assert edit.get('rebuilt_components') == [] and not edit.get('updated_components'), report['edit_to_numbers']
    after = boxes(edit['bodies'])
    report['edit_to_numbers']['largest_move_mm'] = largest_gap(after, before)
    assert sorted(after) == sorted(before) and report['edit_to_numbers']['largest_move_mm'] < 1e-4, report
    # The parameter still drives the tube: H 30 -> 40 as the draft of the new program says.
    moved, wall, text = await call('execute_model_code', {'mode': 'edit', 'document_path': path,
                                                          'expected_revision': edit['revision'],
                                                          'parameters': {'H': 40}, 'observe': False})
    assert moved.get('success'), text[:3000]
    native, draft = await every_body(path), drafted(AFTER, {'H': 40})
    report['edit_parameter'] = {'wall_sec': wall, 'rebuilt': moved['data'].get('rebuilt_components'),
                                'tube_native': native['T'], 'tube_draft': draft['T'],
                                'largest_gap_mm': largest_gap(native, draft)}
    save()
    assert native['T'][3] > before['T'][3] + 4, report['edit_parameter']
    assert report['edit_parameter']['largest_gap_mm'] < .05, report['edit_parameter']
    # A helper that needs numbers.
    helper_path = str(output / 'helper.SLDPRT')
    built, wall, text = await call('execute_model_code', {'mode': 'create', 'output_path': helper_path,
                                                          'code': HELPER, 'observe': False})
    assert built.get('success'), text[:3000]
    native, draft = boxes(built['data']['bodies']), drafted(HELPER)
    report['helper'] = {'wall_sec': wall, 'native': native, 'draft': draft, 'largest_gap_mm': largest_gap(native, draft)}
    save()
    assert report['helper']['largest_gap_mm'] < .01, report['helper']
    report['status'] = 'PROGRAM_MATH_PASS'


if __name__ == '__main__':
    run(main, __doc__)
