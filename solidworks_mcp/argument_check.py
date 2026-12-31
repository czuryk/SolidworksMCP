"""One check of tool arguments for every tool: unknown keys are refused, a few aliases renamed.

The shape tools have strict schemas, but the older and expert tools declare loose ones and their handlers read only the
keys they know: save_document(path=...) dropped the path and saved the active file in place instead of saving it as a
copy. Every call is now checked against the declared properties of its full schema, nested expert_tools arguments
included. Aliases are renamed only when the declared name is in the schema and the alias is not; the answer lists them
under data.normalized.
"""

from __future__ import annotations

import contextvars
import difflib

# alias -> declared names it may stand for, in order of preference.
GENERIC_SYNONYMS = {
    'path': ('filepath', 'document_path'),
    'file_path': ('filepath', 'document_path'),
    'file': ('filepath',),
    'filename': ('filepath',),
    'part_path': ('document_path',),
    'filepath': ('document_path',),             # open_document and save_document take filepath
    'revision': ('expected_revision',),
}
# Names other tools use for what this tool takes under another name (suggested, never renamed: the shapes differ):
# probe_reference and compare_mesh take a zone box and an axis direction, probe_model a frame and a box in it.
CROSS_TOOL_NAMES = {'probe_model': {'zone': ('box', 'frame'), 'direction': ('frame',), 'sections': ('plane',)},
                    # asm.check.<name> of an assembly program
                    'inspect_model': {name: ('checks',) for name in ('access', 'clearance', 'free_map', 'passage', 'path',
                                                                     'poses', 'seating')}}
# Per-tool aliases: the wrapper of the expert catalog.
TOOL_SYNONYMS = {
    'expert_tools': {'tool': 'name', 'tool_name': 'name', 'args': 'arguments', 'params': 'arguments'},
    # Path of execute_python is its script, not the part (it became document_path).
    # 'script' stays unknown: it may hold code as well as a path.
    'execute_python': {'path': 'script_path', 'file': 'script_path'},
    # source_path of get_model_context writes the program, code_path reads it.
    **{tool: {'source_path': 'code_path', 'program_path': 'code_path'}
       for tool in ('execute_model_code', 'compare_reference', 'probe_model')},
}

# Renamed aliases of the current call, shown in its answer (data.normalized).
ARGUMENT_NOTES = contextvars.ContextVar('solidworks_mcp_argument_notes', default=None)


class ArgumentError(ValueError):
    """An argument problem with structured details (unknown, allowed, did_you_mean)."""

    def __init__(self, message, **details):
        super().__init__(message)
        self.details = details


def declared(schema):
    return set(((schema or {}).get('properties') or {}))


def normalize(name, schema, arguments):
    """(arguments with aliases renamed, {alias: declared name})."""
    known = declared(schema)
    fixed = dict(arguments or {})
    renamed = {}
    aliases = {alias: (target,) for alias, target in TOOL_SYNONYMS.get(name, {}).items()}
    for alias, targets in GENERIC_SYNONYMS.items():
        aliases.setdefault(alias, targets)
    for alias, targets in aliases.items():
        if alias not in fixed or alias in known:
            continue
        # The first declared name only: path with filepath given must not turn into document_path.
        target = next((t for t in targets if t in known), None)
        if target is not None and target not in fixed:
            fixed[target] = fixed.pop(alias)
            renamed[alias] = target
    return fixed, renamed


def unknown_arguments(schema, arguments):
    return sorted(set(arguments or {}) - declared(schema))


def describe_unknown(tool, schema, unknown, where=None):
    """Message and details of an unknown-argument refusal."""
    allowed = sorted(declared(schema))
    suggestions = {}
    for key in unknown:
        # A name another tool uses for the same idea comes first; after it only names that read almost the same.
        known = [name for name in CROSS_TOOL_NAMES.get(tool, {}).get(key, ()) if name in allowed]
        close = difflib.get_close_matches(key, allowed, n=3, cutoff=.7 if known else .6)
        suggestions[key] = list(dict.fromkeys(known + close))
    suggestions = {key: found for key, found in suggestions.items() if found}
    label = f'{where} of {tool}' if where else tool
    message = f"Unknown argument{'s' if len(unknown) > 1 else ''} for {label}: {', '.join(unknown)}"
    if suggestions:
        message += '; did you mean ' + ', '.join(f'{key} -> {found[0]}' for key, found in suggestions.items())
    details = {'unknown': unknown, 'allowed': allowed, 'parameter': (f'{where}.' if where else '') + unknown[0]}
    if suggestions:
        details['did_you_mean'] = suggestions
    else:
        details['hint'] = 'expert_tools(action="describe", name=...) or the tool schema lists the arguments'
    return message, details


def check(name, schema, arguments, where=None):
    """Normalized arguments, or ArgumentError naming the unknown keys; notes the renamed aliases."""
    fixed, renamed = normalize(name, schema, arguments)
    unknown = unknown_arguments(schema, fixed)
    if unknown:
        message, details = describe_unknown(name, schema, unknown, where)
        raise ArgumentError(message, **details)
    if renamed:
        note({(f'{where}.' if where else '') + alias: target for alias, target in renamed.items()})
    return fixed


def note(renamed):
    current = ARGUMENT_NOTES.get() or {}
    ARGUMENT_NOTES.set({**current, **renamed})


def notes():
    return ARGUMENT_NOTES.get() or None
