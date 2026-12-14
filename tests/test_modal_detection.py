"""Modal detection must separate real dialogs from tooltips."""
import sys
import types
import unittest
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.automation import com_utils
from solidworks_mcp.automation.com_utils import detect_modal_dialog, window_blocks_ui

MAIN, PID = 1000, 77


class FakeWindows:
    """Just enough of win32gui/win32process for a deterministic window list."""

    def __init__(self, windows, main_enabled=True, children=None):
        # hwnd -> (class, title, owner, children[, rectangle]); children: child hwnd -> (class, text)
        self.windows = {MAIN: ('AfxFrame', 'SOLIDWORKS Premium 2026 - [Part1]', 0, [])}
        self.windows.update(windows)
        self.main_enabled = main_enabled
        self.children = children or {}
        self.rects = {hwnd: item[4] for hwnd, item in self.windows.items() if len(item) > 4}

    def gui(self):
        module = types.SimpleNamespace()
        module.EnumWindows = lambda callback, extra: [callback(h, extra) for h in self.windows]
        module.IsWindowVisible = lambda hwnd: True
        module.IsWindow = lambda hwnd: hwnd in self.windows
        module.GetClassName = lambda hwnd: self.windows.get(hwnd, self.children.get(hwnd, ('Button',)))[0]
        module.GetWindowText = lambda hwnd: (self.windows[hwnd][1] if hwnd in self.windows else
                                             self.children.get(hwnd, ('Button', 'OK'))[1])
        module.IsWindowEnabled = lambda hwnd: self.main_enabled if hwnd == MAIN else True
        module.GetWindowRect = lambda hwnd: self.rects.get(hwnd, (0, 0, 79, 20)) if hwnd != MAIN else (0, 0, 1920, 1080)
        module.GetWindowLong = lambda hwnd, index: 0x80000000
        module.GetWindow = lambda hwnd, relation: self.windows.get(hwnd, ('', '', 0))[2]
        module.GetParent = lambda hwnd: 0
        module.GetDlgCtrlID = lambda hwnd: 1
        module.EnumChildWindows = lambda hwnd, callback, extra: [
            callback(child, extra) for child in self.windows[hwnd][3]]
        return module

    def process(self):
        return types.SimpleNamespace(GetWindowThreadProcessId=lambda hwnd: (1, PID))


def scan(windows, main_enabled=True, fast=False, children=None):
    fake = FakeWindows(windows, main_enabled, children)
    with patch.dict(sys.modules, {'win32gui': fake.gui(), 'win32process': fake.process()}), \
         patch.object(com_utils, '_exe_name_for_pid', return_value='sldworks.exe'), \
         patch.object(com_utils, '_window_owner_chain',
                      side_effect=lambda hwnd, gui: [fake.windows[hwnd][2]] if fake.windows[hwnd][2] else []), \
         patch.object(com_utils, 'virtual_screen', return_value=SCREEN), \
         patch.dict(com_utils._SW_MAIN_WINDOW_CACHE, {'hwnd': MAIN if fast else 0, 'pid': PID if fast else 0}):
        return detect_modal_dialog(include_controls=not fast)


SCREEN = (0, 0, 1920, 1080)
TOOLTIP = {2000: ('tooltips_class32', '', MAIN, [])}
SAVE_AS = {3000: ('#32770', 'Save As', MAIN, [3001, 3002])}
# Measured on SW2026 SP2.1: an untitled notification template parked outside every monitor for a few seconds.
NOTICE = {4000: ('#32770', '', MAIN, [4001, 4002], (-19615, -20343, -19314, -20250))}
# Measured on SW2026 SP2.1 (14.12.2026): the save reminder on screen, bottom right, its statics the template.
REMINDER = {5000: ('#32770', '', MAIN, [5001, 5002, 5003, 5004, 5005], (1726, 998, 2027, 1091))}
REMINDER_TEXTS = {5001: ('Static', ''), 5002: ('Static', 'Title'), 5003: ('Static', 'Description'),
                  5004: ('Static', 'Button1'), 5005: ('Static', 'Hyperlink Text 1')}


class ModalDetectionTests(unittest.TestCase):
    def test_rule(self):
        self.assertFalse(window_blocks_ui(True, 'tooltips_class32', '', []))
        self.assertFalse(window_blocks_ui(True, 'SysShadow', '', []))
        self.assertFalse(window_blocks_ui(True, 'Afx:Popup', '', []))
        self.assertFalse(window_blocks_ui(True, 'Afx:Popup', 'Hint', []))
        self.assertTrue(window_blocks_ui(True, 'Afx:Popup', 'Rebuild errors', [{'class': 'Button'}]))
        self.assertTrue(window_blocks_ui(True, '#32770', '', []))
        self.assertTrue(window_blocks_ui(False, 'tooltips_class32', '', []))
        parked = [-19615, -20343, -19314, -20250]
        self.assertFalse(window_blocks_ui(True, '#32770', '', [], parked, SCREEN))
        self.assertTrue(window_blocks_ui(False, '#32770', '', [], parked, SCREEN), 'a disabled main frame still counts')
        self.assertTrue(window_blocks_ui(True, '#32770', '', [], [-100, 10, 10, 50], SCREEN), 'partly visible')
        self.assertFalse(com_utils.offscreen([10, 10, 50, 50], SCREEN))
        self.assertTrue(com_utils.offscreen([1920, 0, 2200, 90], SCREEN))
        self.assertFalse(com_utils.offscreen(None, SCREEN))

    def test_a_window_parked_outside_every_monitor_is_not_modal(self):
        info = scan({**TOOLTIP, **NOTICE})
        self.assertFalse(info['modal'], info)
        notice = [item for item in info['window_details'] if item['hwnd'] == 4000][0]
        self.assertEqual((notice['blocking'], notice['offscreen']), (False, True))
        self.assertFalse(scan(NOTICE, fast=True)['modal'])
        self.assertTrue(scan({**NOTICE, **SAVE_AS})['modal'])
        self.assertTrue(scan(NOTICE, main_enabled=False)['modal'])

    def test_the_notification_popup_blocks_nothing(self):
        info = scan(REMINDER, children=REMINDER_TEXTS)
        self.assertFalse(info['modal'], info)
        self.assertEqual(info['state'], 'UI_READY')
        detail = info['window_details'][0]
        self.assertEqual((detail['blocking'], detail['classification']), (False, 'notification'))
        self.assertTrue(scan(REMINDER, main_enabled=False, children=REMINDER_TEXTS)['modal'])
        self.assertTrue(scan({**REMINDER, **SAVE_AS}, children=REMINDER_TEXTS)['modal'])
        # The fast scan reads no texts; the watchdogs that use it confirm with the full scan before acting.
        self.assertTrue(scan(REMINDER, fast=True, children=REMINDER_TEXTS)['modal'])
        template = [{'text': 'Title'}, {'text': 'Description'}, {'text': 'Button1'}]
        self.assertTrue(window_blocks_ui(True, '#32770', 'Unsaved Document', template), 'a titled dialog blocks')
        self.assertTrue(window_blocks_ui(True, '#32770', '', [{'text': 'Title'}, {'text': 'OK'}]))
        automation = server.sw_automation
        with patch('solidworks_mcp.automation.base.detect_modal_dialog',
                   return_value=scan(REMINDER, children=REMINDER_TEXTS)):
            self.assertIsNone(automation.ui_preflight('execute_python', {}, mutating=True))

    def test_tooltip_over_enabled_main_window_is_not_modal(self):
        info = scan(TOOLTIP)
        self.assertFalse(info['modal'])
        self.assertEqual(info['state'], 'UI_READY')
        self.assertEqual(info['dialogs'], [])
        self.assertTrue(info['main_window_enabled'])
        # Still reported for diagnostics, explicitly as non-blocking.
        self.assertEqual(info['window_details'][0]['class'], 'tooltips_class32')
        self.assertFalse(info['window_details'][0]['blocking'])
        self.assertNotIn('detected_at', info)

    def test_real_dialog_is_modal_and_described(self):
        info = scan({**TOOLTIP, **SAVE_AS})
        self.assertTrue(info['modal'])
        self.assertEqual(info['dialogs'], ['Save As'])
        blocking = [d for d in info['window_details'] if d['blocking']]
        self.assertEqual([d['class'] for d in blocking], ['#32770'])
        self.assertEqual(len(blocking[0]['controls']), 2)

    def test_disabled_main_window_is_modal(self):
        self.assertTrue(scan({}, main_enabled=False)['modal'])
        self.assertTrue(scan(TOOLTIP, main_enabled=False)['modal'])

    def test_fast_scan_ignores_tooltips_but_not_dialogs(self):
        self.assertFalse(scan(TOOLTIP, fast=True)['modal'])
        self.assertTrue(scan(SAVE_AS, fast=True)['modal'])
        self.assertTrue(scan({}, main_enabled=False, fast=True)['modal'])

    def test_tooltip_does_not_block_a_tool_and_dialog_names_itself(self):
        automation = server.sw_automation
        with patch('solidworks_mcp.automation.base.detect_modal_dialog', return_value=scan(TOOLTIP)):
            self.assertIsNone(automation.ui_preflight('observe_model', {}, mutating=True))
        with patch('solidworks_mcp.automation.base.detect_modal_dialog', return_value=scan(SAVE_AS)):
            blocked = automation.ui_preflight('execute_model_code', {}, mutating=True)
        self.assertEqual(blocked['data']['error']['code'], 'MODAL_DIALOG_BLOCKING')
        self.assertEqual(blocked['data']['error']['details']['ui']['dialogs'], ['Save As'])

    def test_environment_diagnostics_are_not_gated_by_modality(self):
        blocked = {'success': False, 'message': 'modal', 'error_name': 'MODAL_DIALOG_BLOCKING'}
        answer = {'success': True, 'message': 'status', 'error_code': 0, 'error_name': 'swSuccess', 'data': {}}
        with patch.object(server.sw_automation, 'ui_preflight', return_value=blocked) as preflight, \
             patch.object(server.sw_automation, 'ui_postflight', side_effect=lambda name, result, **_: result), \
             patch.object(server, '_get_environment_status', return_value=answer):
            result = server._call_tool_direct('get_environment_status', {})
            self.assertTrue(result['success'])
            preflight.assert_not_called()
            self.assertEqual(server._call_tool_direct('get_model_context', {})['error_name'], 'MODAL_DIALOG_BLOCKING')


if __name__ == '__main__':
    unittest.main()
