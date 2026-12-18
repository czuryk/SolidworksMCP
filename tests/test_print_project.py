"""Print files of a delivery (print orientation, plates, the Bambu Studio
project and its read check) and external processes in a Job Object."""

import json
import math
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np

from solidworks_mcp.mesh_cleanup import write_binary_stl
from solidworks_mcp.print_project import PrintError, build_print, plan_objects, print_options
from solidworks_mcp.print_project import bambu
from solidworks_mcp.print_project.check import check_project
from solidworks_mcp.print_project.geometry import Bed, hull2d, orientation, pack, plate_origin

H2D = 'Bambu Lab H2D 0.4 nozzle'


def box(low, high):
    """(12, 3, 3) triangles of an axis-aligned box, wound outwards."""
    (x0, y0, z0), (x1, y1, z1) = low, high
    v = np.array([(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
                  (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)], float)
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (3, 7, 6), (3, 6, 2), (0, 4, 7),
             (0, 7, 3), (1, 2, 6), (1, 6, 5)]
    return v[np.array(faces)]


def installed(system='C:/no-such-bambu'):
    return {'version': '02.09.02.65', 'machine': H2D, 'process': None, 'system': system}


class ProjectSettingsTests(unittest.TestCase):
    def setUp(self):
        self.template = bambu.templates()[H2D]

    def test_the_arrays_follow_the_number_of_filaments_and_plates(self):
        for n in (2, 3, 10):
            colours = ['#%02X%02X%02X' % (20 * i, 100, 200 - 10 * i) for i in range(n)]
            config, _ = bambu.project_config(self.template, colours, 4, {1: (255., 225.)})
            self.assertEqual(len(config['different_settings_to_system']), n + 2)
            self.assertEqual(len(config['flush_volumes_matrix']), 2 * n * n)
            self.assertEqual(len(config['flush_volumes_vector']), 2 * n)
            self.assertEqual(len(config['filament_colour']), n)
            for key, stride in self.template['per_filament_stride'].items():
                self.assertEqual(len(config[key]), stride * n, key)
            self.assertEqual(config['wipe_tower_x'][1], '255')
            self.assertEqual(len(config['wipe_tower_y']), 4)

    def test_flushing_follows_the_colours(self):
        self.assertEqual(bambu.flush_volume('#FFFFFF', '#FFFFFF', 130.), 190)
        dark_to_light = bambu.flush_volume('#1E1E20', '#F0BC12', 130.)
        light_to_dark = bambu.flush_volume('#F0BC12', '#1E1E20', 130.)
        self.assertGreater(dark_to_light, light_to_dark)
        self.assertLessEqual(dark_to_light, 800)


class GeometryTests(unittest.TestCase):
    def test_plate_origins(self):
        expected = {3: (2, [(0, 0), (420, 0), (0, -384)]), 9: (3, None), 10: (4, None), 12: (4, None)}
        for count, (columns, first) in expected.items():
            origins = [plate_origin(i, count, 350., 320.) for i in range(count)]
            self.assertEqual(sum(1 for x, y in origins if y == 0), columns, count)
            if first:
                self.assertEqual([(round(x), round(y)) for x, y in origins], first)

    def test_a_tall_part_lies_down_and_a_program_direction_wins(self):
        rotation, report = orientation(box((0, 0, 0), (10, 80, 10)))
        self.assertAlmostEqual(report['height_mm'], 10., places=4)
        self.assertEqual(report['chosen'][:4], 'auto')
        turned = (box((0, 0, 0), (10, 80, 10)) @ rotation.T).reshape(-1, 3)
        size = turned.max(axis=0) - turned.min(axis=0)
        self.assertGreater(size[0], size[1])                     # the long side along X
        _, report = orientation(box((0, 0, 0), (10, 80, 10)), down=(0, -1, 0))
        self.assertAlmostEqual(report['height_mm'], 80., places=4)
        self.assertEqual(report['chosen'], 'program')

    def test_packing_stays_where_both_nozzles_reach_and_keeps_the_tower_corner(self):
        bed = Bed(350, 320, [25, 0, 325, 320], [[141, 306, 260, 330]])
        items = [{'name': f'p{i}', 'hull': hull2d(box((0, 0, 0), (60, 40, 5))[:, :, :2].reshape(-1, 2) - [30, 20])}
                 for i in range(12)]
        left = pack(items, bed, multi=True, gap=15.)
        placed = [item for item in items if 'xy' in item]
        self.assertTrue(placed)
        self.assertEqual(len(placed) + len(left), 12)
        tower = bed.reserve
        for item in placed:
            angle = math.radians(item['rot'])
            hull = item['hull'] @ np.array([[math.cos(angle), math.sin(angle)], [-math.sin(angle), math.cos(angle)]])
            hull = hull - (hull.min(axis=0) + hull.max(axis=0)) / 2. + item['xy']
            self.assertGreaterEqual(hull[:, 0].min(), 25. - .01)
            self.assertLessEqual(hull[:, 0].max(), 325. + .01)
            inside = (hull[:, 0] > tower[0]) & (hull[:, 0] < tower[2]) & (hull[:, 1] > tower[1]) & (hull[:, 1] < tower[3])
            self.assertFalse(inside.any(), item['name'])


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'stl').mkdir()
        shapes = {'Plate': (box((-60, 0, -40), (60, 4, 40)), '#969692'),
                  'Tower': (box((0, 0, 0), (10, 80, 10)), '#C81616'),
                  'StripeY': (box((0, 0, 0), (30, 2, 8)), '#F0BC12'),
                  'StripeB': (box((0, 2, 0), (30, 4, 8)), '#1E1E20'),
                  'DoorAlt': (box((0, 0, 0), (20, 30, 3)), '#1E1E20')}
        self.bodies = []
        for name, (triangles, colour) in shapes.items():
            write_binary_stl(self.root / 'stl' / f'{name}.stl', triangles)
            self.bodies.append({'name': name, 'stl': f'stl/{name}.stl', 'colour': colour})
        self.rules = {'settings': {'Tower': {'supports': 'tree', 'brim_mm': 4}},
                      'groups': [{'name': 'Hazard', 'components': ['StripeY', 'StripeB']}],
                      'options': [{'name': 'Door_AMS', 'components': ['DoorAlt'], 'replaces': ['Tower']}]}

    def build(self, options=None, found=None):
        files = []
        with patch.object(bambu, 'installation', return_value=found or installed()):
            section = build_print(self.root, self.bodies, options or {}, self.rules, None, 'probe',
                                  lambda relative, kind, body: files.append((relative, kind)))
        return section, files

    def test_plates_by_colour_ams_and_options_read_back(self):
        section, files = self.build()
        project = section['project']
        self.assertEqual([plate['name'].split(' - ')[0] for plate in project['plates']],
                         ['#969692', '#C81616', 'AMS', 'OPTION Door_AMS (instead of Tower)'])
        self.assertTrue(project['check']['passed'])
        self.assertTrue(project['check']['ids_unique'])
        tower = next(item for item in project['objects'] if item['name'] == 'Tower')
        self.assertEqual(tower['settings']['support_type'], 'tree(auto)')
        kinds = [kind for _, kind in files]
        self.assertEqual(kinds.count('print_stl'), 5)
        self.assertIn('print_3mf', kinds)
        with zipfile.ZipFile(self.root / project['path']) as archive:
            names = archive.namelist()
            self.assertIn('Metadata/project_settings.config', names)
            config = json.loads(archive.read('Metadata/project_settings.config'))
        self.assertEqual(len(config['filament_colour']), 4)
        self.assertEqual(len(config['wipe_tower_x']), 4)
        for row in section['stl']:
            triangles = np.fromfile(self.root / row['path'], dtype=np.uint8)
            self.assertGreater(len(triangles), 84)

    def test_another_nozzle_of_a_bundled_printer_gets_a_derived_template(self):
        # MCP check of 6.46.0rc58: Bambu Studio set to the H2D 0.6 nozzle, only the 0.4 template bundled.
        six = 'Bambu Lab H2D 0.6 nozzle'
        process = '0.30mm Standard @BBL H2D 0.6 nozzle'
        with tempfile.TemporaryDirectory() as folder:
            system = Path(folder)
            for kind, data in (('machine', {'name': H2D, 'printer_model': 'Bambu Lab H2D',
                                            'nozzle_diameter': ['0.4', '0.4']}),
                               ('machine', {'name': six, 'inherits': H2D, 'nozzle_diameter': ['0.6', '0.6'],
                                            'default_print_profile': process}),
                               ('process', {'name': process, 'layer_height': '0.3', 'compatible_printers': [six]})):
                (system / kind).mkdir(exist_ok=True)
                (system / kind / (data['name'] + '.json')).write_text(json.dumps(data), encoding='utf-8')
            # The process Bambu Studio chose belongs to its own printer (0.4): the derived 0.6 gets its default.
            found = {'version': '02.09.02.65', 'machine': H2D, 'process': '0.20mm Standard @BBL H2D',
                     'system': str(system)}
            section, _ = self.build({'printer': six}, found=found)
        project = section['project']
        self.assertEqual((project['printer'], project['template_derived_for']), (six, six))
        self.assertEqual(project['process'], process)
        self.assertTrue(project['check']['passed'])
        with zipfile.ZipFile(self.root / project['path']) as archive:
            config = json.loads(archive.read('Metadata/project_settings.config'))
        self.assertEqual(config['nozzle_diameter'], ['0.6', '0.6'])
        self.assertEqual(config['layer_height'], '0.3')
        self.assertEqual(config['print_compatible_printers'], [six])
        self.assertIsNone(bambu.derived_template('Bambu Lab X1 Carbon 0.4 nozzle', bambu.templates(), None))

    def test_the_check_finds_ids_used_twice(self):
        section, _ = self.build()
        path = self.root / section['project']['path']
        broken = self.root / 'broken.3mf'
        with zipfile.ZipFile(path) as source, zipfile.ZipFile(broken, 'w') as target:
            for name in source.namelist():
                data = source.read(name)
                if name.startswith('3D/Objects/object_2'):
                    data = data.replace(b'<object id="3"', b'<object id="1"')
                target.writestr(name, data)
        bed = Bed(350, 320, [25, 0, 325, 320])
        found = check_project(broken, bed)
        self.assertFalse(found['passed'])
        self.assertFalse(found['ids_unique'])

    def test_without_bambu_studio_only_the_print_stl(self):
        section, files = self.build(found={'missing': 'Bambu Studio not found'})
        self.assertIn('skipped', section['project'])
        self.assertEqual([kind for _, kind in files].count('print_stl'), 5)
        section, files = self.build({'project': False})
        self.assertEqual(section['project'], {'skipped': 'print project=false'})

    def test_options_and_objects(self):
        self.assertIsNone(print_options(False))
        self.assertEqual(print_options(True), {})
        with self.assertRaises(PrintError):
            print_options({'plates': 3})
        objects = plan_objects(self.bodies, self.rules)
        self.assertEqual([item['name'] for item in objects], ['OPTION Door_AMS', 'Hazard', 'Plate', 'Tower'])


class ProgramPrintRulesTests(unittest.TestCase):
    def test_rules_change_no_hash(self):
        from solidworks_mcp.shape_program import ProgramError, run_program
        base = "a = model.prism('A', [(0, 0), (10, 0), (10, 10), (0, 10)], 5, axis='Z')\n"
        program = run_program(base + "model.print_settings(a, down=(0, 0, -1), supports='tree', brim_mm=3)\n"
                              "model.print_group('G', [a])\n", None)
        self.assertEqual(program['print']['settings']['A']['supports'], 'tree')
        self.assertEqual(program['program_hash'], run_program(base, None)['program_hash'])
        with self.assertRaises(ProgramError):
            run_program(base + "model.print_settings('Nope', supports='tree')\n", None)
        with self.assertRaises(ProgramError):
            run_program(base + "model.print_settings(a, supports='many')\n", None)


@unittest.skipUnless(sys.platform == 'win32', 'Job Objects are Windows')
class LimitedProcessTests(unittest.TestCase):
    def test_memory_and_time_limits(self):
        from solidworks_mcp.limited_process import run_limited
        done = run_limited([sys.executable, '-c', 'print(42)'], memory_mb=512, seconds=30)
        self.assertEqual((done['returncode'], done['killed'], done['stdout'].strip()), (0, None, '42'))
        hungry = run_limited([sys.executable, '-c', 'x = [bytearray(2**20) for _ in range(900)]'],
                             memory_mb=256, seconds=30)
        self.assertEqual(hungry['killed'], 'memory')
        self.assertNotEqual(hungry['returncode'], 0)
        slow = run_limited([sys.executable, '-c', 'import time; time.sleep(30)'], memory_mb=256, seconds=1)
        self.assertEqual(slow['killed'], 'time')
        self.assertLess(slow['elapsed_ms'], 10000)


if __name__ == '__main__':
    unittest.main()
