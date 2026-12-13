"""A voluntary lease of the SolidWorks session."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.automation import session_owner as owner


class LeaseCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'session-owner.json'
        # Never the real file beside the server journal.
        patcher = patch.dict(os.environ, {'SOLIDWORKS_MCP_OWNER_FILE': str(self.path)})
        patcher.start()
        self.addCleanup(patcher.stop)


class LeaseTests(LeaseCase):
    def test_acquire_gives_a_token_and_blocks_another_session(self):
        first = owner.session_lease('acquire', 'car-print', 600)
        self.assertTrue(first['ok'])
        second = owner.session_lease('acquire', 'interactive')
        self.assertEqual((second['ok'], second['reason']), (False, 'SESSION_LEASED'))
        self.assertEqual(second['owner']['label'], 'car-print')
        self.assertNotIn('token', json.dumps(second))
        self.assertIsNone(owner.holds(first['token']))
        self.assertEqual(owner.holds(None)['label'], 'car-print')

    def test_renew_and_release_need_the_token(self):
        token = owner.session_lease('acquire', 'a')['token']
        self.assertEqual(owner.session_lease('renew', token='other')['reason'], 'LEASE_NOT_HELD')
        self.assertTrue(owner.session_lease('renew', token=token)['ok'])
        self.assertEqual(owner.session_lease('release', token='other')['reason'], 'LEASE_NOT_HELD')
        self.assertTrue(owner.session_lease('release', token=token)['ok'])
        self.assertIsNone(owner.live_owner())

    def test_an_expired_lease_or_a_gone_server_frees_the_session(self):
        token = owner.session_lease('acquire', 'a', 60)['token']
        record = json.loads(self.path.read_text())
        record['renewed_at'] -= 61
        self.path.write_text(json.dumps(record))
        self.assertIsNone(owner.live_owner())
        owner.session_lease('acquire', 'b')
        record = json.loads(self.path.read_text())
        record['server'] = {'pid': 999999, 'created_at': 1.0}
        self.path.write_text(json.dumps(record))
        self.assertIsNone(owner.live_owner())
        self.assertNotEqual(token, None)

    def test_wrong_arguments_are_refused(self):
        self.assertEqual(owner.session_lease('acquire', '')['reason'], 'INVALID_ARGUMENT')
        self.assertEqual(owner.session_lease('acquire', 'a', 10)['reason'], 'INVALID_ARGUMENT')
        self.assertEqual(owner.session_lease('borrow')['reason'], 'INVALID_ARGUMENT')


class RestartTests(LeaseCase):
    def test_restart_under_another_lease_is_refused(self):
        token = owner.session_lease('acquire', 'car-print')['token']
        refused = server._leased_failure(None)
        self.assertEqual(refused['error_name'], 'SESSION_LEASED')
        self.assertIsNone(server._leased_by_other(token))

    def test_the_automatic_restart_waits_for_the_lease(self):
        from types import SimpleNamespace
        from tests.test_memory_documents import Memory, app
        from solidworks_mcp.automation import shape_service
        owner.session_lease('acquire', 'car-print')
        restarted = []
        automation = SimpleNamespace(_sw_app=app(1), restart_solidworks=lambda **kw: restarted.append(kw))
        with Memory(11.), patch.dict(os.environ, {'SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB': '10'}):
            note = shape_service.prepare_build_memory(automation)
        self.assertEqual(restarted, [])
        self.assertEqual((note['code'], note['session_owner']['label']), ('SOLIDWORKS_AUTO_RESTART_SKIPPED',
                                                                         'car-print'))


if __name__ == '__main__':
    unittest.main()
