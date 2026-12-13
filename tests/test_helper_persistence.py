"""The helper list outlives a server restart; helpers of one call."""
import json
import os
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from solidworks_mcp.automation import SolidWorksAutomation, python_scripts
from tests.test_python_scripts import ScriptCase


class PersistenceCase(ScriptCase):
    def setUp(self):
        super().setUp()
        self.store = self.root / 'python-helpers.json'
        environment = patch.dict(os.environ, {'SOLIDWORKS_MCP_HELPERS_FILE': str(self.store)})
        environment.start()
        self.addCleanup(environment.stop)
        self.addCleanup(python_scripts._store.update, enabled=False, restored=False, info=None)

    def new_process(self):
        """What a restarted server sees: an empty list, persistence on, nothing restored yet."""
        python_scripts._helpers[:] = []
        python_scripts._store.update(enabled=True, restored=False, info=None)


class PersistenceTests(PersistenceCase):
    def test_the_list_comes_back_after_a_restart(self):
        python_scripts.enable_persistence()
        path = self.file('swlib.py', 'def twice(x):\n    return 2 * x\n')
        answer = SolidWorksAutomation().register_helpers([path])
        self.assertEqual(answer['data']['kept_in'], str(self.store))
        self.assertEqual(json.loads(self.store.read_text(encoding='utf-8'))['paths'], [str(Path(path).resolve())])
        self.new_process()
        result = self.run_python(code='print(twice(21))')
        self.assertEqual(result['data']['stdout'].strip(), '42')
        self.assertEqual(result['data']['script']['helpers_restored']['restored'], ['swlib'])

    def test_a_list_older_than_a_day_is_not_restored(self):
        path = self.file('swlib.py', 'X = 1\n')
        self.store.write_text(json.dumps({'paths': [path], 'saved_at': time.time() - 2 * 86400}), encoding='utf-8')
        self.new_process()
        self.assertEqual(python_scripts.helpers(), [])

    def test_a_file_that_is_gone_is_left_out_and_named(self):
        kept = self.file('kept.py', 'K = 1\n')
        gone = str(self.root / 'gone.py')
        self.store.write_text(json.dumps({'paths': [kept, gone], 'saved_at': time.time()}), encoding='utf-8')
        self.new_process()
        self.assertEqual([item['names'] for item in python_scripts.helpers()], [['K']])
        self.assertEqual(python_scripts.restored_info()['skipped'][0]['path'], gone)

    def test_tests_and_scripts_never_write_the_file(self):
        path = self.file('swlib.py', 'X = 1\n')
        SolidWorksAutomation().register_helpers([path])
        self.assertFalse(self.store.exists())


class CallHelperTests(PersistenceCase):
    def test_helpers_of_one_call_run_only_in_that_call(self):
        path = self.file('once.py', 'def thrice(x):\n    return 3 * x\n')
        answer = self.run_python(code='print(thrice(5))', helpers=[path])
        self.assertEqual(answer['data']['stdout'].strip(), '15')
        self.assertEqual(answer['data']['script']['call_helpers'], ['once'])
        failed = self.run_python(code='print(thrice(5))')
        error = self.error(failed)
        self.assertIn('register_helpers(paths=[...])', error['details']['call_hint'])

    def test_a_name_error_names_the_registered_helpers(self):
        path = self.file('swlib.py', 'def twice(x):\n    return 2 * x\n')
        SolidWorksAutomation().register_helpers([path])
        error = self.error(self.run_python(code='print(thrice(5))'))
        self.assertIn('twice', error['details']['call_hint'])

    def test_bad_call_helpers_are_refused_before_the_script(self):
        error = self.error(self.run_python(code='print(1)', helpers='C:/x.py'))
        self.assertEqual(error['code'], 'INVALID_ARGUMENT')


if __name__ == '__main__':
    unittest.main()
