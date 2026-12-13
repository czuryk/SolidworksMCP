"""Script files, arguments, helpers and a session namespace for execute_python.

In the car body session every call began with exec(open('swlib.py').read()) and tracebacks named
<string>. Now:
- execute_python(script_path=...) runs a .py file compiled under its own name, so a traceback
  names the file and the line; args reaches the script as the dictionary ARGS.
- register_helpers(paths) keeps helper files compiled (again only when the file changes); every
  execute_python runs them in the script's namespace first, as exec(open(...).read()) did.
- namespace="session" keeps the global names of the scripts from call to call while the same
  document is active in the same SolidWorks connection; reset_namespace drops them. The server's
  own names (sw, doc, automation, the helpers) are set afresh on every call.
SOLIDWORKS_MCP_SCRIPT_ROOTS (folders separated by ';') limits the files read by path; by default
any absolute path is read, as execute_model_code(code_path) does: a script can open any file anyway.
COM-free except for the scripts themselves.
"""

from __future__ import annotations

import ast
import copy
import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path

from ..shape_program import ProgramError

SCRIPT_LIMIT = 600000
MAX_HELPERS = 16
NAMESPACES = ('fresh', 'session')
DEFAULT_FILENAME = '<mcp-execute-python>'

_lock = threading.RLock()
_helpers = []
_session = {'key': None, 'document': None, 'globals': None, 'helpers': {}, 'calls': 0, 'created_at': None}

# The list of helper files outlives a restart of the server process (an unattended run
# failed with NameError on its first script after one). Only the server's own process keeps it on disk (main()
# turns it on), so tests and live scripts never touch the file. A list older than a day is not restored.
logger = logging.getLogger(__name__)
HELPERS_KEPT_SEC = 24 * 3600
_store = {'enabled': False, 'restored': False, 'info': None}


def helpers_file():
    """Where the server keeps the list of registered helper files."""
    override = os.environ.get('SOLIDWORKS_MCP_HELPERS_FILE')
    if override:
        return Path(override)
    return Path(os.environ.get('LOCALAPPDATA') or tempfile.gettempdir()) / 'SolidworksMCP' / 'python-helpers.json'


def enable_persistence():
    with _lock:
        _store['enabled'] = True


def _persist(records):
    if not _store['enabled']:
        return
    path = helpers_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps({'paths': [record['path'] for record in records], 'saved_at': time.time()}),
                             encoding='utf-8')
        os.replace(temporary, path)
    except OSError as exc:
        logger.info('Helper list not kept on disk: %s', exc)


def _restore():
    """Read the kept list once per process; files that are gone or fail to compile are left out and named."""
    if _store['restored'] or not _store['enabled']:
        return
    _store['restored'] = True
    try:
        kept = json.loads(helpers_file().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return
    age = time.time() - float(kept.get('saved_at') or 0)
    if not kept.get('paths') or age > HELPERS_KEPT_SEC:
        return
    restored, skipped = [], []
    for path in kept['paths'][:MAX_HELPERS]:
        try:
            restored.append(compile_helper(check_file(path, 'helper path')))
        except Exception as exc:
            skipped.append({'path': path, 'reason': str(exc)[:200]})
    _helpers[:] = restored
    _store['info'] = {'restored_from': str(helpers_file()), 'restored': [record['name'] for record in restored],
                      'skipped': skipped, 'age_min': round(age / 60, 1)}


def script_roots():
    raw = os.environ.get('SOLIDWORKS_MCP_SCRIPT_ROOTS', '')
    return [Path(item).resolve() for item in raw.split(';') if item.strip()]


def check_file(path, what='script_path'):
    """The resolved path of a readable .py file, or ProgramError."""
    if not isinstance(path, str) or not path.strip() or not Path(path).is_absolute():
        raise ProgramError('INVALID_PATH', f'{what} must be an absolute path of a .py file')
    file = Path(path)
    if file.suffix.lower() != '.py':
        raise ProgramError('INVALID_PATH', f'{what} must be a .py file: {path}')
    if not file.is_file():
        raise ProgramError('SCRIPT_NOT_FOUND', f'{what} does not exist: {path}', path=path)
    resolved = file.resolve()
    roots = script_roots()
    if roots and not any(resolved == root or root in resolved.parents for root in roots):
        raise ProgramError('PATH_OUTSIDE_ROOTS', f'{what} is outside SOLIDWORKS_MCP_SCRIPT_ROOTS',
                           path=str(resolved), roots=[str(root) for root in roots])
    if resolved.stat().st_size > SCRIPT_LIMIT:
        raise ProgramError('SCRIPT_LIMIT', f'{what} is larger than {SCRIPT_LIMIT // 1000} KB', path=str(resolved))
    return resolved


def read_source(file):
    try:
        return Path(file).read_text(encoding='utf-8-sig')
    except UnicodeDecodeError as exc:
        raise ProgramError('INVALID_ENCODING', f'{file} must be UTF-8 text') from exc


def resolve_source(code=None, script_path=None):
    """(source, filename) of the call: the code text or the script file, exactly one of them."""
    if bool(code) == bool(script_path):
        raise ProgramError('INVALID_ARGUMENT', 'execute_python takes code or script_path, exactly one of them')
    if code:
        if not isinstance(code, str):
            raise ProgramError('INVALID_ARGUMENT', 'code is the text of a Python script')
        return code, DEFAULT_FILENAME
    file = check_file(script_path)
    return read_source(file), str(file)


def top_level_names(source, filename):
    """Public names a helper defines at module level (functions, classes, assignments, imports)."""
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError:
        return []
    names = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.append(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                for item in ast.walk(target):
                    if isinstance(item, ast.Name):
                        names.append(item.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.extend((alias.asname or alias.name).split('.')[0] for alias in node.names)
    return sorted({name for name in names if not name.startswith('_')})


def compile_helper(file, previous=None):
    """A helper record; compiled again only when the file changed (mtime or size)."""
    stat = Path(file).stat()
    if previous and previous['mtime_ns'] == stat.st_mtime_ns and previous['size'] == stat.st_size:
        return previous
    from .appearance import guard_material_writes
    source = read_source(file)
    code, material_writes = guard_material_writes(source, str(file))
    return {'path': str(file), 'name': Path(file).stem, 'code': code, 'mtime_ns': stat.st_mtime_ns,
            'size': stat.st_size, 'names': top_level_names(source, str(file)),
            'material_writes_guarded': material_writes, 'compiled_at': time.time()}


def public(record):
    return {'path': record['path'], 'names': record['names'][:60], 'name_count': len(record['names']),
            'size_bytes': record['size'],
            'modified': time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(record['mtime_ns'] / 1e9))}


def register(paths, replace=True):
    """Set (or extend) the helper files; every file is checked and compiled before anything changes."""
    if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
        raise ProgramError('INVALID_ARGUMENT', 'paths is a list of absolute .py file paths')
    files = [check_file(path, 'helper path') for path in paths]
    with _lock:
        # An explicit registration replaces whatever a restart would bring back.
        _store['restored'] = True
        known = {record['path']: record for record in _helpers}
        records = [] if replace else list(_helpers)
        for file in files:
            if any(record['path'] == str(file) for record in records):
                continue
            records.append(compile_helper(file, known.get(str(file))))
        if len(records) > MAX_HELPERS:
            raise ProgramError('INVALID_ARGUMENT', f'At most {MAX_HELPERS} helper files')
        _helpers[:] = records
        _persist(records)
        # Helpers run again in a session namespace once they are new there.
        return [public(record) for record in records]


def helpers():
    with _lock:
        _restore()
        return [public(record) for record in _helpers]


def restored_info():
    """What a restart brought back from the kept list (None when nothing was restored)."""
    with _lock:
        return copy.deepcopy(_store['info'])


def missing_name_hint(exc):
    """A hint for a NameError of a script: whether any helper file was there to define the name."""
    if not isinstance(exc, NameError):
        return None
    with _lock:
        names = sorted({name for record in _helpers for name in record['names']})
    if not names:
        return ('No helper files are registered in this server process (the list is empty after a restart older '
                'than a day): register_helpers(paths=[...]) once, or pass helpers=[...] to this execute_python')
    return ('The name is defined neither by the script nor by the registered helpers (' + ', '.join(names[:20]) +
            (', ...' if len(names) > 20 else '') + ')')


def helper_paths():
    with _lock:
        return [record['path'] for record in _helpers]


def failure_location(exc, code=None, files=()):
    """{file, line, function, source} of the innermost frame of the script or a helper, or None."""
    import traceback
    wanted = {str(item) for item in files if item} | {DEFAULT_FILENAME}
    if isinstance(exc, SyntaxError) and exc.filename in wanted:
        return {'file': exc.filename, 'line': exc.lineno,
                **({'source': exc.text.strip()} if (exc.text or '').strip() else {})}
    for frame in reversed(traceback.extract_tb(exc.__traceback__) if exc.__traceback__ else []):
        if frame.filename not in wanted:
            continue
        text = (frame.line or '').strip()
        if not text and frame.filename == DEFAULT_FILENAME and isinstance(code, str):
            lines = code.splitlines()
            if 0 < (frame.lineno or 0) <= len(lines):
                text = lines[frame.lineno - 1].strip()
        return {'file': frame.filename, 'line': frame.lineno, 'function': frame.name,
                **({'source': text[:300]} if text else {})}
    return None


def refreshed_helpers():
    with _lock:
        _restore()
        records = []
        for record in _helpers:
            if not Path(record['path']).is_file():
                raise ProgramError('HELPER_NOT_FOUND', 'A registered helper file is gone: ' + record['path']
                                   + ' (register_helpers with the current list)', path=record['path'])
            records.append(compile_helper(record['path'], record))
        _helpers[:] = records
        return list(records)


def call_helpers(paths):
    """Records of the helper files of one call (execute_python helpers=[...]): checked and compiled, not kept."""
    if paths is None:
        return []
    if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths) or len(paths) > MAX_HELPERS:
        raise ProgramError('INVALID_ARGUMENT', f'helpers is a list of at most {MAX_HELPERS} absolute .py file paths')
    return [compile_helper(check_file(path, 'helper path')) for path in paths]


def prepare_namespace(base, namespace='fresh', document=None, connection=None, args=None, extra=None,
                      document_named=False):
    """(globals, info, helpers to run) for one call.

    base: the server's names for this call (sw, doc, helpers...). document and connection identify
    the active document and the SolidWorks connection a session namespace belongs to. extra: helper
    records of this call only (call_helpers), run after the registered ones every time.
    document_named: the call named its part (execute_python document_path); a session namespace then starts
    again on another part, while without it a different active part is refused (the
    next script after an edit of the wheel ran on the wheel).
    """
    if namespace not in NAMESPACES:
        raise ProgramError('INVALID_ARGUMENT', 'namespace is "fresh" (default) or "session"')
    if args is not None and not isinstance(args, dict):
        raise ProgramError('INVALID_ARGUMENT', 'args is an object; the script reads it as ARGS')
    records = refreshed_helpers()
    info = {'namespace': namespace}
    with _lock:
        if namespace == 'fresh':
            names, run = base, records
        else:
            key = (document, connection)
            reason = ('new' if _session['globals'] is None else
                      'document_changed' if _session['key'] != key else None)
            if (reason == 'document_changed' and not document_named and _session['key'][1] == connection
                    and _session.get('document')):
                raise ProgramError('DOCUMENT_CHANGED', f"The session namespace belongs to {_session['document']}, "
                                   f'but the active document is {document}: pass document_path (that part keeps '
                                   'the namespace; another part starts a new one) or namespace="fresh"',
                                   session_document=_session['document'], active_document=document)
            if reason:
                _session.update(key=key, document=document, globals={}, helpers={}, calls=0,
                                created_at=time.time())
                info['session'] = reason
            names = _session['globals']
            names.update(base)
            run = [record for record in records if _session['helpers'].get(record['path']) != record['mtime_ns']]
            _session['calls'] += 1
            info['session_calls'] = _session['calls']
        names['ARGS'] = copy.deepcopy(args) if args is not None else {}
        names['result'] = None
    if records:
        info['helpers'] = [record['name'] for record in run] if namespace == 'session' else \
            [record['name'] for record in records]
    if extra:
        info['call_helpers'] = [record['name'] for record in extra]
        run = list(run) + list(extra)
    restored = _store['info']
    if restored and records:
        info['helpers_restored'] = restored
    return names, info, run


def helpers_ran(records):
    """A session namespace remembers which helper versions it executed."""
    with _lock:
        for record in records:
            _session['helpers'][record['path']] = record['mtime_ns']


def reset():
    with _lock:
        names = _session['globals']
        dropped = sorted(name for name in (names or {}) if not name.startswith('__'))
        _session.update(key=None, document=None, globals=None, helpers={}, calls=0, created_at=None)
    return {'reset': names is not None, 'names_dropped': len(dropped)}


def session_state():
    with _lock:
        return {'active': _session['globals'] is not None, 'document': _session['document'],
                'calls': _session['calls']}


class PythonScriptOperations:
    """register_helpers and reset_namespace (expert tools, COM-free)."""

    def register_helpers(self, paths=None, replace=True, clear=False):
        """clear=true empties the list: Kiro drops an empty paths list from nested arguments (measured)."""
        if clear:
            if paths:
                return self._error('INVALID_ARGUMENT', 'clear=true empties the list; it takes no paths')
            paths = []
        elif paths is None:
            return self._error('INVALID_ARGUMENT', 'paths is required (absolute .py files); clear=true empties the '
                               'list. paths=[] does too, but some MCP clients drop an empty list')
        try:
            records = register(paths, bool(replace))
        except ProgramError as exc:
            return self._error(exc.code, str(exc), details=exc.details or None)
        data = {'helpers': records, 'count': len(records),
                'shared': 'every session of this server process runs them'}
        if _store['enabled']:
            data['kept_in'] = str(helpers_file())
            data['kept_hours'] = HELPERS_KEPT_SEC // 3600
        return self._result(True, f'{len(records)} helper file(s) run before every execute_python', data=data)

    def reset_namespace(self):
        data = reset()
        return self._result(True, 'Session namespace dropped' if data['reset'] else 'No session namespace was kept',
                            data=data)
