"""Findings of the acceptance tests on copies of two projects, a game model and a printer accessory (19.12.2026).

6.46.0rc58 put the end-check points of an extrude (interiors) into the recipe topology: every definition edit of a part
built before it (all of the game model, built on rc55) then failed with TOPOLOGY_CHANGE_REQUIRED, even one that only
added print rules. Everything here runs without SolidWorks."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from solidworks_mcp.automation.model_delivery import instance_rules, resolve_replaces
from solidworks_mcp.automation.shape_parametric import comparable_topology
from solidworks_mcp.mesh_cleanup import write_binary_stl
from solidworks_mcp.print_project import bambu, build_print, plan_objects
from solidworks_mcp.shape_equations import plan_recipes, topology
from solidworks_mcp.shape_program import ProgramError, run_program
from tests.test_print_project import box, installed

# An edit here runs the memory guard of shape builds on a real SolidWorksAutomation: it must never restart SolidWorks.
os.environ['SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB'] = 'off'

PROGRAM = ("loop = [('line', (0, 0), (10, 0)), ('line', (10, 0), (10, 10)), ('line', (10, 10), (0, 10)),"
           " ('line', (0, 10), (0, 0))]\n"
           "model.extrude('Box', model.outline('BoxOutline', 'Top', loop), depth=3)\n")


def current_topology(source):
    program = run_program(source, None)
    return topology(plan_recipes(program, {}))


def keyed(entries):
    return json.dumps({entry['id']: comparable_topology(entry) for entry in entries}, sort_keys=True)


class RecipeTopologyTests(unittest.TestCase):
    def test_the_end_check_points_are_no_part_of_the_topology(self):
        entry = next(item for item in current_topology(PROGRAM) if item['id'] == 'Box')
        self.assertNotIn('interiors', entry['freeform'])
        self.assertNotIn('interior', entry['freeform'])

    def test_a_part_built_before_rc58_compares_equal(self):
        # A record of rc55-rc57: no interiors in the stored freeform key.
        stored = json.loads(json.dumps(current_topology(PROGRAM)))
        self.assertEqual(keyed(stored), keyed(current_topology(PROGRAM)))

    def test_a_part_built_by_rc58_to_rc61_compares_equal(self):
        # Those releases stored the five end-check points with the key.
        stored = json.loads(json.dumps(current_topology(PROGRAM)))
        for entry in stored:
            if isinstance(entry.get('freeform'), dict):
                entry['freeform']['interiors'] = [[1.0, 0.0, 1.0], [9.0, 0.0, 9.0]]
        self.assertNotEqual(json.dumps(stored, sort_keys=True),
                            json.dumps(current_topology(PROGRAM), sort_keys=True))
        self.assertEqual(keyed(stored), keyed(current_topology(PROGRAM)))

    def test_a_real_change_still_differs(self):
        changed = PROGRAM.replace('depth=3', 'depth=4')
        self.assertNotEqual(keyed(current_topology(PROGRAM)), keyed(current_topology(changed)))


OPTIONS = ("door = model.prism('Door_AMS', [(0, 0), (20, 0), (20, 30), (0, 30)], 3, axis='Z')\n"
           "emblem = model.prism('Emblem_AMS', [(5, 5), (15, 5), (15, 15), (5, 15)], 1, center=(0, 0, 2), axis='Z')\n"
           "arm = model.prism('Arm_AMS_Red', [(30, 0), (80, 0), (80, 6), (30, 6)], 4, axis='Z')\n"
           "model.print_option('Door_AMS', [door, emblem], replaces=['Door', 'Emblem'], plate='AMS')\n"
           "model.print_option('Arm_AMS', [arm], replaces=['Arm'], plate='AMS')\n")


class PrintOptionTests(unittest.TestCase):
    """The AMS variants of the game model: two objects on one option plate, replacing bodies of other parts."""

    def test_replaces_may_name_bodies_of_other_parts_but_members_must_exist(self):
        options = run_program(OPTIONS, None)['print']['options']
        self.assertEqual([(item['name'], item.get('plate'), item['replaces']) for item in options],
                         [('Door_AMS', 'AMS', ['Door', 'Emblem']), ('Arm_AMS', 'AMS', ['Arm'])])
        with self.assertRaises(ProgramError) as caught:
            run_program(OPTIONS.replace("[arm], replaces", "['Arm_Typo'], replaces"), None)
        self.assertEqual(caught.exception.code, 'UNKNOWN_COMPONENT')

    def test_options_of_one_plate_stay_two_objects(self):
        rules = run_program(OPTIONS, None)['print']
        bodies = [{'name': name} for name in ('Door_AMS', 'Emblem_AMS', 'Arm_AMS_Red')]
        objects = plan_objects(bodies, rules)
        self.assertEqual([(item['name'], item['option'], item['bodies']) for item in objects],
                         [('OPTION Door_AMS', 'AMS', ['Door_AMS', 'Emblem_AMS']), ('OPTION Arm_AMS', 'AMS', ['Arm_AMS_Red'])])

    def test_one_option_plate_names_everything_it_replaces(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'stl').mkdir()
            shapes = {'Door': ((0, 0, 0), (20, 30, 3), '#1E1E20'), 'Arm': ((0, 0, 0), (50, 6, 4), '#C81616'),
                      'Door_AMS': ((0, 0, 0), (20, 30, 3), '#1E1E20'), 'Emblem_AMS': ((5, 5, 3), (15, 15, 4), '#C81616'),
                      'Arm_AMS_Red': ((0, 0, 0), (50, 6, 4), '#C81616')}
            bodies = []
            for name, (low, high, colour) in shapes.items():
                write_binary_stl(root / 'stl' / f'{name}.stl', box(low, high))
                bodies.append({'name': name, 'stl': f'stl/{name}.stl', 'colour': colour})
            rules = {'options': [{'name': 'Door_AMS', 'components': ['Door_AMS', 'Emblem_AMS'], 'plate': 'AMS',
                                  'replaces': ['Door']},
                                 {'name': 'Arm_AMS', 'components': ['Arm_AMS_Red'], 'plate': 'AMS',
                                  'replaces': ['Arm']}]}
            with patch.object(bambu, 'installation', return_value=installed()):
                section = build_print(root, bodies, {}, rules, None, 'probe', None)
        project = section['project']
        self.assertEqual([plate['name'].split(' - ')[0] for plate in project['plates']],
                         ['#1E1E20', '#C81616', 'OPTION AMS (instead of Door, Arm)'])
        self.assertEqual(project['check']['objects'], 4)
        self.assertTrue(project['check']['passed'])

    def test_an_option_prints_with_the_side_it_names_down(self):
        rules = run_program(OPTIONS.replace("plate='AMS')\nmodel.print_option('Arm_AMS'",
                                            "plate='AMS', down=(0, 0, -1))\nmodel.print_option('Arm_AMS'"), None)['print']
        self.assertEqual(rules['options'][0]['down'], [0., 0., -1.])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'stl').mkdir()
            bodies = []
            for name, low, high in (('Door_AMS', (0, 0, 0), (20, 30, 3)), ('Emblem_AMS', (5, 5, 3), (15, 15, 4)),
                                    ('Arm_AMS_Red', (30, 0, 0), (80, 6, 4))):
                write_binary_stl(root / 'stl' / f'{name}.stl', box(low, high))
                bodies.append({'name': name, 'stl': f'stl/{name}.stl', 'colour': '#1E1E20'})
            with patch.object(bambu, 'installation', return_value=installed()):
                section = build_print(root, bodies, {'project': False}, rules, None, 'probe', None)
        rows = {row['body']: row for row in section['stl']}
        self.assertEqual((rows['Door_AMS']['down'], rows['Door_AMS']['chosen']), ([0., 0., -1.], 'program'))
        with self.assertRaises(ProgramError):
            run_program(OPTIONS.replace("plate='AMS')\nmodel.print_option('Arm_AMS'",
                                        "plate='AMS', down=(0, 0))\nmodel.print_option('Arm_AMS'"), None)

    def test_an_assembly_names_the_replaced_bodies_of_other_parts(self):
        rules = run_program(OPTIONS, None)['print']
        members = {'Door_AMS': ['Door_AMS'], 'Emblem_AMS': ['Emblem_AMS'], 'Arm_AMS_Red': ['Arm_AMS_Red']}
        found, mapped = instance_rules('Options-1', rules, members)
        self.assertEqual([(item['plate'], item['replaces']) for item in found['options']],
                         [('Options-1 AMS', ['Door', 'Emblem']), ('Options-1 AMS', ['Arm'])])
        bodies = [{'name': name} for name in ('Building-1:Door', 'Building-1:Emblem', 'Crane-1:Arm',
                                              'Options-1:Door_AMS', 'Options-1:Emblem_AMS',
                                              'Options-1:Arm_AMS_Red')]
        resolve_replaces(found, bodies)
        self.assertEqual([item['replaces'] for item in found['options']],
                         [['Building-1:Door', 'Building-1:Emblem'], ['Crane-1:Arm']])
        # Two instances of a body name: the name stays as given.
        resolve_replaces(found := {'options': [{'replaces': ['Door']}]},
                         [{'name': 'a-1:Door'}, {'name': 'a-2:Door'}])
        self.assertEqual(found['options'][0]['replaces'], ['Door'])


# The ten filaments of the game model's print project.
PALETTE = ['#969692', '#777A7F', '#4E5156', '#964430', '#C4BA94', '#1E1E20', '#C81616', '#F0BC12', '#D6AC26', '#BABCC0']


class ColourToleranceTests(unittest.TestCase):
    """The parts of the game model coloured one black #1E1E20 and #222225, one steel #787B80 and #76797E, one silver
    #BABCC0 and #BEC0C4: 13 filaments and 15 plates instead of the 10 and 12 of the user's project."""

    def build(self, shapes, options):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'stl').mkdir()
            bodies = []
            for index, (name, colour) in enumerate(shapes):
                write_binary_stl(root / 'stl' / f'{name}.stl', box((0, 0, 0), (10 + index, 4, 6)))
                bodies.append({'name': name, 'stl': f'stl/{name}.stl', 'colour': colour})
            with patch.object(bambu, 'installation', return_value=installed()):
                return build_print(root, bodies, options, None, None, 'probe', None)['project']

    def test_shades_of_one_colour_print_with_one_filament(self):
        shapes = [('Rivet', '#1E1E20'), ('Turret', '#222225'), ('Tray', '#787B80'), ('Lintel', '#76797E'),
                  ('Red', '#C81616')]
        project = self.build(shapes, {})
        self.assertEqual([item['colour'] for item in project['filaments']], ['#1E1E20', '#787B80', '#C81616'])
        self.assertEqual(project['colours_merged'], {'#222225': '#1E1E20', '#76797E': '#787B80'})
        self.assertEqual(len(project['plates']), 3)
        apart = self.build(shapes, {'colour_tolerance': 0})
        self.assertEqual(len(apart['filaments']), 5)
        self.assertNotIn('colours_merged', apart)

    def test_the_colours_of_a_real_palette_stay_apart(self):
        from solidworks_mcp.print_project import COLOUR_TOLERANCE, _colour_distance
        nearest = min(_colour_distance(a, b) for i, a in enumerate(PALETTE) for b in PALETTE[i + 1:])
        self.assertGreater(nearest, 2 * COLOUR_TOLERANCE)

    def test_the_option_is_checked_and_reaches_the_server(self):
        import jsonschema
        from solidworks_mcp import server
        from solidworks_mcp.print_project import PrintError, print_options
        self.assertEqual(print_options({'colour_tolerance': 20})['colour_tolerance'], 20)
        for wrong in (-1, 65, True, 'x'):
            with self.assertRaises(PrintError):
                print_options({'colour_tolerance': wrong})
        schema = server._full_tool('export_model').inputSchema
        call = {'document_path': 'C:/a.SLDPRT', 'expected_revision': 'r', 'directory': 'C:/out'}
        jsonschema.validate({**call, 'print_settings': {'colour_tolerance': 0}}, schema)
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate({**call, 'print_settings': {'colour_tolerance': 100}}, schema)


class PartMeshTests(unittest.TestCase):
    """H-17 kept the mesh of every part without a program face by face: creating the flip node of the printer accessory
    took 97 s for the 16 178 faces of the flipper arms (7.8 s as one 3MF of the part)."""

    def run_keep(self, faces, native):
        from types import SimpleNamespace
        import numpy as np
        from solidworks_mcp.automation import assembly_build
        calls = {'native': 0, 'faces': 0}
        with tempfile.TemporaryDirectory() as folder:
            part = Path(folder) / 'Arms.SLDPRT'
            part.write_bytes(b'part')
            body = SimpleNamespace(Name='Arms', GetFaceCount=lambda: faces)
            model = SimpleNamespace(GetBodies2=lambda kind, visible: [body])
            item = SimpleNamespace(GetPathName=lambda: str(part), GetModelDoc2=lambda: model)
            triangle = np.array([[[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]]])

            def native_mesh(automation, model, bodies):
                calls['native'] += 1
                return [triangle] if native else None

            def face_mesh(body):
                calls['faces'] += 1
                return {'triangles': triangle}
            cache = (Path(folder) / 'mesh.stl', Path(folder) / 'mesh.json')
            with patch('solidworks_mcp.automation.assembly_reading.components', return_value=[item]), \
                    patch('solidworks_mcp.automation.assembly_program.cached_part_mesh', return_value=None), \
                    patch('solidworks_mcp.automation.assembly_program.part_mesh_cache', return_value=cache), \
                    patch('solidworks_mcp.automation.native_mesh.body_mesh', side_effect=face_mesh), \
                    patch.object(assembly_build, 'native_part_mesh', side_effect=native_mesh), \
                    patch.object(assembly_build, 'typed', side_effect=lambda obj, name: obj):
                assembly_build.keep_part_meshes(object(), object())
            self.assertTrue(cache[0].is_file())
        return calls

    def test_a_large_part_is_meshed_by_one_3mf(self):
        self.assertEqual(self.run_keep(16178, native=True), {'native': 1, 'faces': 0})

    def test_a_small_part_stays_face_by_face(self):
        self.assertEqual(self.run_keep(40, native=True), {'native': 0, 'faces': 0 + 1})

    def test_a_failed_3mf_falls_back_to_the_faces(self):
        self.assertEqual(self.run_keep(16178, native=False), {'native': 1, 'faces': 1})


class CopiedPartTests(unittest.TestCase):
    """The MCP check of 6.46.0rc62 edited a copy of the game model's building: the answer named the user's original as
    its document, the path the record kept from the part's creation."""

    def test_an_edit_of_a_copied_part_answers_and_records_where_it_is(self):
        from contextlib import ExitStack, nullcontext
        from types import SimpleNamespace
        from unittest.mock import Mock
        from solidworks_mcp.automation import SolidWorksAutomation
        module = 'solidworks_mcp.automation.shape_service.'
        code = 'model.dome("Cap", 4, 2)'
        sw = SolidWorksAutomation()
        doc = SimpleNamespace(GetSaveFlag=False)
        sw._sw_app = SimpleNamespace(ActiveDoc=doc, CloseDoc=Mock())
        written = []
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            path = Path(directory) / 'copy.SLDPRT'
            path.write_bytes(b'copy')
            record = {'source': code, 'program': run_program(code),
                      'native': {'document': 'D:/Original/Project/SW/part.SLDPRT'}}
            stack.enter_context(patch.object(sw, 'get_active_doc', return_value=(doc, None)))
            stack.enter_context(patch.object(sw, '_get_doc_path', return_value=str(path)))
            stack.enter_context(patch.object(sw, 'ui_preflight', return_value=None))
            stack.enter_context(patch(module + 'read_record', return_value=record))
            stack.enter_context(patch(module + 'observed_revision', side_effect=['before', 'after']))
            stack.enter_context(patch(module + 'global_values', return_value={}))
            stack.enter_context(patch(module + 'prepare_reconcile', return_value=(
                {'remove': [], 'build': [], 'added_parameters': []}, [], [])))
            stack.enter_context(patch(module + 'update_native', return_value={'edit_strategy': 'in_place'}))
            stack.enter_context(patch(module + 'write_record',
                                      side_effect=lambda doc, kept: written.append(kept['native']['document'])))
            stack.enter_context(patch(module + 'atomic_json_write'))
            stack.enter_context(patch.object(sw, 'save_document', return_value={'success': True}))
            stack.enter_context(patch(module + 'command_scope', side_effect=lambda app: nullcontext()))
            stack.enter_context(patch(module + 'focus_bodies', return_value={'verified': True}))
            # The checkpoint of the edit stays in this test's folder.
            stack.enter_context(patch(module + 'tempfile.gettempdir', return_value=directory))
            result = sw.execute_model_code(code, mode='edit', document_path=str(path), expected_revision='before',
                                           observe=False)
        self.assertTrue(result['success'], result)
        self.assertEqual(result['data']['document'], str(path))
        self.assertEqual(written, [str(path)])


class TouchingBodyCreaseTests(unittest.TestCase):
    """compare_mesh read where model bodies touch (a turret on its base, a stripe flush in its pocket) as a missing and
    an extra crease: 12 findings on a model equal to its reference (the remark of the MCP check of R-07, rc58)."""

    @staticmethod
    def box(low, high):
        import trimesh
        mesh = trimesh.creation.box(extents=np.subtract(high, low))
        mesh.apply_translation(np.add(low, high) / 2)
        return mesh

    def model(self, bodies):
        names = sorted(bodies)
        return {'triangles': np.vstack([bodies[name].triangles for name in names]),
                'body': np.concatenate([np.full(len(bodies[name].triangles), i) for i, name in enumerate(names)]),
                'bodies': names}

    def findings(self, bodies, reference):
        from solidworks_mcp.mesh_compare import compare_meshes
        result = compare_meshes(self.model(bodies), reference.triangles, tolerance_mm=.2, metrics=['creases'])
        return sorted(item['kind'] for item in result.get('findings') or [])

    def test_touching_bodies_read_as_their_outer_skin(self):
        import trimesh
        base_full = self.box((-20, 0, -20), (20, 10, 20))
        base = trimesh.boolean.difference([base_full, self.box((-15, 9, 10), (15, 10.0001, 14))], engine='manifold')
        bodies = {'Base': base, 'Stripe': self.box((-15, 9, 10), (15, 10, 14)),
                  'Turret': self.box((-6, 10, -6), (6, 20, 6))}
        skin = trimesh.boolean.union([base_full, bodies['Turret']], engine='manifold')
        self.assertEqual(self.findings(bodies, skin), [])

    def test_a_real_difference_on_touching_bodies_stays_a_finding(self):
        import trimesh
        base, turret = self.box((-20, 0, -20), (20, 10, 20)), self.box((-6, 10, -6), (6, 20, 6))
        skin = trimesh.boolean.union([base, turret], engine='manifold')
        moved = self.findings({'Base': base, 'Turret': self.box((-5, 10, -6), (7, 20, 6))}, skin)
        self.assertTrue(moved and set(moved) == {'CREASE_SHIFT'}, moved)
        groove = trimesh.boolean.difference([skin, self.box((-20.5, 8, -1), (20.5, 10.5, 1))], engine='manifold')
        self.assertIn('CREASE_MISSING', self.findings({'Base': base, 'Turret': turret}, groove))

    def test_one_body_reads_as_before(self):
        from solidworks_mcp import mesh_features as features
        triangles = np.asarray(self.box((-20, 0, -20), (20, 10, 20)).triangles, float)
        low, high = triangles.reshape(-1, 3).min(axis=0), triangles.reshape(-1, 3).max(axis=0)
        plain = features.crease_points(triangles, low, high, step_mm=2.)
        labelled = features.crease_points(triangles, low, high, step_mm=2., bodies=np.zeros(len(triangles), int))
        for key in plain:
            np.testing.assert_array_equal(plain[key], labelled[key])


class MovedMeshTests(unittest.TestCase):
    """The module of a printer accessory (a mesh left out of every check) moved over the bracket beam, and its plug hit
    the beam on the printer; the edit said nothing. The programs are compiled ones (a hand-written dictionary of joints
    hid that a program holds them as a list, and every edit that moved a mesh of an assembly with a motion check stopped
    after its parts were rebuilt)."""

    CODE = """
asm = assembly('Flip')
base = asm.part('Base', 'Base.SLDPRT', at=(0, 0, 0), fixed=True)
module = asm.part('Module', 'Module.SLDPRT', at=(0, %s, 0), fixed=False)
arm = asm.part('Arm', 'Arm.SLDPRT', at=(%s, 40, 0), fixed=False)
"""

    def setUp(self):
        import tempfile
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        for name in ('Base', 'Module', 'Arm'):
            with open(f'{self.folder}/{name}.SLDPRT', 'wb') as handle:
                handle.write(name.encode())

    def program(self, tail, module=10, arm=0):
        from solidworks_mcp.automation.assembly_program import resolve, run_assembly_program
        program = run_assembly_program(self.CODE % (module, arm) + tail, folder=self.folder)
        resolve(program, self.folder)
        return program

    def warnings(self, tail, moved='Module'):
        from solidworks_mcp.automation import assembly_program
        old = self.program(tail)
        new = self.program(tail, **({'module': 110} if moved == 'Module' else {'arm': 5}))
        drafts = {'Module': {'mesh': 'C:/Module.mesh.stl', 'box': [[0, 0, 0], [1, 1, 1]]},
                  'Arm': {'box': [[0, 0, 0], [1, 1, 1]]}, 'Base': {'box': [[0, 0, 0], [1, 1, 1]]}}
        with patch.object(assembly_program, 'draft_of', side_effect=lambda program, item: drafts[item['name']]):
            return assembly_program.moved_mesh_warnings(old, new, assembly_program.plan_edit(old, new))

    def test_a_moved_mesh_left_out_of_every_check_is_named(self):
        found = self.warnings("asm.check.no_interference(exclude=['Module'])\n")
        self.assertEqual([(item['code'], item['component'], item['moved_mm']) for item in found],
                         [('MESH_COMPONENT_UNCHECKED', 'Module', 100.0)])

    def test_a_mesh_some_check_measures_is_not_named(self):
        self.assertEqual(self.warnings('asm.check.no_interference()\n'), [])
        self.assertEqual(self.warnings('asm.check.clearance(module, base, min=1)\n'), [])
        self.assertEqual(self.warnings("flip = asm.joint('flip', module, axis=((0, 0, 0), (1, 0, 0)))\n"
                                       'asm.check.motion(flip, angles=[0, 10, 20])\n'), [])

    def test_a_moved_part_with_a_program_is_not_named(self):
        self.assertEqual(self.warnings('', moved='Arm'), [])

    def test_a_motion_of_another_part_does_not_measure_the_mesh(self):
        found = self.warnings("flip = asm.joint('flip', arm, axis=((0, 0, 0), (1, 0, 0)))\n"
                              'asm.check.motion(flip, angles=[0, 10, 20])\n')
        self.assertEqual([item['component'] for item in found], ['Module'])

    def test_a_server_holding_an_older_assembly_program_gives_no_warning(self):
        from solidworks_mcp.automation import assembly_build, assembly_program
        saved = assembly_program.moved_mesh_warnings
        del assembly_program.moved_mesh_warnings
        try:
            self.assertEqual(assembly_build.moved_mesh_warnings({'components': []}, {'components': []}, {}), [])
        finally:
            assembly_program.moved_mesh_warnings = saved


class EditOrderTests(unittest.TestCase):
    """What can fail without SolidWorks fails before the history entry and before a part is rebuilt; a failure
    after them names the entry and the parts, and mode=revert as the next call."""

    def edit(self, warnings=None, change=None, history=None):
        from types import SimpleNamespace
        from solidworks_mcp.automation import assembly_build as build
        from solidworks_mcp.automation import assembly_parts, assembly_reading
        doc = SimpleNamespace(GetSaveFlag=lambda: False, GetComponentByName=lambda name: object())
        program = {'components': [], 'parts': [{'component': 'Lid', 'path': 'C:/w/Lid.SLDPRT'}]}
        record = {'program': {'components': []}, 'names': {'Base': 'Base-1'}}
        actions = [{'component': 'Lid', 'file': 'Lid.SLDPRT', 'path': 'C:/w/Lid.SLDPRT', 'action': 'rebuild'}]
        with patch.object(build, '_active_assembly', return_value=doc), \
                patch.object(assembly_reading, 'assembly_revision', return_value='r1'), \
                patch.object(build, 'part_actions', return_value=actions), \
                patch.object(assembly_parts, 'refuse_conflicts'), \
                patch.object(build, 'plan_edit', return_value={'parts_rebuild': ['Lid']}), \
                patch.object(build, 'moved_mesh_warnings', side_effect=warnings or (lambda *a: [])), \
                patch.object(build, 'keep_history', side_effect=history or (lambda path: 'C:/h/0001.SLDASM')) as kept, \
                patch.object(assembly_parts, 'update_parts', return_value=(doc, [
                    {'component': 'Lid', 'file': 'Lid.SLDPRT', 'action': 'rebuilt'}])) as updated, \
                patch.object(build, '_change_assembly', side_effect=change or (lambda *a: {'status': 'done'})):
            try:
                answer = build._edit(None, 'code', program, record, 'C:/w/A.SLDASM', 'r1', 0.)
            except Exception as exc:
                answer = exc
        return answer, kept.call_count, updated.call_count

    def test_a_failing_warning_leaves_no_history_entry_and_no_new_part(self):
        answer, kept, updated = self.edit(warnings=AttributeError("'list' object has no attribute 'get'"))
        self.assertIsInstance(answer, AttributeError)
        self.assertEqual((kept, updated), (0, 0))

    def test_a_failure_after_the_parts_names_them_and_the_entry(self):
        from solidworks_mcp.error_actions import recovery_actions
        answer, kept, updated = self.edit(change=RuntimeError('boom'))
        self.assertEqual((kept, updated), (1, 1))
        self.assertEqual(answer.details['history'], 'C:/h/0001.SLDASM')
        self.assertEqual(answer.details['parts_changed'],
                         [{'component': 'Lid', 'file': 'Lid.SLDPRT', 'action': 'rebuilt'}])
        first = recovery_actions('SHAPE_PROGRAM_FAILED', 'execute_model_code',
                                 {'mode': 'edit', 'document_path': 'C:/w/A.SLDASM'}, answer.details)[0]
        self.assertEqual(first['arguments'], {'mode': 'revert', 'document_path': 'C:/w/A.SLDASM'})
        self.assertIn('Lid.SLDPRT', first['why'])

    def test_an_edit_that_works_answers_what_the_assembly_did(self):
        self.assertEqual(self.edit()[0], {'status': 'done'})


if __name__ == '__main__':
    unittest.main()
