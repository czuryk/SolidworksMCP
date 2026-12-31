"""Memory of the server (27.12.2026),
without SolidWorks: caches limited by bytes, the holder of the memory named, drafts of parts kept on disk."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from solidworks_mcp import cache_budget
from solidworks_mcp.automation import assembly_program as programs, memory_blame, part_drafts, session_identity
from solidworks_mcp.cache_budget import WeighedCache

ROOT = Path(__file__).resolve().parents[1]
MB = 2**20


class Solid:
    def __init__(self, triangles):
        self.triangles_ = triangles

    def num_tri(self):
        return self.triangles_


class WeighedCacheTests(unittest.TestCase):
    def test_the_bytes_decide_not_the_entries(self):
        cache = WeighedCache('test', 1., 4096)
        with patch.dict(os.environ, {cache_budget.LIMIT_VARIABLE: '100'}):
            for number in range(20):
                cache.put(number, {'solid': Solid(10 * MB // cache_budget.TRIANGLE_BYTES)})
        self.assertEqual(list(cache), list(range(10, 20)))
        self.assertLessEqual(cache.total, 100 * MB)

    def test_what_was_used_last_stays(self):
        cache = WeighedCache('test', 1., 3)
        for key in 'abc':
            cache.put(key, 1)
        cache.touch('a')
        cache.put('d', 1)
        self.assertEqual(list(cache), ['c', 'a', 'd'])

    def test_of_one_component_the_last_versions_stay(self):
        cache = WeighedCache('test', 1., 4096, versions=3)
        for number in range(6):
            cache.put(f'Tube{number}', np.zeros(1000), group='Tube')
            cache.put(f'Bar{number}', np.zeros(10), group=f'Bar{number}')
        self.assertEqual([key for key in cache if key.startswith('Tube')], ['Tube3', 'Tube4', 'Tube5'])
        self.assertEqual(sum(key.startswith('Bar') for key in cache), 6)
        self.assertEqual(cache.total, 3 * 8000 + 6 * 80)

    def test_one_entry_above_the_limit_stays(self):
        cache = WeighedCache('test', .001)
        cache.put('small', np.zeros(8))
        cache.put('large', np.zeros(2 * MB))
        self.assertEqual(list(cache), ['large'])

    def test_it_goes_some_time_after_its_last_use(self):
        # 31.12.2026: one draft of 3.3 GB stayed in an idle server, one of a real part takes 1.5 GB.
        with patch.object(cache_budget, 'LINGER_SEC', .3):
            cache = WeighedCache('test', .001)
            cache.put('large', np.zeros(2 * MB))
            time.sleep(.2)
            cache.touch('large')
            time.sleep(.2)
            self.assertEqual(list(cache), ['large'], 'used since: it waits on')
            until = time.monotonic() + 5
            while cache and time.monotonic() < until:
                time.sleep(.02)
            self.assertEqual((list(cache), cache.total, cache.timer), ([], 0, None))
            cache.put('next', np.zeros(2 * MB))
            self.assertIsNotNone(cache.timer, 'the next one is watched too')

    def test_what_fits_is_not_let_go(self):
        with patch.object(cache_budget, 'LINGER_SEC', .05):
            cache = WeighedCache('test', .001)
            cache.put('large', np.zeros(2 * MB))
            cache.put('small', np.zeros(8))
            time.sleep(.3)
            self.assertEqual((list(cache), cache.timer), (['small'], None))

    def test_a_value_shared_inside_an_entry_weighs_once(self):
        solid, sheet = Solid(1000), np.zeros((10, 3))
        value = {'solid': solid, 'primitives': {'A': solid}, 'sheet': (sheet, sheet), 'failed': None, 'n': 3}
        self.assertEqual(cache_budget.size_of(value), 1000 * cache_budget.TRIANGLE_BYTES + 240)

    def test_clearing_and_replacing_keep_the_sum_right(self):
        cache = WeighedCache('test')
        cache['a'] = np.zeros(10)
        cache['a'] = np.zeros(20)
        self.assertEqual(cache.total, 160)
        del cache['a']
        self.assertEqual((cache.total, len(cache)), (0, 0))
        cache.put('b', np.zeros(5), group='g')
        cache.clear()
        self.assertEqual((cache.total, len(cache), cache.members), (0, 0, {}))

    def test_the_draft_caches_share_one_limit(self):
        from solidworks_mcp import shape_draft  # noqa: F401
        from solidworks_mcp.automation import mesh_pairs  # noqa: F401
        shares = {name: cache.share for name, cache in cache_budget.draft_caches().items() if name != 'test'}
        self.assertEqual(set(shares), {'complete drafts', 'draft bodies', 'part drafts of assemblies',
                                       'mesh drafts of assemblies', 'meshes of parts'})
        self.assertLessEqual(sum(shares.values()), 1. + 1e-9)

    def test_a_second_draft_of_a_changed_program_takes_its_bodies_from_the_cache(self):
        from solidworks_mcp.shape_draft import draft_components
        from solidworks_mcp.shape_program import run_program
        code = "a = model.prism('A', [(-5, -5), (5, -5), (5, 5), (-5, 5)], 10)\n" \
               "model.prism('B', [(-5, -5), (5, -5), (5, 5), (-5, 5)], {0}, center=(0, 30, 0))\n"
        cache_budget.clear_drafts()
        draft_components(run_program(code.format(10)))
        again = draft_components(run_program(code.format(11)))
        self.assertEqual(again.meta['reused_components'], 1)


class ServerMemoryTests(unittest.TestCase):
    def test_every_cache_is_listed_and_emptied_on_request(self):
        import jsonschema
        from solidworks_mcp import server, shape_draft
        from solidworks_mcp.automation import SolidWorksAutomation
        shape_draft._node_cache.put('test-entry', np.zeros(MB // 8))
        answer = SolidWorksAutomation().server_memory(object_types=False)
        row = next(item for item in answer['data']['caches'] if item['cache'] == 'draft bodies')
        self.assertGreaterEqual(row['mb'], 1.)
        self.assertEqual(answer['data']['draft_cache_limit_mb'], 512)
        cleared = SolidWorksAutomation().server_memory(object_types=False, clear_caches=True)
        self.assertGreaterEqual(cleared['data']['freed_mb'], 1.)
        self.assertEqual(len(shape_draft._node_cache), 0)
        jsonschema.validate({'clear_caches': True}, server._full_tool('server_memory').inputSchema)

    def test_a_large_server_is_told_to_restart(self):
        from solidworks_mcp.automation import SolidWorksAutomation
        with patch('solidworks_mcp.automation.session_identity.process_private_bytes', lambda pid: 3 * 2**30):
            answer = SolidWorksAutomation().server_memory(object_types=False)
        self.assertIn('restart of the server', answer['data']['advice'])

    def test_a_fresh_server_reserves_little(self):
        # 1.56 GB for every server process, idle ones too, on 24 threads.
        text = (ROOT / 'solidworks_mcp_server.py').read_text(encoding='utf-8')
        self.assertLess(text.index('setdefault("OPENBLAS_NUM_THREADS", "4")'), text.index('from solidworks_mcp.server'))
        code = ("import os, runpy, sys\nsys.argv = ['solidworks_mcp_server.py']\n"
                f"runpy.run_path({str(ROOT / 'solidworks_mcp_server.py')!r}, run_name='probe')\nimport numpy, scipy.optimize\n"
                "from solidworks_mcp.automation.session_identity import process_private_bytes\n"
                "print(os.environ['OPENBLAS_NUM_THREADS'], process_private_bytes(os.getpid()) / 2**20)\n")
        for given, wanted, most in ((None, '4', 420.), ('2', '2', 420.)):
            env = {key: value for key, value in os.environ.items() if key != 'OPENBLAS_NUM_THREADS'}
            if given:
                env['OPENBLAS_NUM_THREADS'] = given
            done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=env, cwd=ROOT,
                                  timeout=120)
            threads, private = done.stdout.split()[-2:]
            self.assertEqual(threads, wanted, done.stderr[-500:])
            self.assertLess(float(private), most)


class BlameTests(unittest.TestCase):
    HELD = {'server_gb': .5, 'solidworks_gb': 1.05, 'other_python_gb': .4, 'other_python_processes': 1,
            'largest_other': 'browser', 'largest_other_gb': .8}

    def state(self, held, commit=(4 * 2**30, 87 * 2**30), solidworks=2**30):
        with patch.object(session_identity, 'solidworks_processes', lambda: [{'pid': 1, 'created_at': 0}]), \
                patch.object(session_identity, 'process_private_bytes', lambda pid: solidworks), \
                patch.object(session_identity, 'commit_memory', lambda: commit), \
                patch.object(session_identity, 'physical_memory', lambda: 64 * 2**30), \
                patch.dict(session_identity._baseline, {}, clear=True), \
                patch.dict(session_identity._mark, {}, clear=True), \
                patch.dict(session_identity._documents, {'count': 1}, clear=True), \
                patch.object(memory_blame, 'holders', lambda: {**self.HELD, **held}), \
                patch.object(memory_blame, 'relieve', lambda: 700. if held.get('server_gb', 0) > 2 else 0.):
            return session_identity.solidworks_memory()

    def test_the_server_that_holds_the_memory_is_named(self):
        # 27.12: SolidWorks 1.05 GB, the server 6.2 GB, and the advice was to restart SolidWorks.
        state = self.state({'server_gb': 6.2})
        self.assertEqual((state['warning'], state['held_by']), ('SYSTEM_MEMORY_LOW', 'server'))
        self.assertIn('the MCP server itself holds 6.2 GB', state['action'])
        self.assertIn('restarting it would not help', state['action'])
        self.assertEqual(state['server_caches_freed_mb'], 700.)

    def test_idle_servers_and_other_programs(self):
        self.assertEqual(self.state({'other_python_gb': 7.8, 'other_python_processes': 5})['held_by'], 'other_servers')
        state = self.state({'largest_other': 'browser', 'largest_other_gb': 12.})
        self.assertEqual(state['held_by'], 'other')
        self.assertIn('browser holds 12 GB', state['action'])

    def test_solidworks_is_still_blamed_when_it_holds_most(self):
        state = self.state({'solidworks_gb': 9.}, solidworks=9 * 2**30)
        self.assertEqual(state['warning'], 'SOLIDWORKS_MEMORY_HIGH')
        self.assertIn('restart_solidworks', state['action'])

    def test_enough_memory_asks_nobody(self):
        state = self.state({}, commit=(40 * 2**30, 87 * 2**30))
        self.assertNotIn('warning', state)
        self.assertNotIn('holders', state)

    def test_the_advice_stands_once_in_an_answer(self):
        from solidworks_mcp.automation import shape_service
        warnings = []
        state = {'solidworks_private_gb': 1., 'warning': 'SYSTEM_MEMORY_LOW', 'reasons': ['commit_headroom'],
                 'action': 'the text'}
        with patch('solidworks_mcp.automation.session_identity.solidworks_memory', lambda app=None: dict(state)):
            memory = shape_service.memory_warning(warnings)
        self.assertEqual([item['action'] for item in warnings], ['the text'])
        self.assertNotIn('action', memory)

    def test_the_processes_of_this_machine(self):
        table = dict(memory_blame.process_table())
        self.assertIn(os.getpid(), table)
        held = memory_blame.holders()
        self.assertGreater(held['server_gb'], 0)

    def test_small_caches_are_left_alone(self):
        cache_budget.clear_drafts()
        self.assertEqual(memory_blame.relieve(), 0.)


SLOW = ("def ring(name, z):\n    return model.ellipsoid(name, (10, 6, 8), center=(0, 0, z))\n"
        "model.combine('Body', [ring('A', 0), ring('B', 9), ring('C', 18)])\n"
        "model.plane('Mount', origin=(0, 3, 0), normal=(0, 1, 0))\n"
        "model.port('pin', origin=(0, 0, 26), axis=(0, 0, 1))\n")


class PartDraftTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        environment = patch.dict(os.environ, {'LOCALAPPDATA': folder.name})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop(part_drafts.LIMIT_VARIABLE, None)

    def drafted(self):
        programs._DRAFTS.clear()
        with patch.object(part_drafts, 'WORTH_SEC', 0.):
            return programs._drafted(SLOW, {})

    def test_another_process_finds_the_draft(self):
        first = self.drafted()
        with patch('solidworks_mcp.shape_draft.draft_components', side_effect=AssertionError('drafted again')):
            again = self.drafted()
        self.assertEqual(first['box'], again['box'])
        self.assertEqual(json.dumps(sorted((*key, value) for key, value in first['entities'].items()), default=str),
                         json.dumps(sorted((*key, value) for key, value in again['entities'].items()), default=str))
        self.assertEqual((first['program_hash'], first['solids'], first['estimated']),
                         (again['program_hash'], again['solids'], again['estimated']))
        self.assertAlmostEqual(first['solid'].volume(), again['solid'].volume(), places=9)
        self.assertEqual((first['solid'] ^ again['solid']).num_tri() > 0, True)

    def test_other_parameters_another_text_or_other_code_are_other_drafts(self):
        names = {part_drafts.draft_file(SLOW, {}), part_drafts.draft_file(SLOW, {'a': 1.}),
                 part_drafts.draft_file(SLOW + '\n', {})}
        with patch.object(part_drafts, '_code_key', 'other code'):
            names.add(part_drafts.draft_file(SLOW, {}))
        self.assertEqual(len(names), 4)

    def test_every_module_a_draft_goes_through_is_part_of_its_name(self):
        import ast
        root, seen, queue = Path(part_drafts.__file__).resolve().parents[1], set(), ['shape_program', 'shape_draft']
        while queue:
            name = queue.pop()
            if name in seen or not (root / f'{name}.py').is_file():
                continue
            seen.add(name)
            for node in ast.walk(ast.parse((root / f'{name}.py').read_text(encoding='utf-8'))):
                if isinstance(node, ast.ImportFrom) and node.level == 1:
                    queue += [node.module.split('.')[0]] if node.module else [alias.name for alias in node.names]
        self.assertIn('shape_lofts', seen)
        self.assertEqual(seen - {path.stem for path in part_drafts.code_files()}, set())

    def test_code_changed_on_the_disk_keeps_and_reads_no_drafts(self):
        from solidworks_mcp import build_info
        first = self.drafted()
        self.assertTrue(part_drafts.draft_file(SLOW, {}).is_file())
        with patch.dict(build_info.BASELINE, {'shape_lofts.py': (1, 1)}):
            self.assertEqual(part_drafts.code_key(), '')
            self.assertIsNone(part_drafts.load(SLOW, {}))
            self.assertIsNone(part_drafts.keep('another text', {}, first))
        self.assertIsNotNone(part_drafts.load(SLOW, {}))
        self.assertEqual(len(list(part_drafts.folder().glob('*.npz'))), 1)

    def test_a_damaged_file_is_no_draft(self):
        first = self.drafted()
        path = part_drafts.draft_file(SLOW, {})
        self.assertTrue(path.is_file())
        path.write_bytes(path.read_bytes()[:200])
        self.assertIsNone(part_drafts.load(SLOW, {}))
        self.assertAlmostEqual(self.drafted()['solid'].volume(), first['solid'].volume(), places=9)

    def test_the_oldest_files_go_above_the_limit(self):
        for number in range(4):
            draft = {**self.drafted(), 'solids': number}
            path = part_drafts.keep(f'text {number}', {}, draft)
            os.utime(path, (1000 + number, 1000 + number))
        size = path.stat().st_size
        with patch.dict(os.environ, {part_drafts.LIMIT_VARIABLE: str(2.5 * size / MB)}):
            part_drafts.trim()
        left = {name for name in range(4) if part_drafts.draft_file(f'text {name}', {}).is_file()}
        self.assertLessEqual(len(left), 2)
        self.assertNotIn(0, left)

    def test_zero_megabytes_keep_and_read_nothing(self):
        with patch.dict(os.environ, {part_drafts.LIMIT_VARIABLE: '0'}):
            self.drafted()
            self.assertFalse(part_drafts.draft_file(SLOW, {}).is_file())

    def test_a_component_no_check_measures_is_drafted_without_its_solid(self):
        part = self.folder / 'ball.SLDPRT'
        part.write_bytes(b'')
        part.with_suffix('.shape.json').write_text(json.dumps(
            {'source': SLOW, 'program': {'parameters': {}}}), encoding='utf-8')
        unturned = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]
        program = {'components': [{'name': name, 'path': str(part), 'at': [0, 0, 0], 'rotate': [0, 0, 0],
                                   'fixed': True, 'matrix': unturned} for name in ('a', 'b', 'c')],
                   'checks': [], 'mates': []}
        self.assertEqual(programs.checked_components(program), set())
        programs._DRAFTS.clear()
        real, solids = programs.draft_facts, []

        def seen(compiled, drafted):
            facts = real(compiled, drafted)
            solids.append(facts['solid'] is not None)
            return facts
        with patch.object(programs, 'draft_facts', seen):
            answer = programs.draft(program)
            self.assertEqual(solids, [False])
            self.assertEqual(len(answer['components'][0]['box_mm']), 6)
            program['checks'] = [{'kind': 'clearance', 'a': 'a', 'b': 'b', 'min_mm': 0.}]
            self.assertEqual(programs.checked_components(program), {'a', 'b'})
            programs.draft(program)
        self.assertEqual(solids, [False, True])

    def test_a_build_keeps_the_draft_it_made(self):
        from solidworks_mcp.shape_draft import draft_components
        from solidworks_mcp.shape_program import run_program
        program = run_program(SLOW)
        drafted = draft_components(program)
        self.assertIsNone(part_drafts.keep_built(SLOW, program, drafted) if
                          programs.draft_facts(program, drafted)['solid'].num_tri() < 20_000 else None)
        with patch.object(part_drafts, 'keep', lambda source, values, facts: (source, values, facts['solids'])), \
                patch.object(programs, '_union', lambda solids: Solid(30_000)):
            self.assertEqual(part_drafts.keep_built(SLOW, program, drafted), (SLOW, {}, 1))


if __name__ == '__main__':
    unittest.main()
