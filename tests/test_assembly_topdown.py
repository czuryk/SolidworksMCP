"""Without SolidWorks: assembly parameters, parts built by shape programs
(asm.part_from_program), their draft, what create and edit do with every part file, the edit plan, the baseline of
the checks, the part files of a history entry (rebuilt with the assembly closed, put back by revert) and the in-context
helper edit_component."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import assembly_build as build
from solidworks_mcp.automation import assembly_parts as parts
from solidworks_mcp.automation import assembly_program as programs
from solidworks_mcp.shape_program import ProgramError, run_program

AXLE = ("d = model.parameter('d', 4.0)\n"
        "model.revolve('Axle', [(-5, d / 2), (25, d / 2)])\n"
        "model.port('shaft', (0, 0, 0), (0, 1, 0))\n")
WHEEL = ("bore = model.parameter('bore', 4.3)\n"
         "model.prism('Hub', [(-10, -10), (10, -10), (10, 10), (-10, 10)], 10, center=(0, 5, 0), axis='Y')\n"
         "model.revolve('Hole', [(-1, bore / 2), (11, bore / 2)])\n"
         "model.combine('Wheel', ['Hub', 'Hole'], operation='difference')\n"
         "model.port('bore', (0, 0, 0), (0, 1, 0))\n")
PROGRAM = """asm = assembly('Axle set')
d = asm.parameter('axle_d', 4.0)
fit = asm.parameter('fit', 0.3)
axle = asm.part_from_program('axle', 'axle.py', 'parts/axle.SLDPRT', parameters={'d': d})
wheel = asm.part_from_program('wheel', 'wheel.py', 'parts/wheel.SLDPRT', parameters={'bore': d + fit}, at=(0, 5, 0))
asm.check.clearance(axle, wheel, min=0.1, max=0.2)
asm.check.no_interference()
"""


def folder_with_programs():
    folder = tempfile.TemporaryDirectory()
    path = Path(folder.name)
    (path / 'axle.py').write_text(AXLE, encoding='utf-8')
    (path / 'wheel.py').write_text(WHEEL, encoding='utf-8')
    (path / 'parts').mkdir()
    return folder, path


def compiled(parameters=None, code=PROGRAM, folder=None):
    program = programs.run_assembly_program(code, parameters)
    return programs.resolve(program, str(folder)) if folder is not None else program


def write_part(path, source, values, content=b'part'):
    """A part file and its shape record as a shape program create leaves them."""
    program = run_program(source, values)
    Path(path).write_bytes(content)
    Path(path).with_suffix('.shape.json').write_text(json.dumps({'source': source, 'program': program,
                                                                  'revision': 'r'}), encoding='utf-8')
    return program['program_hash']


class LanguageTests(unittest.TestCase):
    def test_parameters_take_their_default_or_the_call_value(self):
        program = compiled()
        self.assertEqual(program['parameters'], {'axle_d': {'value': 4.0, 'default': 4.0},
                                                 'fit': {'value': 0.3, 'default': 0.3}})
        self.assertEqual([(part['component'], part['parameters']) for part in program['parts']],
                         [('axle', {'d': 4.0}), ('wheel', {'bore': 4.3})])
        program = compiled({'axle_d': 5, 'fit': 0.5})
        self.assertEqual(program['parts'][1]['parameters'], {'bore': 5.5})
        self.assertEqual(program['components'][1]['file'], 'parts/wheel.SLDPRT')
        with self.assertRaises(ProgramError) as caught:
            compiled({'axle_diameter': 5})
        self.assertEqual((caught.exception.code, caught.exception.details['names']),
                         ('UNKNOWN_PARAMETER', ['axle_diameter']))

    def test_refusals(self):
        head = "asm = assembly('a')\n"
        for code, error in ((head + "asm.parameter('a', 1)\nasm.parameter('a', 2)", 'DUPLICATE_PARAMETER'),
                            (head + "asm.parameter('1a', 1)", 'INVALID_PARAMETER'),
                            (head + "asm.parameter('a', float('nan'))", 'INVALID_PARAMETER'),
                            (head + "asm.parameter('a', True)", 'INVALID_PARAMETER'),
                            (head + "asm.part_from_program('p', output_path='p.SLDPRT')", 'INVALID_PART_PROGRAM'),
                            (head + "asm.part_from_program('p', 'p.py', 'p.SLDPRT', code='x')", 'INVALID_PART_PROGRAM'),
                            (head + "asm.part_from_program('p', 'p.py', 'p.SLDASM')", 'INVALID_PART_PROGRAM'),
                            (head + "asm.part_from_program('p', 'p.py', 'p.SLDPRT', parameters={'d': 'x'})",
                             'INVALID_PART_PROGRAM'),
                            (head + "asm.part_from_program('p', 'p.py', 'p.SLDPRT')\n"
                                    "asm.part_from_program('q', 'q.py', 'P.sldprt')", 'DUPLICATE_PART_FILE')):
            with self.subTest(code=code), self.assertRaises(ProgramError) as caught:
                programs.run_assembly_program(code)
            self.assertEqual(caught.exception.code, error)
        with self.assertRaises(ProgramError) as caught:
            programs.run_assembly_program(head + "asm.part('a', 'a.SLDPRT')", {'a': 'x'})
        self.assertEqual(caught.exception.code, 'INVALID_PARAMETER')

    def test_more_instances_of_a_part_program(self):
        program = compiled(code=PROGRAM + "asm.place(axle, 'axle_2', at=(30, 0, 0))\n")
        self.assertEqual(program['components'][2]['file'], 'parts/axle.SLDPRT')
        self.assertEqual(len(program['parts']), 2)

    def test_an_assembly_request_with_the_text_of_a_part_program(self):
        code = ("asm = assembly('a')\n"
                "asm.part_from_program('p', code=\"model.prism('a', [], 1)\", output_path='p.SLDPRT')")
        self.assertTrue(programs.is_assembly_request(code))
        self.assertFalse(programs.is_assembly_request("model.prism('assembly(x)', [], 1)"))
        self.assertTrue(programs.is_assembly_request(PROGRAM))


class ResolveAndDraftTests(unittest.TestCase):
    def setUp(self):
        folder, self.folder = folder_with_programs()
        self.addCleanup(folder.cleanup)

    def test_resolve_reads_the_programs_and_lets_outputs_be_missing(self):
        program = compiled(folder=self.folder)
        axle = program['parts'][0]
        self.assertEqual(axle['path'], str(self.folder / 'parts' / 'axle.SLDPRT'))
        self.assertEqual(axle['text'], AXLE)
        self.assertEqual(len(axle['sha256']), 64)
        self.assertNotIn('text', programs.stored_program(program)['parts'][0])
        (self.folder / 'wheel.py').unlink()
        with self.assertRaises(ProgramError) as caught:
            compiled(folder=self.folder)
        self.assertEqual((caught.exception.code, caught.exception.details['component']),
                         ('CODE_FILE_NOT_FOUND', 'wheel'))

    def test_the_draft_follows_the_parameters(self):
        drafted = programs.draft(compiled(folder=self.folder))
        boxes = {item['name']: item['box_mm'] for item in drafted['components']}
        self.assertEqual(boxes['axle'], [-2.0, -5.0, -2.0, 2.0, 25.0, 2.0])
        self.assertEqual(boxes['wheel'], [-10.0, 5.0, -10.0, 10.0, 15.0, 10.0])
        self.assertAlmostEqual(drafted['checks'][0]['draft_clearance_mm'], 0.15, delta=0.002)
        self.assertEqual(drafted['parameters'], {'axle_d': 4.0, 'fit': 0.3})
        # The contradiction of the acceptance: an axle larger than the hole interferes.
        drafted = programs.draft(compiled({'axle_d': 5.0, 'fit': -0.2}, folder=self.folder))
        self.assertEqual(drafted['components'][0]['box_mm'], [-2.5, -5.0, -2.5, 2.5, 25.0, 2.5])
        self.assertEqual(drafted['checks'][0]['draft_clearance_mm'], 0.0)
        self.assertAlmostEqual(drafted['checks'][1]['draft_overlaps'][0]['volume_mm3'], 15.39, delta=0.1)

    def test_mates_on_the_ports_of_program_parts(self):
        code = PROGRAM + "asm.mate.concentric(wheel.port('bore'), axle.port('shaft'))\n"
        drafted = programs.draft(compiled(code=code, folder=self.folder))
        self.assertEqual([(item['name'], item['satisfied']) for item in drafted['mates']],
                         [('concentric_wheel_axle', True)])

    def test_a_broken_part_program_names_its_part(self):
        (self.folder / 'axle.py').write_text("d = model.parameter('d', 4.0)\nmodel.revolve('Axle', [(0, d)], x=1)\n",
                                             encoding='utf-8')
        with self.assertRaises(ProgramError) as caught:
            programs.draft(compiled(folder=self.folder))
        self.assertEqual(caught.exception.details['component'], 'axle')
        self.assertIn('the shape program of axle', str(caught.exception))

    def test_a_draft_that_cannot_be_made_leaves_the_part_to_create(self):
        programs._DRAFTS.clear()
        # On a busy computer the draft of another test took longer than part_drafts.WORTH_SEC and lay on disk.
        with patch.dict('os.environ', {'SOLIDWORKS_MCP_PART_DRAFTS_MB': '0'}), \
                patch('solidworks_mcp.shape_draft.draft_components', side_effect=RuntimeError('no draft')):
            drafted = programs.draft(compiled(folder=self.folder))
            actions = programs.part_actions(compiled(folder=self.folder))
        self.assertEqual([(item['code'], item['component']) for item in drafted['warnings']],
                         [('COMPONENT_GEOMETRY_UNKNOWN', 'axle'), ('COMPONENT_GEOMETRY_UNKNOWN', 'wheel')])
        self.assertEqual([item['action'] for item in actions], ['build', 'build'])
        programs._DRAFTS.clear()

    def test_a_part_draft_takes_the_values_it_was_built_with(self):
        # Before AS6 the draft passed the names of the evaluated parameters as values and missed a parameter edit.
        path = self.folder / 'parts' / 'axle.SLDPRT'
        write_part(path, AXLE, {'d': 5.0})
        self.assertEqual(programs.component_draft(str(path))['box'], [-2.5, -5.0, -2.5, 2.5, 25.0, 2.5])


class PartActionTests(unittest.TestCase):
    def setUp(self):
        folder, self.folder = folder_with_programs()
        self.addCleanup(folder.cleanup)
        self.axle, self.wheel = self.folder / 'parts' / 'axle.SLDPRT', self.folder / 'parts' / 'wheel.SLDPRT'

    def actions(self, program, old=None, mode='create'):
        return {item['component']: item for item in programs.part_actions(program, old, mode)}

    def test_create_builds_reuses_or_refuses(self):
        program = compiled(folder=self.folder)
        self.assertEqual({name: item['action'] for name, item in self.actions(program).items()},
                         {'axle': 'build', 'wheel': 'build'})
        write_part(self.axle, AXLE, {'d': 4.0})
        write_part(self.wheel, WHEEL, {'bore': 4.6})
        found = self.actions(compiled(folder=self.folder))
        self.assertEqual((found['axle']['action'], found['wheel']['action']), ('reuse', 'conflict'))
        with self.assertRaises(ProgramError) as caught:
            parts.refuse_conflicts(list(found.values()))
        self.assertEqual((caught.exception.code, caught.exception.details['parts'][0]['component']),
                         ('PART_EXISTS', 'wheel'))
        self.wheel.with_suffix('.shape.json').unlink()
        self.assertEqual(self.actions(compiled(folder=self.folder))['wheel']['action'], 'conflict')

    def test_edit_rebuilds_only_the_parts_whose_inputs_changed(self):
        old = compiled(folder=self.folder)
        programs.part_actions(old, None, 'create')           # the hashes of the build
        write_part(self.axle, AXLE, {'d': 4.0})
        write_part(self.wheel, WHEEL, {'bore': 4.3})
        found = self.actions(compiled({'fit': 0.5}, folder=self.folder), old, 'edit')
        self.assertEqual((found['axle']['action'], found['wheel']['action']), ('keep', 'rebuild'))
        self.assertEqual(found['wheel']['parameters'], {'bore': 4.5})
        found = self.actions(compiled({'axle_d': 5.0}, folder=self.folder), old, 'edit')
        self.assertEqual((found['axle']['action'], found['wheel']['action']), ('rebuild', 'rebuild'))
        self.assertEqual(self.actions(compiled(folder=self.folder), old, 'edit')['wheel']['action'], 'keep')

    def test_a_part_changed_outside_is_named(self):
        old = compiled(folder=self.folder)
        programs.part_actions(old, None, 'create')
        write_part(self.axle, AXLE, {'d': 4.0})
        write_part(self.wheel, WHEEL, {'bore': 4.4})        # its own program edited since the assembly built it
        found = self.actions(compiled(folder=self.folder), old, 'edit')
        self.assertEqual((found['wheel']['action'], found['wheel'].get('changed_outside')), ('keep', True))
        self.assertNotIn('changed_outside', found['axle'])
        found = self.actions(compiled({'fit': 0.5}, folder=self.folder), old, 'edit')
        self.assertEqual((found['wheel']['action'], found['wheel'].get('changed_outside')), ('rebuild', True))


class PlanTests(unittest.TestCase):
    def setUp(self):
        folder, self.folder = folder_with_programs()
        self.addCleanup(folder.cleanup)

    def test_parameters_and_parts_in_the_plan(self):
        old, new = compiled(folder=self.folder), compiled({'fit': 0.5}, folder=self.folder)
        plan = programs.plan_edit(old, new)
        self.assertEqual(plan['parameters'], {'fit': [0.3, 0.5]})
        self.assertEqual((plan['parts_build'], plan['parts_rebuild']), ([], ['wheel']))
        self.assertEqual((plan['remove'], plan['add'], plan['move']), ([], [], []))
        actions = [{'component': 'axle', 'action': 'build'}, {'component': 'wheel', 'action': 'keep'}]
        plan = programs.plan_edit(old, new, actions)
        self.assertEqual((plan['parts_build'], plan['parts_rebuild']), (['axle'], []))
        self.assertEqual(programs.plan_edit(old, compiled(folder=self.folder))['parameters'], {})

    def test_the_program_hash_follows_parameters_and_part_programs(self):
        first = programs.program_hash(compiled(folder=self.folder))
        self.assertEqual(first, programs.program_hash(compiled(folder=self.folder)))
        self.assertNotEqual(first, programs.program_hash(compiled({'fit': 0.4}, folder=self.folder)))
        (self.folder / 'axle.py').write_text(AXLE + "model.port('end', (0, 25, 0), (0, 1, 0))\n", encoding='utf-8')
        self.assertNotEqual(first, programs.program_hash(compiled(folder=self.folder)))

    def test_edit_values_as_a_shape_program_edit_keeps_them(self):
        record = {'program': compiled({'fit': 0.5})}
        self.assertEqual(build._overrides(record, PROGRAM, None, None, True), {'axle_d': 4.0, 'fit': 0.5})
        self.assertEqual(build._overrides(record, PROGRAM, None, {'axle_d': 5}, True), {'axle_d': 5, 'fit': 0.5})
        patched = PROGRAM.replace("asm.parameter('axle_d', 4.0)", "asm.parameter('axle_d', 6.0)")
        self.assertEqual(build._overrides(record, patched, [{'old': 'x', 'new': 'y'}], None, False), {'fit': 0.5})
        self.assertIsNone(build._overrides(record, patched, None, None, False))
        self.assertEqual(build._overrides(None, PROGRAM, None, {'fit': 1}, False), {'fit': 1})


class BaselineTests(unittest.TestCase):
    BEFORE = [{'kind': 'clearance', 'a': 'axle', 'b': 'wheel', 'clearance_mm': 0.15, 'overlap_mm3': 0.0,
               'passed': True},
              {'kind': 'no_interference', 'overlaps': [], 'too_close': [], 'passed': True},
              {'kind': 'mass', 'mass_kg': 0.01, 'passed': True},
              {'kind': 'motion', 'joint': 'spin', 'margin_mm': 1.0, 'first_contact': None, 'passed': True}]

    def test_only_what_changed(self):
        after = [{**self.BEFORE[0], 'clearance_mm': 0.0, 'overlap_mm3': 15.39, 'passed': False},
                 {**self.BEFORE[1], 'overlaps': [{'a': 'wheel', 'b': 'axle', 'volume_mm3': 15.39}], 'passed': False},
                 {**self.BEFORE[2], 'mass_kg': 0.0100004},
                 {**self.BEFORE[3], 'margin_mm': 0.5, 'first_contact': {'position': 86.13}, 'passed': False}]
        compared = programs.compare_checks(self.BEFORE, after)
        changed = {item['check']: item for item in compared['changed']}
        self.assertEqual(changed['clearance axle-wheel'], {'check': 'clearance axle-wheel', 'passed': [True, False],
                                                           'clearance_mm': [0.15, 0.0], 'overlap_mm3': [0.0, 15.39]})
        self.assertEqual(changed['no_interference']['new_overlaps'], [{'a': 'axle', 'b': 'wheel', 'volume_mm3': 15.39}])
        self.assertEqual(changed['motion spin']['first_contact'], [None, 86.13])
        self.assertEqual((compared['unchanged'], 'mass' in changed), (1, False))
        back = programs.compare_checks(after, self.BEFORE)
        self.assertEqual({item['check']: item.get('gone_overlaps') for item in back['changed']}['no_interference'],
                         [{'a': 'axle', 'b': 'wheel', 'volume_mm3': 15.39}])

    def test_unchanged_new_and_dropped_checks(self):
        compared = programs.compare_checks(self.BEFORE, self.BEFORE[:2] + [{'kind': 'mass', 'mass_kg': 0.01,
                                                                             'passed': True},
                                                                            {'kind': 'clearance', 'a': 'x', 'b': 'y',
                                                                             'clearance_mm': 1, 'passed': True}])
        self.assertEqual(compared, {'changed': [], 'unchanged': 3, 'new_checks': ['clearance x-y'],
                                    'dropped_checks': ['motion spin']})
        self.assertIsNone(programs.compare_checks([], self.BEFORE))


class FakeApp:
    def __init__(self):
        self.closed, self.open = [], set()

    def CloseDoc(self, title):
        self.closed.append(title)


class CreateWithPartsTests(unittest.TestCase):
    def setUp(self):
        folder, self.folder = folder_with_programs()
        self.addCleanup(folder.cleanup)
        self.calls = []

        def execute_model_code(code=None, mode=None, output_path=None, parameters=None, observe=None):
            self.calls.append(('create', Path(output_path).name, parameters))
            write_part(output_path, code, parameters)
            return {'success': True, 'data': {'warnings': [{'code': 'NOTE'}]}}
        self.automation = SimpleNamespace(is_connected=True, app=FakeApp(), execute_model_code=execute_model_code)

    def test_parts_are_built_first_and_named_in_the_answer(self):
        target = self.folder / 'set.SLDASM'
        with patch.object(build, '_create_assembly', side_effect=lambda *a, **k: {'parts': a[-1]}) as made:
            answer = build.execute_assembly_program(self.automation, PROGRAM, 'create', output_path=str(target))
        self.assertEqual(self.calls, [('create', 'axle.SLDPRT', {'d': 4.0}), ('create', 'wheel.SLDPRT', {'bore': 4.3})])
        self.assertEqual([(item['component'], item['action'], item.get('warnings')) for item in answer['parts']],
                         [('axle', 'built', ['NOTE']), ('wheel', 'built', ['NOTE'])])
        self.assertEqual(made.call_count, 1)
        (target.with_suffix('.shape.json')).unlink(missing_ok=True)
        self.calls.clear()
        with patch.object(build, '_create_assembly', side_effect=lambda *a, **k: {'parts': a[-1]}):
            answer = build.execute_assembly_program(self.automation, PROGRAM, 'create', output_path=str(target))
        self.assertEqual((self.calls, [item['action'] for item in answer['parts']]), ([], ['reused', 'reused']))

    def test_no_restart_of_solidworks_while_create_builds_the_parts(self):
        holds = []
        build_one = self.automation.execute_model_code
        self.automation.execute_model_code = lambda **kw: holds.append(
            getattr(self.automation, '_hold_restart', None)) or build_one(**kw)
        with patch.object(build, '_create_assembly', side_effect=lambda *a, **k: {'parts': a[-1]}):
            build.execute_assembly_program(self.automation, PROGRAM, 'create',
                                           output_path=str(self.folder / 'set.SLDASM'))
        self.assertEqual(holds, ["A create of the assembly 'Axle set' builds its parts"] * 2)
        self.assertIsNone(getattr(self.automation, '_hold_restart', None))

    def test_a_failed_create_removes_the_parts_it_built(self):
        target = self.folder / 'set.SLDASM'
        write_part(self.folder / 'parts' / 'axle.SLDPRT', AXLE, {'d': 4.0})      # reused: it stays
        with patch.object(build, '_create_assembly', side_effect=ProgramError('MATE_FAILED', 'm')), \
                self.assertRaises(ProgramError) as caught:
            build.execute_assembly_program(self.automation, PROGRAM, 'create', output_path=str(target))
        self.assertEqual(caught.exception.code, 'MATE_FAILED')
        self.assertFalse((self.folder / 'parts' / 'wheel.SLDPRT').exists())
        self.assertFalse((self.folder / 'parts' / 'wheel.shape.json').exists())
        self.assertTrue((self.folder / 'parts' / 'axle.SLDPRT').exists())
        self.assertEqual([Path(path).name for path in caught.exception.details['discarded_parts']],
                         ['wheel.SLDPRT', 'wheel.shape.json'])

    def test_a_part_program_that_fails_stops_create_before_the_assembly(self):
        def failing(code=None, mode=None, output_path=None, parameters=None, observe=None):
            if 'wheel' in output_path:
                return {'success': False, 'error_name': 'SKETCH_OPEN_CONTOUR', 'message': 'open',
                        'data': {'error': {'details': {'component': 'Hole', 'line': 3}}}}
            write_part(output_path, code, parameters)
            return {'success': True, 'data': {}}
        self.automation.execute_model_code = failing
        with patch.object(build, '_create_assembly') as made, self.assertRaises(ProgramError) as caught:
            build.execute_assembly_program(self.automation, PROGRAM, 'create',
                                           output_path=str(self.folder / 'set.SLDASM'))
        self.assertEqual((caught.exception.code, caught.exception.details['component'],
                          caught.exception.details['part_error'], caught.exception.details['part_details']),
                         ('PART_BUILD_FAILED', 'wheel', 'SKETCH_OPEN_CONTOUR', {'component': 'Hole', 'line': 3}))
        self.assertEqual(made.call_count, 0)
        self.assertFalse((self.folder / 'parts' / 'axle.SLDPRT').exists())


class PartSetTests(unittest.TestCase):
    """update_parts rebuilds with the assembly closed and keeps the files; revert puts them back."""

    def setUp(self):
        folder, self.folder = folder_with_programs()
        self.addCleanup(folder.cleanup)
        self.target = self.folder / 'set.SLDASM'
        self.target.write_bytes(b'assembly v1')
        self.old = compiled(folder=self.folder)
        programs.part_actions(self.old, None, 'create')
        write_part(self.folder / 'parts' / 'axle.SLDPRT', AXLE, {'d': 4.0}, b'axle v1')
        write_part(self.folder / 'parts' / 'wheel.SLDPRT', WHEEL, {'bore': 4.3}, b'wheel v1')
        self.app, self.events = FakeApp(), []
        self.doc = SimpleNamespace(GetTitle=lambda: 'set.SLDASM', EditRebuild3=lambda: self.events.append('rebuild'))

        def edit(code, parameters, path, revision, observe):
            self.events.append(('edit', Path(path).name, parameters))
            if self.failing and 'axle' in path:
                return {'success': False, 'error_name': 'NATIVE_EDIT_FAILED', 'message': 'no',
                        'data': {'error': {'document_restored': True, 'details': {}}}}
            before = Path(path).read_bytes()
            write_part(path, code, parameters, Path(path).name.encode() + b' v2')
            history = Path(path).parent / '.solidworks-mcp-history' / Path(path).stem
            history.mkdir(parents=True, exist_ok=True)
            (history / '00000001-aaaa.SLDPRT').write_bytes(before)    # the shape edit keeps the state before
            (history / '00000001-aaaa.shape.json').write_text('{}')
            return {'success': True, 'data': {'edit_strategy': 'definition_update'}}
        self.failing = False
        self.automation = SimpleNamespace(app=self.app, _edit_shape_program=edit,
                                          get_active_doc=lambda: (object(), None),
                                          open_document=lambda path: self.events.append(('open', Path(path).name)) or
                                          {'success': True})
        for target, value in (('solidworks_mcp.automation.shape_observation.activate_target', None),
                              ('solidworks_mcp.automation.shape_parametric.read_record', {'revision': 'r'}),
                              ('solidworks_mcp.automation.shape_parametric.observed_revision', 'rev'),
                              ('solidworks_mcp.automation.assembly_build._active_assembly', self.doc),
                              ('solidworks_mcp.automation.assembly_parts.read_scope', None)):
            patcher = patch(target, return_value=value) if not target.endswith('read_scope') else \
                patch(target, side_effect=lambda automation: __import__('contextlib').nullcontext())
            patcher.start()
            self.addCleanup(patcher.stop)

    def update(self, parameters):
        new = compiled(parameters, folder=self.folder)
        actions = programs.part_actions(new, self.old, 'edit')
        entry = programs.keep_history(self.target)
        return new, actions, entry, parts.update_parts(self.automation, new, actions, str(self.target), self.doc,
                                                       entry)

    def test_rebuild_with_the_assembly_closed_then_revert_the_set(self):
        _, actions, entry, (doc, reports) = self.update({'fit': 0.5})
        self.assertEqual([item['action'] for item in actions], ['keep', 'rebuild'])
        self.assertEqual(self.app.closed[0], 'set.SLDASM')                  # closed before the part is touched
        self.assertEqual(self.events, [('edit', 'wheel.SLDPRT', {'bore': 4.5}), ('open', 'set.SLDASM'), 'rebuild'])
        self.assertEqual([(item['component'], item['action']) for item in reports], [('wheel', 'rebuilt')])
        self.assertEqual((self.folder / 'parts' / 'wheel.SLDPRT').read_bytes(), b'wheel.SLDPRT v2')
        manifest = parts.read_manifest(entry)
        self.assertEqual([Path(item['path']).name for item in manifest['rebuilt']], ['wheel.SLDPRT'])
        restored = parts.restore_parts(self.automation, manifest)
        self.assertEqual(restored, {'parts_restored': ['wheel.SLDPRT']})
        self.assertEqual((self.folder / 'parts' / 'wheel.SLDPRT').read_bytes(), b'wheel v1')
        self.assertEqual(programs.part_state(self.folder / 'parts' / 'wheel.SLDPRT')['program_hash'],
                         self.old['parts'][1]['program_hash'])
        # The part's own history entry of that edit is consumed: its revert would only repeat this one.
        self.assertEqual(list((self.folder / 'parts' / '.solidworks-mcp-history' / 'wheel').glob('*.SLDPRT')), [])

    def test_no_restart_of_solidworks_while_the_parts_are_rebuilt(self):
        holds = []
        rebuild = self.automation._edit_shape_program
        self.automation._edit_shape_program = lambda *args: holds.append(
            getattr(self.automation, '_hold_restart', None)) or rebuild(*args)
        self.update({'fit': 0.5})
        self.assertEqual(holds, ['An edit of set.SLDASM rebuilds its parts'])
        self.assertIsNone(getattr(self.automation, '_hold_restart', None))

    def test_a_new_part_program_is_built_with_the_assembly_open_and_removed_by_revert(self):
        def create(code=None, mode=None, output_path=None, parameters=None, observe=None):
            self.events.append(('create', Path(output_path).name))
            write_part(output_path, code, parameters, b'cap v1')
            return {'success': True, 'data': {}}
        self.automation.execute_model_code = create
        code = PROGRAM + "asm.part_from_program('cap', code=\"model.prism('Cap', [(-3, -3), (3, -3), (3, 3), " \
                         "(-3, 3)], 2, center=(0, 26, 0), axis='Y')\", output_path='parts/cap.SLDPRT')\n"
        new = programs.resolve(programs.run_assembly_program(code), str(self.folder))
        actions = programs.part_actions(new, self.old, 'edit')
        self.assertEqual([item['action'] for item in actions], ['keep', 'keep', 'build'])
        entry = programs.keep_history(self.target)
        _, reports = parts.update_parts(self.automation, new, actions, str(self.target), self.doc, entry)
        self.assertEqual((self.app.closed, reports[0]['action']), ([], 'built'))        # the assembly stayed open
        self.assertEqual(self.events, [('create', 'cap.SLDPRT'), 'rebuild'])
        restored = parts.restore_parts(self.automation, parts.read_manifest(entry))
        self.assertEqual(restored, {'parts_restored': [], 'parts_removed': ['cap.SLDPRT']})
        self.assertFalse((self.folder / 'parts' / 'cap.SLDPRT').exists())

    def test_a_failed_rebuild_puts_the_parts_back_and_drops_the_entry(self):
        self.failing = True
        with self.assertRaises(ProgramError) as caught:
            self.update({'axle_d': 5.0})
        self.assertEqual((caught.exception.code, caught.exception.details['component']), ('PART_EDIT_FAILED', 'axle'))
        self.assertEqual((self.folder / 'parts' / 'axle.SLDPRT').read_bytes(), b'axle v1')
        self.assertEqual(self.events[-1], ('open', 'set.SLDASM'))
        self.assertEqual(list(programs.history_folder(self.target).glob('*')), [])

    def test_an_open_part_with_unsaved_changes_stops_the_rebuild_before_any_change(self):
        dirty = SimpleNamespace(GetSaveFlag=lambda: True, GetTitle=lambda: 'wheel.SLDPRT')
        with patch.object(parts, 'open_document_of', side_effect=lambda automation, path:
                          dirty if 'wheel' in str(path) else None), self.assertRaises(ProgramError) as caught:
            self.update({'fit': 0.5})
        self.assertEqual(caught.exception.code, 'PART_DIRTY')
        self.assertEqual((self.app.closed, self.events), ([], []))       # neither the assembly nor the part closed
        self.assertEqual(list(programs.history_folder(self.target).glob('*')), [])

    def test_a_revert_stops_for_a_part_with_unsaved_changes(self):
        _, _, entry, _ = self.update({'fit': 0.5})
        dirty = SimpleNamespace(GetSaveFlag=lambda: True)
        with patch.object(parts, 'open_document_of', return_value=dirty), self.assertRaises(ProgramError) as caught:
            parts.refuse_dirty_parts(self.automation, entry)
        self.assertEqual(caught.exception.code, 'PART_DIRTY')

    def test_old_history_entries_take_their_parts_along(self):
        for _ in range(4):
            entry = programs.keep_history(self.target)
            Path(str(entry) + '.parts').mkdir()
            parts.manifest_path(entry).write_text('{}')
        folder = programs.history_folder(self.target)
        self.assertEqual(len(list(folder.glob('*.SLDASM'))), programs.HISTORY_DEPTH)
        self.assertEqual(len(list(folder.glob('*.parts.json'))), programs.HISTORY_DEPTH)
        self.assertEqual(len([item for item in folder.iterdir() if item.is_dir()]), programs.HISTORY_DEPTH)


class InContextTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.target = None
        self.doc_title = 'set.SLDASM'
        part = SimpleNamespace(GetTitle=lambda: 'wheel.SLDPRT')
        assembly_self = SimpleNamespace(GetTitle=lambda: self.doc_title)

        def edit_part(silent, read_only, information):
            self.events.append(('EditPart2', silent, read_only, information))
            self.target = part
            return 0

        def edit_assembly():
            self.events.append('EditAssembly')
            self.target = assembly_self
        self.doc = SimpleNamespace(GetTitle=lambda: self.doc_title, EditPart2=edit_part, EditAssembly=edit_assembly,
                                   GetEditTarget=lambda: self.target, ClearSelection2=lambda flag: True,
                                   EditRebuild3=lambda: self.events.append('rebuild'),
                                   SelectionManager=SimpleNamespace(CreateSelectData=lambda: 'data'))
        self.wheel = SimpleNamespace(Name2='wheel-1', GetPathName=lambda: 'C:/w/wheel.SLDPRT',
                                     Select4=lambda append, data, mark: True, GetModelDoc2=lambda: None)
        for target, value in (('solidworks_mcp.automation.build_assembly._assembly', (None, self.doc)),
                              ('solidworks_mcp.automation.build_assembly._as_component', self.wheel)):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_part_is_edited_and_left_again(self):
        with parts.edit_component('wheel-1') as edit:
            self.assertEqual(edit.part.GetTitle(), 'wheel.SLDPRT')
        self.assertEqual(self.events, [('EditPart2', True, False, 0), 'EditAssembly', 'rebuild'])
        self.assertEqual({key: edit.result[key] for key in ('ok', 'component', 'part', 'status', 'references_added')},
                         {'ok': True, 'component': 'wheel-1', 'part': 'wheel.SLDPRT', 'status': 'swEditPartSuccessful',
                          'references_added': 0})
        self.assertIsNone(edit.part)

    def test_an_error_in_the_block_still_leaves_the_part(self):
        with self.assertRaises(ZeroDivisionError):
            with parts.edit_component('wheel-1') as edit:
                1 / 0
        self.assertIn('EditAssembly', self.events)
        self.assertFalse(edit.result['ok'])

    def test_refusals(self):
        self.wheel.GetPathName = lambda: 'C:/w/sub.SLDASM'
        with self.assertRaises(ValueError):
            with parts.edit_component('sub-1'):
                pass
        self.wheel.GetPathName = lambda: 'C:/w/wheel.SLDPRT'
        self.doc.EditPart2 = lambda *a: -2
        with self.assertRaises(RuntimeError) as caught:
            with parts.edit_component('wheel-1'):
                pass
        self.assertIn('swEditPartAsmMustBeSaved', str(caught.exception))
        self.assertNotIn('EditAssembly', self.events)


SKELETON = ("axle_d = model.parameter('axle_d', 4.0)\n"
            "fit = model.parameter('fit', 0.3)\n"
            "height = model.parameter('wheel_height', 5.0)\n"
            "model.port('hub', (0, height, 0), (0, 1, 0))\n"
            "model.plane('ground', points=((0, 0, 0), (1, 0, 0), (0, 0, 1)))\n")
MASTER = """asm = assembly('Master set')
m = asm.master('skeleton', 'skeleton.py', 'parts/skeleton.SLDPRT')
d, fit = m.parameter('axle_d'), m.parameter('fit')
axle = asm.part_from_program('axle', 'axle.py', 'parts/axle.SLDPRT', parameters={'d': d})
wheel = asm.part_from_program('wheel', 'wheel.py', 'parts/wheel.SLDPRT', parameters={'bore': d + fit},
                              at=m.point('hub'))
asm.mate.concentric(wheel.port('bore'), m.port('hub'), name='wheel_on_hub')
asm.mate.coincident(wheel.port('bore'), m.port('hub'), name='wheel_at_hub')
asm.check.clearance(axle, wheel, min=0.1, max=0.3)
"""


class MasterTests(unittest.TestCase):
    """A master part that holds the skeleton (asm.master)."""

    def setUp(self):
        folder, self.folder = folder_with_programs()
        self.addCleanup(folder.cleanup)
        (self.folder / 'skeleton.py').write_text(SKELETON, encoding='utf-8')

    def master(self, parameters=None, code=MASTER):
        return programs.resolve(programs.run_assembly_program(code, parameters, str(self.folder)), str(self.folder))

    def test_the_skeleton_gives_the_parameters_and_the_points(self):
        program = self.master()
        components = {item['name']: item for item in program['components']}
        self.assertEqual((components['skeleton']['at'], components['skeleton']['fixed']), ([0.0, 0.0, 0.0], True))
        self.assertEqual(components['wheel']['at'], [0.0, 5.0, 0.0])
        self.assertEqual(program['master'], 'skeleton')
        self.assertEqual(program['parameters']['wheel_height'], {'value': 5.0, 'default': 5.0, 'master': True})
        self.assertEqual([part['parameters'] for part in program['parts']], [{}, {'d': 4.0}, {'bore': 4.3}])
        moved = self.master({'wheel_height': 8, 'axle_d': 5})
        self.assertEqual({item['name']: item['at'] for item in moved['components']}['wheel'], [0.0, 8.0, 0.0])
        self.assertEqual(moved['parts'][0]['parameters'], {'wheel_height': 8.0, 'axle_d': 5.0})
        self.assertEqual(moved['parts'][2]['parameters'], {'bore': 5.3})

    def test_the_draft_leaves_the_skeleton_out_of_boxes_and_measures_mates_on_it(self):
        drafted = programs.draft(self.master({'wheel_height': 8}))
        components = {item['name']: item for item in drafted['components']}
        self.assertNotIn('box_mm', components['skeleton'])
        self.assertEqual(components['wheel']['box_mm'], [-10.0, 8.0, -10.0, 10.0, 18.0, 10.0])
        self.assertEqual([(item['name'], item['satisfied']) for item in drafted['mates']],
                         [('wheel_on_hub', True), ('wheel_at_hub', True)])
        self.assertEqual(drafted['warnings'], [])

    def test_a_master_parameter_rebuilds_the_skeleton_and_moves_what_stands_on_it(self):
        old = self.master()
        programs.part_actions(old, None, 'create')
        plan = programs.plan_edit(old, self.master({'wheel_height': 8}))
        self.assertEqual((plan['parts_rebuild'], plan['move'], plan['parameters']),
                         (['skeleton'], ['wheel'], {'wheel_height': [5.0, 8.0]}))

    def test_refusals(self):
        (self.folder / 'solid.py').write_text("model.prism('Box', [(0, 0), (1, 0), (1, 1), (0, 1)], 1)\n",
                                              encoding='utf-8')
        for code, parameters, error in (
                (MASTER, {'nope': 1}, 'UNKNOWN_PARAMETER'),
                (MASTER.replace("m.parameter('fit')", "m.parameter('gap')"), None, 'UNKNOWN_PARAMETER'),
                (MASTER.replace("at=m.point('hub')", "at=m.point('rim')"), None, 'UNKNOWN_ENTITY'),
                ("asm = assembly('x')\nasm.parameter('axle_d', 1)\n" + MASTER.split('\n', 1)[1], None,
                 'DUPLICATE_PARAMETER'),
                (MASTER.replace('skeleton.py', 'solid.py'), None, 'MASTER_HAS_SOLIDS'),
                (MASTER.replace("m = asm.master('skeleton', 'skeleton.py', 'parts/skeleton.SLDPRT')",
                                "m = asm.master('skeleton', 'skeleton.py', 'parts/skeleton.SLDPRT')\n"
                                "asm.master('second', 'skeleton.py', 'parts/second.SLDPRT')"), None, 'DUPLICATE_MASTER'),
                (MASTER.replace("'skeleton.py'", "'missing.py'"), None, 'CODE_FILE_NOT_FOUND')):
            with self.subTest(error=error, code=code[:40]), self.assertRaises(ProgramError) as caught:
                self.master(parameters, code)
            self.assertEqual(caught.exception.code, error)
        with self.assertRaises(ProgramError) as caught:
            programs.run_assembly_program(MASTER)                      # a relative code_path needs the folder
        self.assertEqual(caught.exception.code, 'INVALID_PATH')

    def test_edit_values_keep_the_master_parameters(self):
        record = {'program': self.master({'wheel_height': 8})}
        self.assertEqual(build._overrides(record, MASTER, None, {'fit': 0.5}, True, str(self.folder)),
                         {'axle_d': 4.0, 'fit': 0.5, 'wheel_height': 8.0})


class BrokenMateTests(unittest.TestCase):
    """A mate that SolidWorks calls broken (error 48, probe p41: the port of a skeleton rebuilt) is made again on any
    edit; a mate on a rebuilt part that does not hold too; a healthy mate elsewhere is left alone."""

    def test_which_mates_are_made_again(self):
        program = {'components': [{'name': 'skeleton', 'path': 'C:/s.SLDPRT'}, {'name': 'wheel', 'path': 'C:/w.SLDPRT'},
                                  {'name': 'lid', 'path': 'C:/l.SLDPRT'}, {'name': 'block', 'path': 'C:/b.SLDPRT'}],
                   'mates': [{'name': name, 'a': {'component': a}, 'b': {'component': b}}
                             for name, a, b in (('broken', 'wheel', 'skeleton'), ('healthy', 'lid', 'block'),
                                                ('near', 'wheel', 'lid'), ('gone', 'lid', 'block'))]}
        made = {name: {'native': name} for name in ('broken', 'healthy', 'near', 'gone')}
        errors = {'broken': (48, False), 'healthy': (0, False), 'near': (0, False)}
        checked = []

        def check(automation, doc, entry, errors, cache):
            checked.append(entry['native'])
            return (entry['native'] not in ('broken', 'near', 'gone'), None, None, None)
        for rebuilt, expected in ((set(), ['broken', 'gone']), ({'c:/l.sldprt'}, ['broken', 'near', 'gone'])):
            # With the lid rebuilt, its healthy mate is measured (and kept: it holds).
            with self.subTest(rebuilt=rebuilt):
                checked.clear()
                plan = {'mates_remove': [], 'mates_add': []}
                with patch('solidworks_mcp.automation.assembly_mates._errors', return_value=errors), \
                        patch('solidworks_mcp.automation.assembly_mates.check_made', side_effect=check), \
                        patch.object(build.os.path, 'normcase', side_effect=str.lower):
                    build._recheck_mates(None, None, program, plan, made, rebuilt)
                self.assertEqual(plan['mates_made_again'], expected)
                self.assertEqual('healthy' in checked, bool(rebuilt))


class ReferenceTests(unittest.TestCase):
    def test_the_helper_and_the_program_nodes_are_documented(self):
        from solidworks_mcp import server
        from solidworks_mcp.automation.shape_service import API
        self.assertIn('edit_component', server._namespace_names())
        for text in ('asm.parameter(', 'asm.part_from_program(', 'edit_component(', 'baseline', 'PART_EXISTS',
                     'parts_restored', 'asm.master('):
            self.assertIn(text, API['assembly'])


if __name__ == '__main__':
    unittest.main()
