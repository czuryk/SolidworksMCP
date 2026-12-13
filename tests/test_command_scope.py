"""Command batching must never leave application state changed after a read.

SolidWorks counts ISldWorks.CommandInProgress (measured on SW2026 SP2.1, 29.11.2026): every True
write adds one, every False write removes one, and the property reads True while the count is
above zero. The fake below behaves that way.
"""
import unittest
from unittest.mock import patch

from solidworks_mcp.automation.com_utils import command_scope, release_command_in_progress


class CountingApp:
    """CommandInProgress as SolidWorks keeps it: a count, read as count > 0."""

    def __init__(self, count=0):
        self.count = count
        self.writes = []

    @property
    def CommandInProgress(self):
        return self.count > 0

    @CommandInProgress.setter
    def CommandInProgress(self, value):
        self.writes.append(bool(value))
        self.count = self.count + 1 if value else max(0, self.count - 1)


class CommandScopeTests(unittest.TestCase):
    def scope(self, app):
        return patch('solidworks_mcp.automation.com_utils.typed', return_value=app)

    def test_restore_after_success_and_exception(self):
        app = CountingApp()
        with self.scope(app):
            with command_scope(app):
                self.assertTrue(app.CommandInProgress)
            self.assertFalse(app.CommandInProgress)
            with self.assertRaisesRegex(ValueError, 'read failed'):
                with command_scope(app):
                    raise ValueError('read failed')
        self.assertEqual(app.count, 0)
        self.assertEqual(app.writes, [True, False, True, False])

    def test_nested_scopes_write_once(self):
        # Restoring the value read on entry left +2 per nested scope (37 after two live exports).
        app = CountingApp()
        with self.scope(app):
            with command_scope(app):
                with command_scope(app):
                    with command_scope(app):
                        self.assertTrue(app.CommandInProgress)
                    self.assertTrue(app.CommandInProgress)
                self.assertTrue(app.CommandInProgress)
        self.assertEqual(app.count, 0)
        self.assertEqual(app.writes, [True, False])

    def test_a_count_of_another_client_is_left_as_it_was(self):
        app = CountingApp(count=2)
        with self.scope(app):
            with command_scope(app):
                with command_scope(app):
                    pass
        self.assertEqual(app.count, 2)

    def test_failed_restore_is_reported(self):
        class App:
            value = False

            @property
            def CommandInProgress(self):
                return self.value

            @CommandInProgress.setter
            def CommandInProgress(self, value):
                if not value:
                    raise RuntimeError('Restore unavailable')
                self.value = value
        app = App()
        with self.scope(app):
            with self.assertRaisesRegex(RuntimeError, 'Restore unavailable'):
                with command_scope(app):
                    pass

    def test_unavailable_interface_fails_before_body(self):
        with patch('solidworks_mcp.automation.com_utils.typed', return_value=None):
            with self.assertRaisesRegex(RuntimeError, 'Typed ISldWorks'):
                with command_scope(object()):
                    self.fail('Scope body must not execute')

    def test_a_leaked_count_is_released_outside_a_scope_only(self):
        app = CountingApp(count=5)
        with self.scope(app):
            with command_scope(app):
                self.assertEqual(release_command_in_progress(app), 0)
            self.assertEqual(app.count, 5)
            self.assertEqual(release_command_in_progress(app), 5)
        self.assertEqual(app.count, 0)
        stuck = CountingApp(count=10 ** 6)
        with self.scope(stuck):
            self.assertEqual(release_command_in_progress(stuck, limit=8), 8)


if __name__ == '__main__':
    unittest.main()
