"""A create that failed keeps what it had built, and create(resume=true) goes on from there.

An error in the last component of a large part threw away five to ten minutes of
building, and nothing was left to look at. The document is now saved as <name>.failed.SLDPRT beside the output path
before it is closed: the components that came out, without the leftovers of the one that failed, with a program record
of their own, so observe_model, inspect_model and an edit work on it like on any part. create with resume=true opens
it, builds the corrected program by the ordinary reconcile (equal components stay) and saves the part under its own
name. A new failure replaces the file, a successful create deletes it.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
import time
import uuid
from pathlib import Path

from ..shape_program import ProgramError
from .com_utils import build_scope, com_get, command_scope, is_rpc_disconnect, typed

logger = logging.getLogger('SolidWorksMCP.FailedBuild')

# Entries every part has; the rest of a tree is geometry some component made.
CONTAINER_TYPES = {'DetailCabinet', 'AmbientLight', 'DirectionLight', 'OriginProfileFeature'}
PASSES = 3


def failed_path(path):
    """Where a failed create of this part keeps what it built."""
    path = Path(path)
    return path.with_name(path.stem + '.failed' + path.suffix)


def is_container(kind):
    return kind in CONTAINER_TYPES or str(kind).endswith('Folder')


def leftovers(entries, base, owned):
    """Names of the tree entries no finished component owns, the newest first. A sketch two features share is listed
    once more as name<2>: it belongs to whoever owns the name."""
    known = set(base) | set(owned)
    names = [entry.name for entry in entries if not is_container(entry.type)
             and entry.name not in known and re.sub(r'<\d+>$', '', entry.name) not in known]
    return list(reversed(list(dict.fromkeys(names))))


def leave_sketch(doc):
    """A component that failed inside a sketch left it open; nothing can be deleted or saved then."""
    if com_get(doc, 'GetActiveSketch2', default=None) is not None:
        doc.SketchManager.InsertSketch(True)


def _delete(automation, doc, names):
    extension = typed(com_get(doc, 'Extension'), 'IModelDocExtension') or doc.Extension
    for name in names:
        feature = automation._find_feature(doc, name)
        if feature is None:
            continue
        doc.ClearSelection2(True)
        if feature.Select2(False, 0):
            extension.DeleteSelection2(0)
    doc.ClearSelection2(True)


def clear_unfinished(automation, doc, base, owned):
    """Delete what the failed component left in the tree; the names that would not go."""
    from .feature_index import tree_entries
    for _ in range(PASSES):
        names = leftovers(tree_entries(automation, doc), base, owned)
        if not names:
            return []
        _delete(automation, doc, names)
    return leftovers(tree_entries(automation, doc), base, owned)


def finished_program(program, done):
    """The program of the components that came out: what the record of a failed build describes."""
    from .shape_reconcile import reduced_program
    reduced = reduced_program(program, done)
    reduced.pop('folders', None)               # folders come last: none are in this tree
    text = json.dumps([reduced['nodes'], reduced.get('parameters')], sort_keys=True, default=str)
    reduced['program_hash'] = hashlib.sha256(text.encode()).hexdigest()
    return reduced


def unlink_pair(path):
    """Delete a part and its sidecar; False when one of them stays (it is open somewhere)."""
    gone = True
    for item in (Path(path), Path(path).with_suffix('.shape.json')):
        try:
            item.unlink(missing_ok=True)
        except OSError:
            gone = False
    return gone


def discard_failed(automation, path):
    """After a successful create: the failed file of the same part is history."""
    kept = failed_path(path)
    if not kept.exists() and not kept.with_suffix('.shape.json').exists():
        return False
    _close_kept(automation, kept)
    return unlink_pair(kept)


def _close_kept(automation, kept):
    """Close a failed file someone looked at, so it can be replaced; one with changes stays open."""
    doc = automation.open_document_at(str(kept))
    if doc is not None and not bool(com_get(doc, 'GetSaveFlag', default=False)):
        automation.app.CloseDoc(automation._get_doc_path(doc) or automation._get_doc_title(doc))


def _same_document(automation, doc):
    active = automation.app.ActiveDoc
    return active is not None and automation._get_doc_title(active) == automation._get_doc_title(doc)


def native_of_finished(automation, doc, compiler, done):
    """The native map of the finished components: the equations written, bodies named, leftovers gone."""
    from .shape_reconcile import restore_ownership
    owned = {name for item in done for key in ('features', 'support')
             for name in (compiler.ownership[item].get(key) or [])} | set(done)
    base = set(compiler.base_names or ())
    leave_sketch(doc)
    stuck = clear_unfinished(automation, doc, base, owned)
    keep = owned | base
    compiler.dimension_equations = {target: item for target, item in compiler.dimension_equations.items()
                                    if target.split('@')[-1] in keep}
    compiler.pending_equations = [target for target, item in compiler.dimension_equations.items() if item['index'] < 0]
    compiler.flush_equations()
    com_get(typed(com_get(doc, 'GetEquationMgr'), 'IEquationMgr'), 'EvaluateAll')
    compiler.support = [name for name in compiler.support if name in keep]
    compiler.feature_refs = {name: ref for name, ref in compiler.feature_refs.items() if name in keep}
    compiler.curves = [curve for curve in compiler.curves if curve['sketch'] in keep]
    for key in ('components', 'ownership', 'scale_features', 'placement_features'):
        setattr(compiler, key, {name: item for name, item in getattr(compiler, key).items() if name in done})
    specs = [spec for name, spec in compiler.spec_index.items() if name in done]
    consumers = {seed: spec['id'] for spec in specs
                 for seed in (spec['seeds'] if spec['kind'] == 'combine' else spec.get('consumes', []))}
    from .feature_index import tree_entries
    native = compiler.native_record(specs, {entry.name: entry.type for entry in tree_entries(automation, doc)})
    restore_ownership(automation, doc, native, consumers, ['the unfinished component'])
    return native, stuck


def keep_failed(automation, doc, path, program, code, compiler, error):
    """Save what a failed create built as <name>.failed.SLDPRT; {path, components_built, ...} for the answer, None
    when nothing is worth keeping. Never raises: the error of the build is the one to report."""
    try:
        return _keep_failed(automation, doc, Path(path), program, code, compiler, error)
    except Exception as exc:
        logger.warning('The failed build of %s was not kept: %s', path, exc)
        return {'kept': False, 'reason': str(exc)[:200]}


def _keep_failed(automation, doc, path, program, code, compiler, error):
    from .shape_parametric import write_record
    if compiler is None or compiler.base_names is None or is_rpc_disconnect(error):
        return None
    done = {name for name in compiler.ownership if name in compiler.spec_index}
    if not done or not _same_document(automation, doc):
        return None
    started = time.perf_counter()
    details = getattr(error, 'details', None) or {}
    kept = failed_path(path)
    order = [node['id'] for node in program['nodes']]
    failed = details.get('component') or next((name for name in order if name not in done), None)
    with command_scope(automation.app), build_scope(doc):
        native, stuck = native_of_finished(automation, doc, compiler, done)
        reduced = finished_program(program, done)
        native.update(document=str(kept), program_hash=reduced['program_hash'])
        record = {'schema_version': 2, 'model_id': uuid.uuid4().hex, 'revision': uuid.uuid4().hex, 'program': reduced,
                  'native': native, 'source': code,
                  'failed': {'component': failed, 'code': getattr(error, 'code', type(error).__name__),
                             'message': str(error)[:400]}}
        write_record(doc, record)
    _close_kept(automation, kept)
    unlink_pair(kept)
    saved = automation.save_document(str(kept))
    if not saved.get('success'):
        raise ProgramError('SAVE_FAILED', saved.get('message', 'Cannot save the failed build'))
    from .runtime import atomic_json_write
    atomic_json_write(str(kept.with_suffix('.shape.json')),
                      {**copy.deepcopy(record), 'native_file_sha256': hashlib.sha256(kept.read_bytes()).hexdigest()})
    missing = [name for name in order if name not in done]
    resume = ('mode="create" with the same output_path, the corrected program and resume=true builds only what '
              'differs from this file')
    if getattr(error, 'code', None) == 'OPERATION_CANCELLED':
        failed, resume = None, 'mode="create" with the same output_path and resume=true goes on from this file'
    return {'kept': True, 'path': str(kept), 'components_built': len(done), 'components_missing': len(missing),
            **({'failed_component': failed} if failed else {}), **({'not_removed': stuck[:8]} if stuck else {}),
            'elapsed_ms': round((time.perf_counter() - started) * 1000), 'resume': resume}


def open_failed(automation, path):
    """(document, record) of the kept build of a part, active."""
    kept = failed_path(path)
    from .shape_parametric import read_record
    if not kept.is_file():
        raise ProgramError('NO_FAILED_BUILD', 'resume=true goes on from a failed create, and there is none for this '
                           'output path: create without resume', expected_file=str(kept))
    opened = automation.open_document(str(kept))
    doc = automation.app.ActiveDoc
    if not opened.get('success') or doc is None or \
            Path(automation._get_doc_path(doc) or '.').resolve() != kept.resolve():
        raise ProgramError('NO_FAILED_BUILD', opened.get('message') or 'The failed build does not open',
                           expected_file=str(kept))
    record = read_record(doc, use_cache=False)
    if not record:
        raise ProgramError('NO_FAILED_BUILD', 'The failed build has no program record: create without resume',
                           expected_file=str(kept))
    return doc, record
