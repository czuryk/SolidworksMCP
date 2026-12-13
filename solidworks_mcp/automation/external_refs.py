"""External references of a part: list them, break them once with a check.

The car body project (2-6.12.2026): the body held two Insert Part features linked to the wheel part, so every open and
every restore_checkpoint waited for the dialog "Open External Referenced documents" until a person answered it, and a
break with the wrong flag (BreakAllExternalFileReferences2(True): insert the source's features and rebuild the whole
tree) hung SolidWorks on a 1260-feature part. Measured on SW2026 SP2.1 (06.12.2026): ListExternalFileReferences2
answers nine arrays; after BreakAllExternalFileReferences2(False) the references stay listed with status 0 (broken)
and the part opens without the dialog.
"""

from __future__ import annotations

import time
from pathlib import Path

from ..shape_program import ProgramError
from .com_utils import com_get, read_scope, typed

# swExternalReferenceStatus_e
STATUS = {0: 'broken', 1: 'locked', 3: 'in_context', 4: 'out_of_context', 5: 'dangling'}
FIELDS = ('model', 'component', 'feature', 'data_type', 'status_code', 'entity', 'feature_component',
          'config_option', 'config_name')
BOX_NOISE_MM = 0.002


def _target(automation, document_path):
    if document_path is not None:
        if not isinstance(document_path, str) or not Path(document_path).is_absolute():
            raise ProgramError('INVALID_PATH', 'document_path must be an absolute saved part path')
        from .shape_observation import activate_target
        activate_target(automation, document_path)
    doc, error = automation.get_active_doc()
    if error:
        raise ProgramError('NO_ACTIVE_DOCUMENT', (error.get('message') if isinstance(error, dict) else None) or
                           'No active document')
    return doc


def references(doc):
    """The external references of a document as records; the status is named (swExternalReferenceStatus_e)."""
    extension = typed(typed(doc, 'IModelDoc2').Extension, 'IModelDocExtension')
    answer = extension.ListExternalFileReferences2(None, None, None, None, None, None, None, None, None)
    columns = [list(column) if isinstance(column, (list, tuple)) else [] for column in (answer or ())]
    count = max((len(column) for column in columns), default=0)
    records = []
    for index in range(count):
        row = {name: (columns[position][index] if position < len(columns) and index < len(columns[position])
                      else None) for position, name in enumerate(FIELDS)}
        code = row.pop('status_code')
        row['status'] = STATUS.get(int(code), str(code)) if code is not None else None
        row['status_code'] = code
        records.append({key: value for key, value in row.items() if value not in (None, '')})
    return records


def body_states(automation, doc):
    """{body: (faces, box mm, volume mm3)} of the solid bodies, to prove a break changed no geometry."""
    states = {}
    for body in automation._get_solid_bodies(doc) or []:
        box = com_get(body, 'GetBodyBox', default=None)
        props = com_get(typed(body, 'IBody2'), 'GetMassProperties', 1.0, default=None)
        volume = float(list(props)[3]) * 1e9 if props is not None and len(list(props)) > 3 else None
        states[str(com_get(body, 'Name'))] = (int(com_get(body, 'GetFaceCount', default=0) or 0),
                                              tuple(float(v) * 1000. for v in box) if box else None, volume)
    return states


def compare_states(before, after):
    """The bodies a break changed: gone, new, or with other faces, box or volume (beyond round-off)."""
    changes = []
    for name in sorted(set(before) | set(after)):
        if name not in after or name not in before:
            changes.append({'body': name, 'change': 'removed' if name not in after else 'added'})
            continue
        (faces_a, box_a, volume_a), (faces_b, box_b, volume_b) = before[name], after[name]
        moved = (max(abs(a - b) for a, b in zip(box_a, box_b)) if box_a and box_b else 0.)
        grown = abs(volume_a - volume_b) if volume_a is not None and volume_b is not None else 0.
        if faces_a != faces_b or moved > BOX_NOISE_MM or grown > max(1e-6 * abs(volume_a or 0.), 1e-3):
            changes.append({'body': name, 'faces': [faces_a, faces_b], 'box_moved_mm': round(moved, 4),
                            'volume_change_mm3': round(grown, 4)})
    return changes


class ExternalReferenceOperations:
    """list_external_references and break_external_references (expert tools)."""

    def list_external_references(self, document_path=None):
        try:
            doc = _target(self, document_path)
            with read_scope(self):
                records = references(doc)
            counts = {}
            for record in records:
                counts[record.get('status')] = counts.get(record.get('status'), 0) + 1
            return self._result(True, f'{len(records)} external reference(s)', data={
                'document': str(self._get_doc_path(doc) or ''), 'references': records[:50], 'count': len(records),
                'by_status': counts,
                **({'note': 'A part with references that are not broken opens with the dialog "Open External '
                            'Referenced documents" unless it is opened silently; break_external_references(false) '
                            'ends that for good'} if any(r.get('status') != 'broken' for r in records) else {})})
        except ProgramError as exc:
            return self._error(exc.code, str(exc), details=exc.details or None)

    def break_external_references(self, document_path=None, insert_features=False, confirm_insert_features=False,
                                  checkpoint=True):
        started = time.perf_counter()
        try:
            if not isinstance(insert_features, bool) or not isinstance(checkpoint, bool):
                raise ProgramError('INVALID_ARGUMENT', 'insert_features and checkpoint are true or false')
            if insert_features and confirm_insert_features is not True:
                raise ProgramError('INVALID_ARGUMENT', 'insert_features=true inserts the features of the source part '
                                   'and rebuilds the whole tree (it hung a 1260-feature part): pass '
                                   'confirm_insert_features=true to do it anyway')
            doc = _target(self, document_path)
            with read_scope(self):
                listed = references(doc)
                before = body_states(self, doc)
            if not listed:
                return self._result(True, 'The part has no external references', data={'references': 0})
            record = None
            if checkpoint:
                from .checkpoints import make_checkpoint
                record = make_checkpoint(self, label='before break_external_references')
            extension = typed(typed(doc, 'IModelDoc2').Extension, 'IModelDocExtension')
            extension.BreakAllExternalFileReferences2(bool(insert_features))
            typed(doc, 'IModelDoc2').EditRebuild3()
            with read_scope(self):
                after_list = references(doc)
                after = body_states(self, doc)
            changed = compare_states(before, after)
            data = {'document': str(self._get_doc_path(doc) or ''), 'insert_features': insert_features,
                    'references_before': len(listed),
                    'broken': sum(1 for item in after_list if item.get('status') == 'broken'),
                    'still_linked': [item for item in after_list if item.get('status') != 'broken'][:20],
                    'bodies_checked': len(after), 'bodies_changed': changed[:24], 'document_dirty': True,
                    'elapsed_ms': round((time.perf_counter() - started) * 1000),
                    'next': 'save_document keeps the break'}
            if record:
                data['checkpoint'] = {key: record[key] for key in ('checkpoint_id', 'method', 'elapsed_ms')}
            if changed:
                from ..error_actions import expert
                return self._error('BREAK_CHANGED_GEOMETRY', f'{len(changed)} bod(ies) changed when the references '
                                   'were broken', details={**data, 'recommended_actions': (
                                       [expert('restore_checkpoint', 'Puts the part back as it was before the break',
                                               checkpoint_id=record['checkpoint_id'], discard_unsaved=True)]
                                       if record else [])})
            return self._result(True, f"{data['broken']} of {len(after_list)} reference(s) broken; the bodies did "
                                      'not change; save_document keeps it', data=data)
        except ProgramError as exc:
            return self._error(exc.code, str(exc), details=exc.details or None)
