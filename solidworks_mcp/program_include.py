"""Shared geometry of several shape programs: model.include, model.only; COM-free.

A hatch cut out of a hull needs the skin of the hull: 40 section curves, grooves and a lamp box were copied by hand from one
program into the other, and the next change of the hull had to be made twice. model.include('common/skin.py') runs a shared
file inside the program: its components become components of this part. The record of the part keeps the text and the hash of
every file, so the part stays editable without them and get_model_context names a file that changed since the build.
"""

from __future__ import annotations

import ast
import hashlib
import inspect
import json
import re
import types
from pathlib import Path

MAX_INCLUDES = 32               # files of one program, nested ones counted
MAX_DEPTH = 6                   # files that include files
MAX_CHARACTERS = 150000         # of one file, as of a program
NEW_NAMES = ('name', 'name_in', 'name_out')
PROGRAM_FILE_NAMES = re.compile(r"""['"]([^'"\n]{1,400}\.py)['"]""")
# Words of the constructors' arguments: a component of an included file with one of these names is reached by its object.
WORDS = frozenset(('Front Top Right X Y Z -X -Y -Z all union difference intersection new cut join blind mid_plane through_all '
                   'up_to_next up_to_body up_to_face offset_from_face outward inward line arc spline circle plane model '
                   'round v60 v rect cosmetic left right smooth linear none tree normal mm deg inner outer min max axis side '
                   'planar_loop between faces_between corners auto').split())


def _refuse(code, message, **details):
    from .shape_program import ProgramError
    raise ProgramError(code, message, **details)


class ProgramText(str):
    """The text of a shape program that knows where its included files are: the folder of its own file, and the files the
    part keeps (known: [{path, file, folder, sha256, text}] of its record)."""
    folder = None
    known = ()
    built = False           # the program of a part as it was built: the kept texts, not the files as they are now

    def __new__(cls, text, folder=None, known=(), built=False):
        made = super().__new__(cls, text)
        made.folder = str(folder) if folder else None
        made.known = tuple(known or ())
        made.built = bool(built)
        return made


def like(text, *sources):
    """text with the folder and the kept files of the first sources that have them."""
    if not isinstance(text, str):
        return text
    folder = next((s.folder for s in (text, *sources) if getattr(s, 'folder', None)), None)
    keeper = next((s for s in (text, *sources) if getattr(s, 'known', None)), None)
    known, built = (keeper.known, keeper.built) if keeper is not None else ((), False)
    return ProgramText(text, folder, known, built) if folder or known else text


def of_record(record, built=False):
    """The program text of a part record, with the files it was built from; built: it runs with their texts as they were,
    so the draft is the draft of the part that stands there."""
    source = record.get('source')
    known = (record.get('program') or {}).get('includes') if isinstance(record.get('program'), dict) else None
    return ProgramText(source, known=known, built=built) if known and isinstance(source, str) else source


def _read(path, what):
    try:
        if path.stat().st_size > 4 * MAX_CHARACTERS:
            _refuse('PROGRAM_LIMIT', f'{what}: {path} is larger than {MAX_CHARACTERS} characters', path=str(path))
        text = path.read_text(encoding='utf-8-sig')
    except UnicodeDecodeError:
        _refuse('INVALID_ENCODING', f'{what}: {path} is no UTF-8 text', path=str(path))
    if len(text) > MAX_CHARACTERS:
        _refuse('PROGRAM_LIMIT', f'{what}: {path} is larger than {MAX_CHARACTERS} characters', path=str(path))
    return text


def find(path, folder=None, known=(), built=False):
    """{path, file, folder?, sha256, text, kept?} of an included file: path is absolute or relative to folder (the folder of
    the program file). A file that is gone is answered with the text the part keeps (kept: True)."""
    if not isinstance(path, str) or not path.strip():
        _refuse('INVALID_INCLUDE', 'model.include takes the path of a program file')
    stored = next((item for item in known or () if item.get('path') == path and
                   (not folder or not item.get('folder') or Path(item['folder']) == Path(folder))), None) or \
        next((item for item in known or () if item.get('path') == path), None)
    if built and stored and isinstance(stored.get('text'), str):
        return {key: stored[key] for key in ('path', 'folder', 'file', 'sha256', 'text') if key in stored}
    base = folder or (stored or {}).get('folder') or next((item['folder'] for item in known or () if item.get('folder')), None)
    target = Path(path)
    if not target.is_absolute():
        if not base:
            _refuse('INCLUDE_PATH', f'{path}: a relative path is taken from the folder of the program file: pass the program '
                    'with code_path, or give an absolute path', path=path)
        target = Path(base) / path
    if not target.is_file() and stored and stored.get('file') and Path(stored['file']).is_file():
        target = Path(stored['file'])                 # the program was written elsewhere; the file is where it was
        base = stored.get('folder') or base
    found = {'path': path, **({'folder': str(base)} if base and not Path(path).is_absolute() else {})}
    if target.is_file():
        text = _read(target, f'model.include({path!r})')
        return {**found, 'file': str(target.resolve()), 'sha256': digest(text), 'text': text}
    if stored and isinstance(stored.get('text'), str):
        return {**found, 'file': stored.get('file') or str(target), 'sha256': digest(stored['text']),
                'text': stored['text'], 'kept': True}
    _refuse('INCLUDE_NOT_FOUND', f'model.include: {target} does not exist', path=path, file=str(target))


def digest(text):
    return hashlib.sha256(text.replace('\r\n', '\n').replace('\r', '\n').encode('utf-8')).hexdigest()


def include_calls(tree):
    """(call, path or None when it is not written as plain text) of every .include(...) of a program."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'include':
            first = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == 'path'), None)
            yield node, first.value if isinstance(first, ast.Constant) and isinstance(first.value, str) else None


def fingerprint(code):
    """sha256 of what a program text builds from: the text itself, and every file it includes. A text without includes
    keeps the hash of the text alone."""
    own = hashlib.sha256(code.encode('utf-8')).hexdigest()
    if '.include(' not in code:
        return own
    parts, seen = [own], set()

    def walk(text, folder, known, depth):
        try:
            paths = [path for _, path in include_calls(ast.parse(text)) if path]
        except SyntaxError:
            return
        for path in paths:
            try:
                item = find(path, folder, known, getattr(code, 'built', False))
            except Exception:
                parts.append(path + ' missing')
                continue
            parts.append(item['sha256'])
            if item['file'] not in seen and depth < MAX_DEPTH:
                seen.add(item['file'])
                walk(item['text'], str(Path(item['file']).parent), known, depth + 1)
    walk(code, getattr(code, 'folder', None), getattr(code, 'known', ()), 1)
    return hashlib.sha256('\n'.join(parts).encode('utf-8')).hexdigest()


class Included:
    """What model.include answers: the names the file defines (functions, components, numbers) as attributes."""

    def __init__(self, path, names):
        self.__dict__['_path'], self.__dict__['_names'] = path, names

    def __getattr__(self, name):
        names = self.__dict__['_names']
        if name in names:
            return names[name]
        _refuse('INCLUDE_NAME', f"{self.__dict__['_path']} defines no {name}; it has: " + (', '.join(sorted(names)[:40]) or
                                                                                      'nothing'), name=name)

    def __getitem__(self, name):
        return getattr(self, name)


class IncludedModel:
    """The model as an included file sees it: the names it gives get the prefix, the names it uses find its own components,
    and its parameters take the values of the include."""

    def __init__(self, model, prefix, folder, parameters):
        self.__dict__.update(_model=model, _prefix=prefix, _folder=folder, _given=dict(parameters or {}), _used=set())

    def _known(self, value):
        """value with the strings that name a component of this include turned into its full name."""
        if isinstance(value, str):
            full = self._prefix + value
            return full if self._prefix and value not in WORDS and full in self._model._names else value
        if type(value) in (list, tuple):
            return type(value)(self._known(item) for item in value)
        if type(value) is dict:
            return {key: self._known(item) for key, item in value.items()}
        return value

    def __getattr__(self, name):
        found = getattr(self._model, name)
        if name == 'include':
            return lambda path, prefix='', **options: include(self._model, path, self._prefix + prefix, folder=self._folder,
                                                              names=self._prefix, **options)
        if name == 'parameter':
            return self._parameter
        if not isinstance(found, (types.MethodType, types.FunctionType)):
            return found
        signature = inspect.signature(found)

        def call(*args, **kwargs):
            bound = signature.bind(*args, **kwargs)
            for key, value in bound.arguments.items():
                bound.arguments[key] = self._prefix + value if key in NEW_NAMES and isinstance(value, str) else \
                    self._known(value)
            return found(*bound.args, **bound.kwargs)
        return call

    def _parameter(self, name, value, *, unit='mm'):
        if name in self._given:
            from .shape_program import scalar
            self._used.add(name)
            return scalar(self._given[name])
        return self._model.parameter(self._prefix + name, value, unit=unit)


def include(model, path, prefix='', *, only=None, parameters=None, folder=None, names=''):
    """Run a shared program file inside the running program (ShapeProgram.include); names: the prefix of the including file."""
    from .shape_program import identifier
    run = model._run
    if run is None:
        _refuse('INVALID_INCLUDE', 'model.include works inside a program')
    if not isinstance(prefix, str):
        _refuse('INVALID_INCLUDE', "prefix is text, e.g. 'Hull_'")
    if prefix:
        identifier(prefix)
    if parameters is not None and not isinstance(parameters, dict):
        _refuse('INVALID_INCLUDE', 'parameters is {name: value} of the model.parameter calls of the file')
    code = run.code
    item = find(path, folder or getattr(code, 'folder', None), getattr(code, 'known', ()), getattr(code, 'built', False))
    if item['file'] in run.stack:
        _refuse('INCLUDE_LOOP', f'model.include: {path} includes itself' +
                (f" through {Path(run.stack[-1]).name}" if run.stack[-1] != item['file'] else ''), path=path)
    if len(run.stack) >= MAX_DEPTH or len(run.included) >= MAX_INCLUDES:
        _refuse('PROGRAM_LIMIT', f'at most {MAX_INCLUDES} included files, {MAX_DEPTH} deep', path=path)
    tree = run.check(item['text'], f'{run.file} {path}')
    seen = IncludedModel(model, prefix, str(Path(item['file']).parent), parameters)
    namespace = run.namespace(seen)
    before = set(namespace)
    first = len(model.nodes)
    run.stack.append(item['file'])
    try:
        exec(compile(tree, f'{run.file} {path}', 'exec'), namespace)
    finally:
        run.stack.pop()
    unknown = sorted(set(seen._given) - seen._used)
    if unknown:
        _refuse('UNKNOWN_PARAMETER', f'model.include: {path} declares no parameter ' + ', '.join(unknown), names=unknown)
    if not any(entry['file'] == item['file'] and entry['path'] == item['path'] for entry in run.included):
        run.included.append({key: item[key] for key in ('path', 'folder', 'file', 'sha256', 'text', 'kept') if key in item})
    if only is not None:
        keep_only(model, [seen._known(name) for name in (only if isinstance(only, (list, tuple)) else [only])], first)
    return Included(path, {key: value for key, value in namespace.items() if key not in before and not key.startswith('_')})


def keep_only(model, components, first=0):
    """Drop the components from program position first on that the named ones do not need. What a dropped component consumed
    is free again."""
    from .shape_folders import references
    from .shape_program import Component
    wanted = [item.name if isinstance(item, Component) else item for item in components]
    nodes = {node['id']: node for node in model.nodes}
    unknown = [name for name in wanted if name not in nodes]
    if unknown or not wanted:
        _refuse('UNKNOWN_COMPONENT', 'no such component: ' + ', '.join(map(str, unknown[:8])) if unknown else
                'name at least one component to keep', components=unknown[:8])
    everything = set(nodes)
    needed, pending = set(), list(wanted)
    while pending:
        name = pending.pop()
        if name not in needed:
            needed.add(name)
            pending.extend(references(nodes[name]['geometry'], everything) - needed)
    dropped = {node['id'] for node in model.nodes[first:]} - needed
    model.nodes[:] = [node for node in model.nodes if node['id'] not in dropped]
    model._names -= dropped
    for table in (model._kinds, model._outputs, model.lines, model.folder_placed, model._half_spaces):
        for name in dropped:
            table.pop(name, None)
    for entry in model._half_spaces.values():
        if isinstance(entry, dict) and entry.get('target') in dropped:
            entry['target'] = None                 # sized by what the kept components cut with it
    for name, consumer in list(model._consumed.items()):
        if name in dropped or consumer in dropped:
            del model._consumed[name]
    model.recipes[:] = [item for item in model.recipes if not dropped & ({item.get('name'), item.get('result')} |
                                                                         set(item.get('nodes') or []))]
    model.appearances[:] = [rule for rule in model.appearances if rule['component'] not in dropped]
    model.accepted_warnings[:] = [item for item in model.accepted_warnings if item.get('component') not in dropped]
    model.folder_lists[:] = [(path, [name for name in names if name not in dropped], line)
                             for path, names, line in model.folder_lists]
    rules = model.print_rules
    for name in dropped:
        rules['settings'].pop(name, None)
    for key in ('groups', 'options'):
        rules[key] = [item for item in rules[key] if not dropped & set(item['components'])]
    return sorted(dropped)


def warnings(program):
    """INCLUDE_KEPT: an included file is gone; the part is built from the text its record keeps."""
    return [{'code': 'INCLUDE_KEPT', 'path': item['path'], 'file': item['file'],
             'message': f"{item['file']} is gone: the program was run with the text the part keeps of it. Put the file back "
                        'or change the path in model.include'}
            for item in program.get('includes') or [] if item.get('kept')]


def told(program):
    """The compiled program as an answer shows it: its included files by path and hash, not with their texts."""
    if not program.get('includes'):
        return program
    return {**program, 'includes': [{**{key: value for key, value in item.items() if key != 'text'},
                                     'characters': len(item.get('text') or '')} for item in program['includes']]}


def same_source(first, second):
    """Whether two part records hold one program: the same text and the same texts of the included files."""
    def content(record):
        program = record.get('program')
        includes = (program.get('includes') if isinstance(program, dict) else None) or []
        return record.get('source'), [(item.get('path'), item.get('sha256')) for item in includes]
    return content(first) == content(second)


def request_files(arguments):
    """{'files_sha256'}: what the program files a request runs with hold now, for the identity of the request; {} when it
    names none. A request says model.include('common/skin.py') or asm.part_from_program('body', 'body.py', ...): the same
    words after a change of that file are another request, not a repeat that is answered from its receipt."""
    named, folder, texts = set(), None, []
    path = arguments.get('code_path')
    if isinstance(path, str) and Path(path).is_absolute():
        folder = Path(path).parent
        try:
            texts.append(_read(Path(path), 'code_path'))
        except Exception:
            return {}                           # the call itself names the problem
    elif isinstance(arguments.get('code'), str):
        texts.append(arguments['code'])
    texts += [item['new'] for item in arguments.get('patch') or () if isinstance(item, dict) and
              isinstance(item.get('new'), str)]
    folders = [folder] if folder else []
    for argument in ('document_path', 'output_path'):
        document = arguments.get(argument)
        if not isinstance(document, str) or not Path(document).is_absolute():
            continue
        folders.append(Path(document).parent)
        try:
            program = json.loads(Path(document).with_suffix('.shape.json').read_text(encoding='utf-8')).get('program') or {}
        except (OSError, ValueError):
            continue
        for item in program.get('includes') or []:
            named.add(item.get('file'))
            folders.append(Path(item.get('folder') or folders[-1]))
        named.update(part.get('source_path') for part in program.get('parts') or [])
    for text in texts:
        for name in PROGRAM_FILE_NAMES.findall(text):
            named.update(str(base / name.replace('\\\\', '\\')) for base in folders or [Path()])
    found = {}
    for name in named:
        try:
            file = Path(name).resolve()
            if file.is_file():
                found[str(file).casefold()] = fingerprint(ProgramText(_read(file, 'program file'), folder=file.parent))
        except Exception:
            continue
    return {'files_sha256': hashlib.sha256(json.dumps(sorted(found.items())).encode()).hexdigest()} if found else {}


def changed_includes(record):
    """[{path, file, change: 'changed' | 'missing'}] of the included files of a part that differ from its build."""
    found = []
    for item in ((record or {}).get('program') or {}).get('includes') or []:
        try:
            same = digest(_read(Path(item['file']), 'include')) == item['sha256']
            change = None if same else 'changed'
        except Exception:
            change = 'missing'
        if change:
            found.append({'path': item['path'], 'file': item['file'], 'change': change})
    return found
