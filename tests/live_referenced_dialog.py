"""Answers the dialogs SolidWorks shows while a live test opens a COPY of a car body part, COM-free.

Opening the broken car body part showed, in this order: a task dialog "Rebuild / Don't rebuild",
"Open External Referenced documents" and What's Wrong; the open call waits until the first two
are answered. While the context is active a thread clicks "Don't rebuild", then "Don't open any
referenced documents" and OK, and closes What's Wrong (Win32 BM_CLICK). Any other dialog is left
alone and reported in `seen`. Only for test copies: nothing here decides for a user's part.
"""
import re
import threading
import time

from solidworks_mcp.automation.com_utils import detect_modal_dialog


def _label(text):
    return re.sub(r"[\u2019'`&]", '', str(text or '')).strip().lower()


class ReferencedDocumentsAnswer:
    def __init__(self, interval=0.2):
        self.interval = interval
        self.answered, self.seen = [], []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(timeout=5)
        return False

    def _run(self):
        import win32api
        import win32con
        while not self._stop.is_set():
            try:
                state = detect_modal_dialog()
            except Exception:
                state = {}
            for dialog in state.get('window_details') or []:
                if not dialog.get('blocking'):
                    continue
                text = _label(dialog.get('title')) + '\n' + '\n'.join(_label(c.get('text'))
                                                                     for c in dialog.get('controls', []))
                buttons = [c for c in dialog.get('controls', []) if str(c.get('class', '')).lower() == 'button'
                           and c.get('visible', True)]
                choice = next((c for c in buttons if 'dont open any' in _label(c.get('text'))), None)
                confirm = next((c for c in buttons if _label(c.get('text')) == 'ok'), None)
                skip_rebuild = next((c for c in buttons if _label(c.get('text')) == 'dont rebuild'), None)
                if 'referenced' in text and choice is not None and confirm is not None:
                    win32api.PostMessage(int(choice['hwnd']), win32con.BM_CLICK, 0, 0)
                    time.sleep(0.3)
                    win32api.PostMessage(int(confirm['hwnd']), win32con.BM_CLICK, 0, 0)
                    self.answered.append({'title': dialog.get('title'), 'choice': 'dont_open_references',
                                          'at': time.time()})
                    time.sleep(1.0)
                elif skip_rebuild is not None:
                    win32api.PostMessage(int(skip_rebuild['hwnd']), win32con.BM_CLICK, 0, 0)
                    self.answered.append({'title': dialog.get('title'), 'choice': 'dont_rebuild', 'at': time.time()})
                    time.sleep(1.0)
                elif dialog.get('classification') == 'rebuild_error':
                    from solidworks_mcp.automation.com_utils import close_rebuild_error_dialog
                    closed = close_rebuild_error_dialog(dialog)
                    self.answered.append({'title': dialog.get('title'), 'choice': 'close',
                                          'resolved': closed.get('resolved'), 'at': time.time()})
                    time.sleep(1.0)
                elif dialog.get('title') not in [item['title'] for item in self.seen]:
                    self.seen.append({'title': dialog.get('title'), 'class': dialog.get('class'),
                                      'text': dialog.get('text', '')[:300]})
            self._stop.wait(self.interval)
