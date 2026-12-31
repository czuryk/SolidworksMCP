"""The state of the feature tree after a build, read in one pass: errors, types, what is shown.

An edit of a large part (982 names in the tree) read the error of every feature
twice, one cross-process search and read at a time (23 s), and hid 567 sketches and planes one by one although all of
them were hidden already (15 s). One walk reads the errors in a second or two (feature_index.tree_entries), and only
what is shown gets hidden, all sketches with one command and all reference geometry with another.
"""

from __future__ import annotations

import logging

from ..shape_program import ProgramError
from .com_utils import com_get, create_select_data, is_rpc_disconnect, typed

logger = logging.getLogger('SolidWorksMCP.TreeState')

SHOWN = 2                    # swVisibilityState_e: 1 hidden, 2 shown
REFERENCE_TYPES = {'RefPlane', 'RefAxis', 'RefPoint', 'CompositeCurve', 'RefCurve', 'CoordSys'}


class TreeState:
    """The first entry of every name of the tree: type, error (code, warning) and the feature itself.

    Use it inside the command scope of the build and drop it there: every released feature is a cross-process call
    outside of one."""

    def __init__(self, automation, doc):
        from .feature_index import first_of_each, tree_entries
        self.automation, self.doc = automation, doc
        entries = tree_entries(automation, doc, keep=True, errors=True)
        self.types = {entry.name: entry.type for entry in entries}
        self.entries = {entry.name: entry for entry in first_of_each(entries)}

    def health(self, names):
        """Raise NATIVE_REBUILD_FAILED with every named feature that is missing or carries an error or a warning."""
        issues = []
        for name in dict.fromkeys(names):
            entry = self.entries.get(name)
            if entry is None:
                # A name the walk does not list may still answer a search (a feature inside another one).
                feature = self.automation._find_feature(self.doc, name)
                if feature is None:
                    issues.append({'feature': name, 'code': 'MISSING'})
                    continue
                code, warning = typed(feature, 'IFeature').GetErrorCode2()
                kind = str(com_get(feature, 'GetTypeName2', default=''))
            else:
                (code, warning), kind = entry.error or (0, False), entry.type
            if code:
                issues.append({'feature': name, 'type': kind, 'code': code, 'warning': bool(warning)})
        if issues:
            first = issues[0]
            raise ProgramError('NATIVE_REBUILD_FAILED', 'Native feature errors or warnings: ' + first['feature'] +
                               (' (' + first['type'] + ')' if first.get('type') else ''), features=issues)

    def shown(self, names):
        """The named features that are not hidden; one whose state cannot be read counts as shown."""
        found, dispid = [], None
        for name in dict.fromkeys(names):
            entry = self.entries.get(name)
            if entry is None:
                continue
            feature, state = entry.feature, None
            try:
                if type(feature).__name__ == 'PyIDispatch':
                    import pythoncom
                    if dispid is None:
                        dispid = feature.GetIDsOfNames('Visible')
                    state = feature.Invoke(dispid, 0, pythoncom.DISPATCH_PROPERTYGET | pythoncom.DISPATCH_METHOD, True)
                else:
                    state = com_get(feature, 'Visible', default=None)
            except Exception as exc:
                if is_rpc_disconnect(exc):
                    raise
            if state is None or int(state) == SHOWN or int(state) not in (1, 2):
                found.append(entry)
        return found

    def hide(self, names):
        """Hide the named sketches, curves and reference geometry that are shown; the names hidden."""
        shown = self.shown(names)
        for reference, command in ((False, 'BlankSketch'), (True, 'BlankRefGeom')):
            group = [entry for entry in shown if (entry.type in REFERENCE_TYPES) == reference]
            if group:
                self._blank(group, command)
        self.doc.ClearSelection2(True)
        return [entry.name for entry in shown]

    def _blank(self, group, command):
        from .native_stl import dispatch_array
        self.doc.ClearSelection2(True)
        if len(group) > 1:
            try:
                extension = typed(com_get(self.doc, 'Extension'), 'IModelDocExtension') or self.doc.Extension
                chosen = int(extension.MultiSelect2(dispatch_array([entry.feature for entry in group]), False,
                                                    create_select_data(self.doc, 0)) or 0)
                if chosen == len(group):
                    com_get(self.doc, command)
                    return
            except Exception as exc:
                if is_rpc_disconnect(exc):
                    raise
                logger.debug('MultiSelect2 of %d features failed, hiding one by one: %s', len(group), exc)
        for entry in group:
            self.doc.ClearSelection2(True)
            feature = self.automation._find_feature(self.doc, entry.name)
            if feature is not None and feature.Select2(False, 0):
                com_get(self.doc, command)
