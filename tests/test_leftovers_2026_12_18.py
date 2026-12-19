"""The parts of the improvements of 18.12.2026 left after 6.46.0rc58, done in 6.46.0rc60: the print project of an
assembly by bodies (R-03), asm.pocket (R-10), 60-degree and cosmetic threads (H-20) and the draft cache per component
(R-04). Everything here runs without SolidWorks."""

import math
import tempfile
import unittest
from types import SimpleNamespace


class AssemblyPrintRulesTests(unittest.TestCase):
    """R-03: the print rules of a part program for each component instance of an assembly."""

    def test_rules_and_components_take_the_instance_name(self):
        from solidworks_mcp.automation.model_delivery import instance_rules
        rules = {'settings': {'Turret': {'supports': 'tree'}},
                 'groups': [{'name': 'Arm', 'components': ['Turret', 'Boom'], 'down': [0, -1, 0]}],
                 'options': [{'name': 'Alt', 'components': ['BoomAlt'], 'replaces': ['Boom']}]}
        found, mapped = instance_rules('crane-2', rules, {'Turret': ['Turret'], 'Boom': ['Boom'], 'Arm': []})
        self.assertEqual(found['settings'], {'crane-2:Turret': {'supports': 'tree'}})
        self.assertEqual(found['groups'], [{'name': 'crane-2 Arm', 'components': ['crane-2:Turret', 'crane-2:Boom'],
                                            'down': [0, -1, 0]}])
        self.assertEqual(found['options'][0]['replaces'], ['crane-2:Boom'])
        self.assertEqual(mapped['crane-2:Turret'], ['crane-2:Turret'])
        self.assertEqual(instance_rules('a-1', None, None), ({'settings': {}, 'groups': [], 'options': []}, {}))

    def test_a_group_of_a_part_is_one_object_per_instance(self):
        from solidworks_mcp.automation.model_delivery import instance_rules
        from solidworks_mcp.print_project import plan_objects
        rules = {'groups': [{'name': 'Arm', 'components': ['Turret', 'Boom']}]}
        bodies, merged, components = [], {'settings': {}, 'groups': [], 'options': []}, {}
        for instance in ('crane-1', 'crane-2'):
            found, mapped = instance_rules(instance, rules, {})
            merged['groups'] += found['groups']
            components.update(mapped)
            bodies += [{'name': f'{instance}:{name}'} for name in ('Base', 'Turret', 'Boom')]
        objects = plan_objects(bodies, merged, components)
        self.assertEqual(sorted(entry['name'] for entry in objects),
                         ['crane-1 Arm', 'crane-1:Base', 'crane-2 Arm', 'crane-2:Base'])
        arm = next(entry for entry in objects if entry['name'] == 'crane-2 Arm')
        self.assertEqual(arm['bodies'], ['crane-2:Turret', 'crane-2:Boom'])


BASE = "model.rounded_prism('Base', 60, 40, 10, 0, center=(0, 5, 0), axis='Y')\n"
BUILDING = "model.rounded_prism('Building', {width}, 15, 12, 0, center=(0, 6, 0), axis='Y')\n"


class PocketTests(unittest.TestCase):
    """R-10: asm.pocket cuts the footprint of a component into the program of its host, top down."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()

    def program(self, at_y=9.2, width=20, host='base', extra=''):
        from solidworks_mcp.automation import assembly_program as ap
        code = ("asm = assembly('Kit')\n"
                f"base = asm.part_from_program('base', code={BASE!r}, output_path='parts/base.SLDPRT', fixed=True)\n"
                f"bld = asm.part_from_program('bld', code={BUILDING.format(width=width)!r}, "
                f"output_path='parts/bld.SLDPRT', at=(10, {at_y}, 5), fixed=True)\n"
                f"asm.pocket({host}, bld, 0.8, clearance=0.25)\n" + extra)
        program = ap.run_assembly_program(code, folder=self.folder)
        ap.resolve(program, self.folder)
        return program

    def test_a_seated_tool_cuts_its_footprint_into_the_host_program(self):
        from solidworks_mcp.automation import assembly_program as ap
        from solidworks_mcp.shape_draft import draft_components
        program = self.program()
        pocket = program['pockets'][0]['result']
        area = 20.5 * 15.5 - (4 - math.pi) * .25 ** 2
        self.assertAlmostEqual(pocket['removed_mm3'], area * .8, delta=.5)
        self.assertEqual((pocket['bodies'], pocket['renamed']), (['Base'], {'Base': 'Pocket_bld'}))
        self.assertEqual(pocket['floor_mm'], [0., 9.2, 0.])
        part = ap.part_of(program, program['components'][0]['path'])
        self.assertIn("model.extrude('Pocket_bld'", part['text'])
        drafted = draft_components(ap._compiled(part['text'], {}))
        self.assertAlmostEqual(drafted['Pocket_bld']['solid'].volume(), 24000. - area * .8, delta=.5)
        self.assertEqual(ap.draft(program)['pockets'][0]['bodies'], ['Base'])

    def test_a_changed_tool_changes_the_host_program(self):
        from solidworks_mcp.automation import assembly_program as ap
        first, wider = self.program(), self.program(width=24)
        texts = [ap.part_of(p, p['components'][0]['path']) for p in (first, wider)]
        self.assertNotEqual(texts[0]['sha256'], texts[1]['sha256'])
        self.assertNotEqual(ap.part_program_hash(texts[0]), ap.part_program_hash(texts[1]))

    def test_a_tool_on_the_host_cuts_nothing_and_says_so(self):
        from solidworks_mcp.automation import assembly_program as ap
        program = self.program(at_y=10)
        self.assertEqual(program['pockets'][0]['result']['warning'], 'POCKET_NO_EFFECT')
        self.assertNotIn('model.extrude', ap.part_of(program, program['components'][0]['path'])['text'])
        self.assertIn('POCKET_NO_EFFECT', [w['code'] for w in ap.draft(program)['warnings']])

    def test_the_host_must_be_built_by_its_program_here(self):
        from solidworks_mcp.automation import assembly_program as ap
        from solidworks_mcp.shape_program import ProgramError
        code = ("asm = assembly('Kit')\nbase = asm.part('base', 'parts/base.SLDPRT', fixed=True)\n"
                f"bld = asm.part_from_program('bld', code={BUILDING.format(width=20)!r}, output_path='parts/b.SLDPRT')\n"
                "asm.pocket(base, bld, 0.8)\n")
        with self.assertRaises(ProgramError) as caught:
            ap.run_assembly_program(code, folder=self.folder)
        self.assertEqual(caught.exception.code, 'POCKET_HOST')
        with self.assertRaises(ProgramError) as caught:
            self.program(extra="asm.pocket(base, bld, 0)\n")
        self.assertIn(caught.exception.code, ('INVALID_POCKET', 'INVALID_PARAMETER'))


ROD = "rod = model.revolve('Rod', [(0, 0), (0, 4), (20, 4), (20, 0)], axis='Y')\n"


class ThreadTests(unittest.TestCase):
    """H-20: the 60-degree profile and the cosmetic thread."""

    def test_a_v60_thread_is_one_ridge_of_its_trapezoid(self):
        from solidworks_mcp.shape_draft import draft_components
        from solidworks_mcp.shape_program import run_program
        program = run_program(ROD + "model.thread('Th', rod, radius=4, pitch=1.5, length=15, depth=0.8, "
                                    "center=(0, 2, 0), profile='v60')\n", None)
        drafted = draft_components(program)
        coil = drafted['Th_Coil']['solid']
        self.assertEqual(len(coil.decompose()), 1)
        overlap, crest = .04, 1.5 / 8
        area = (crest + crest + 2 * (.8 + overlap) * math.tan(math.radians(30))) / 2 * (.8 + overlap)
        expected = area * 10 * math.hypot(2 * math.pi * 4.3, 1.5)
        self.assertAlmostEqual(coil.volume(), expected, delta=expected * .02)
        box = drafted['Th']['solid'].bounding_box()
        self.assertAlmostEqual(box[3], 4.8, places=2)

    def test_a_v60_thread_too_deep_for_its_pitch_is_refused(self):
        from solidworks_mcp.shape_program import ProgramError, run_program
        with self.assertRaises(ProgramError) as caught:
            run_program(ROD + "model.thread('Th', rod, radius=4, pitch=1, length=10, depth=0.9, profile='v60')\n", None)
        self.assertEqual(caught.exception.code, 'THREAD_FLANKS_TOUCH')

    def test_the_native_section_is_its_corners_and_a_change_rebuilds_it(self):
        import solidworks_mcp.shape_equations as equations
        from solidworks_mcp.shape_program import run_program
        stamps = []
        for depth in (.8, .7):
            program = run_program(ROD + f"model.thread('Th', rod, radius=4, pitch=1.5, length=15, depth={depth}, "
                                        "center=(0, 2, 0), profile='v60')\n", None)
            spec = next(item for item in equations.plan_recipes(program, {}) if item['id'] == 'Th_Coil')
            section = next(item for item in spec['sketches'] if item['name'] == 'Th_Coil_Section')
            self.assertEqual((section['mode'], section['curves'], len(section['polygon_model'])), ('normal', [], 4))
            stamps.append([v for v in spec['variant'].split('|') if v.startswith('thread_v60_')][0])
            corners = section['polygon_model']
            radial = sorted(round(math.hypot(p[0], p[2]), 3) for p in corners)
            self.assertEqual(radial[-1], round(4 + depth, 3))
        self.assertNotEqual(stamps[0], stamps[1])

    def test_a_cosmetic_thread_is_a_helper_on_its_host(self):
        from solidworks_mcp.automation.shape_threads import thread_diameter
        from solidworks_mcp.shape_draft import draft_components
        from solidworks_mcp.shape_program import run_program
        import solidworks_mcp.shape_equations as equations
        program = run_program(ROD + "th = model.thread('Th', rod, radius=4, pitch=1.25, length=12, depth=0.68, "
                                    "center=(0, 20, 0), profile='cosmetic')\nmodel.appearance(th, '#C0C0C0')\n", None)
        drafted = draft_components(program)
        self.assertTrue(drafted['Th']['helper'])
        self.assertIsNone(drafted['Rod'].get('consumed_by'))
        plan = next(item for item in equations.plan_recipes(program, {}) if item['id'] == 'Th')['freeform']
        self.assertEqual((plan['host'], plan['axis'], plan['center']), ('Rod', 'Y', [0., 20., 0.]))
        self.assertAlmostEqual(thread_diameter(plan), 6.64)
        self.assertAlmostEqual(thread_diameter({**plan, 'internal': True}), 9.36)

    def test_the_round_edge_on_the_axis_nearest_the_start(self):
        from solidworks_mcp.automation.shape_threads import thread_edges

        def edge(center, normal, radius):
            curve = SimpleNamespace(IsCircle=True, CircleParams=[*(v / 1000. for v in center), *normal, radius / 1000.])
            return SimpleNamespace(GetCurve=curve)
        top, bottom = edge((0, 20, 0), (0, 1, 0), 4), edge((0, 0, 0), (0, -1, 0), 4)
        wrong = [edge((0, 20, 0), (0, 1, 0), 3), edge((1, 20, 0), (0, 1, 0), 4), edge((0, 20, 0), (1, 0, 0), 4)]
        body = SimpleNamespace(GetEdges=[bottom, *wrong, top])
        found = thread_edges(body, {'axis': 'Y', 'center': [0., 20., 0.], 'radius': 4.})
        self.assertEqual([along for along, _ in found], [0., -20.])
        self.assertIs(found[0][1], top)


class NodeCacheTests(unittest.TestCase):
    """R-04: an edit drafts again only the component it changed and what follows."""

    CODE = ("plate = model.rounded_prism('Plate', 80, 40, 10, 0, center=(0, 5, 0), axis='Y')\n"
            "hole = model.rounded_prism('Hole', 10, 10, 20, 5, center=(-20, 5, 0), axis='Y')\n"
            "body = model.combine('Body', [plate, hole], operation='difference')\n"
            "model.rounded_prism('Knob', {size}, {size}, 4, 0, center=(30, 14, 0), axis='Y')\n")

    def test_an_edit_of_the_last_component_reuses_the_others_and_drafts_the_same(self):
        from solidworks_mcp import shape_draft
        from solidworks_mcp.shape_program import run_program
        shape_draft._node_cache.clear()
        shape_draft._draft_cache.clear()
        shape_draft.draft_components(run_program(self.CODE.format(size=6), None))
        edited = run_program(self.CODE.format(size=8), None)
        reused = shape_draft.draft_components(edited)
        self.assertEqual(reused.meta['reused_components'], 3)
        self.assertEqual(shape_draft.draft_extents(edited, reused)['reused_components'], 3)
        shape_draft._node_cache.clear()
        shape_draft._draft_cache.clear()
        fresh = shape_draft.draft_components(edited)
        self.assertEqual(fresh.meta['reused_components'], 0)
        self.assertNotIn('reused_components', shape_draft.draft_extents(edited, fresh))
        for name in ('Body', 'Knob'):
            self.assertAlmostEqual(reused[name]['solid'].volume(), fresh[name]['solid'].volume(), places=6)
            self.assertEqual(reused[name]['solid'].bounding_box(), fresh[name]['solid'].bounding_box())
        self.assertAlmostEqual(reused['Knob']['solid'].volume(), 256., places=6)


if __name__ == '__main__':
    unittest.main()
