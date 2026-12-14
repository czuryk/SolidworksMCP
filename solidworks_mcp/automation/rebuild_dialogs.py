"""No What's Wrong dialog during server operations.

With the system option "Show errors every rebuild" (swShowErrorsEveryRebuild, on by default) a
rebuild that leaves an error opens the modal What's Wrong dialog. Raised by an API call it blocks
SolidWorks and the server until a person closes it: ten MODAL_DIALOG_BLOCKING answers in the
car body session. Every CAD call of the server turns the option off for its duration through the
journaled PreferenceScope (the original is on disk before the change and restored afterwards,
also after a killed server) and reports the errors in its answer instead (feature_health).

A What's Wrong window that is open anyway (raised by the user, a script or a rebuild outside a
server call) is closed with its Close button before and after a call when it is the only window in
the way (close_whats_wrong); the answer lists it under closed_dialogs with the feature errors.

SOLIDWORKS_MCP_REBUILD_DIALOGS=1 keeps the user's setting and every such window.
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import contextmanager

logger = logging.getLogger(__name__)

OPTION = 'swShowErrorsEveryRebuild'
PURPOSE = 'rebuild_errors'


def real_application(app):
    """Only a live SolidWorks (a COM dispatch) gets its options changed; test doubles never do."""
    return app is not None and type(getattr(app, '_oleobj_', None)).__name__ == 'PyIDispatch'


def suppress(automation):
    """Turn the option off for one operation; the PreferenceScope to restore, or None."""
    if os.environ.get('SOLIDWORKS_MCP_REBUILD_DIALOGS') == '1':
        return None
    app = getattr(automation, 'app', None) if automation is not None else None
    if not real_application(app):
        return None
    from .export_options import PreferenceScope
    scope = None
    try:
        scope = PreferenceScope(app, PURPOSE)
        scope.apply({OPTION: False})
    except Exception as exc:
        # The operation runs anyway: a dialog stays possible, as before 6.36.
        logger.warning('Show errors every rebuild could not be switched off: %s', exc)
    return scope


def restore(scope, automation=None):
    """Put the user's value back. When the operation restarted SolidWorks (memory guard), the
    value is restored in the new instance: the old one wrote ours to the registry on exit."""
    if scope is None:
        return None
    from .abandoned import is_abandoned
    if is_abandoned():
        # 6.46.0rc53: the thread a forced restart left behind restores nothing; its journal is replayed by the next
        # scope of the live thread (14.12.2026: it tried the ended SolidWorks and the object of another thread).
        return scope.restore()
    result = None
    try:
        result = scope.restore()
    except Exception as exc:
        logger.info('Show errors every rebuild not restored on the first try: %s', exc)
    if (result is None or result.get('failed')) and automation is not None:
        app = getattr(automation, 'app', None)
        if real_application(app):
            try:
                from .com_utils import typed
                scope.native = typed(app, 'ISldWorks') or app
                result = scope.restore()
            except Exception as exc:
                logger.warning('Show errors every rebuild could not be restored (the journal keeps it): %s', exc)
    return result


def close_whats_wrong(ui, automatic=True):
    """Close the What's Wrong windows when they are all that blocks; (closed, UI state after).

    Measured on SW2026 SP2.1: What's Wrong is a #32770 window of SLDWORKS.exe with the main frame
    enabled, so API calls keep working, but the preflight of every mutating call stopped at it
    (MODAL_DIALOG_BLOCKING). It shows nothing the tree does not: its list is an owner-drawn grid,
    feature_health reads the same errors. automatic=True (preflight, postflight) also requires the
    main frame enabled and honours SOLIDWORKS_MCP_REBUILD_DIALOGS=1; recover_environment with
    dialog_policy={"rebuild_error": "close"} passes automatic=False. Any other blocking window
    leaves everything as it is.
    """
    if automatic and os.environ.get('SOLIDWORKS_MCP_REBUILD_DIALOGS') == '1':
        return [], ui
    blocking = [item for item in ui.get('window_details') or [] if item.get('blocking')]
    if not blocking or any(item.get('classification') != 'rebuild_error' for item in blocking):
        return [], ui
    if automatic and ui.get('main_window_enabled') is False:
        return [], ui
    from .com_utils import close_rebuild_error_dialog, detect_modal_dialog
    closed = []
    for dialog in blocking:
        answer = close_rebuild_error_dialog(dialog)
        closed.append({'title': dialog.get('title'), 'resolved': bool(answer.get('resolved')),
                       **({'button': answer['button']} if answer.get('button') else {}),
                       **({'reason': answer['reason']} if answer.get('reason') else {})})
    if not any(item['resolved'] for item in closed):
        return closed, ui
    current = detect_modal_dialog()
    deadline = time.time() + 3.0
    while current.get('modal') and time.time() < deadline:
        time.sleep(0.1)
        current = detect_modal_dialog()
    logger.info("What's Wrong closed: %s", closed)
    return closed, current


@contextmanager
def rebuild_dialogs_suppressed(automation):
    scope = suppress(automation)
    try:
        yield scope
    finally:
        restore(scope, automation)
