"""The record a part carries in its custom properties: compact form, both ways, and its size before the build; COM-free.

The record of a large part (program, source, native map) filled 99.2 % of the 256
kB it may take, the limit was checked after the whole build (585 s lost), and no answer told how full it was. Version 3
stores the same record smaller: the evaluated nodes repeat the numbers of the source graph and are written again on
reading, literals are short, and LZMA replaces deflate. The checksum is the one of the full record, so a round trip is
proven byte by byte. Version 2 stays readable.
"""

from __future__ import annotations

import base64
import hashlib
import json
import lzma
import zlib

VERSION = 3
CHUNK_CHARS = 1000           # characters of one custom property
MAX_CHUNKS = 1024            # version 2 stopped at 256
NEARLY_FULL = .85
LITERAL = '='                # {'op': 'literal', 'args': [5.0]} is stored as {'=': 5.0}
# In the .shape.json beside a part, not in the part; part_color: what a create with replace=true gives the new part.
SIDECAR_KEYS = ('native_file_sha256', 'warning_ids', 'observed', 'part_color')


def dumps(value):
    return json.dumps(value, separators=(',', ':'), ensure_ascii=True)


def _short(value):
    if isinstance(value, dict):
        if len(value) == 2 and value.get('op') == 'literal' and list(value) == ['op', 'args'] and \
                isinstance(value['args'], list) and len(value['args']) == 1 and \
                not isinstance(value['args'][0], (dict, list)):
            return {LITERAL: value['args'][0]}
        return {key: _short(item) for key, item in value.items()}
    return [_short(item) for item in value] if isinstance(value, list) else value


def _long(value):
    if isinstance(value, dict):
        if len(value) == 1 and LITERAL in value:
            return {'op': 'literal', 'args': [value[LITERAL]]}
        return {key: _long(item) for key, item in value.items()}
    return [_long(item) for item in value] if isinstance(value, list) else value


def _evaluated(value):
    """A source node with its literals as numbers: the evaluated node wherever no parameter or expression is used."""
    if isinstance(value, dict):
        if len(value) == 2 and value.get('op') == 'literal' and 'args' in value:
            return value['args'][0]
        return {key: _evaluated(item) for key, item in value.items()}
    return [_evaluated(item) for item in value] if isinstance(value, list) else value


def pack(record):
    """The record without what the source graph of its program already says; unpack gives it back."""
    program = record.get('program') if isinstance(record, dict) else None
    graph = (program or {}).get('source_graph')
    if not isinstance(graph, dict) or not isinstance(graph.get('nodes'), list):
        return record
    source = {node['id']: node for node in graph['nodes']}
    nodes = [node['id'] if node.get('id') in source and dumps(_evaluated(source[node['id']])) == dumps(node) else node
             for node in program.get('nodes') or []]
    return {**record, 'program': {**program, 'nodes': nodes, 'source_graph': _short(graph)}}


def unpack(record):
    program = record.get('program') if isinstance(record, dict) else None
    graph = (program or {}).get('source_graph')
    if not isinstance(graph, dict) or not isinstance(graph.get('nodes'), list):
        return record
    graph = _long(graph)
    source = {node['id']: node for node in graph['nodes']}
    program['nodes'] = [_evaluated(source[node]) if isinstance(node, str) else node for node in program['nodes']]
    program['source_graph'] = graph
    return record


def encode(record):
    """(text for the properties, sha256 of the full record, the full record as JSON bytes)."""
    raw = dumps(record).encode()
    text = base64.b64encode(lzma.compress(dumps(pack(record)).encode(), preset=6)).decode()
    return text, hashlib.sha256(raw).hexdigest(), raw


def decode(text, version, checksum):
    """The JSON bytes of the full record, checked against its checksum."""
    data = base64.b64decode(text)
    if version == 2:
        raw = zlib.decompress(data)
    elif version == VERSION:
        raw = dumps(unpack(json.loads(lzma.decompress(data)))).encode()
    else:
        raise ValueError('Unsupported native record')
    if hashlib.sha256(raw).hexdigest() != checksum:
        raise ValueError('Checksum mismatch')
    return raw


def usage(characters):
    """{'used', 'limit', 'share'} of a record of so many characters."""
    limit = CHUNK_CHARS * MAX_CHUNKS
    return {'used': int(characters), 'limit': limit, 'share': round(characters / limit, 3)}


# What the native map adds to the record in characters: per curve of a sketch or path, per component and once per part.
# Fitted to the records of 214 real parts (27.12.2026): half of them come out within 5 %, the large ones within 7 %, a
# part of a few components with many curves up to 27 % off.
# A side drawn as a plain line keeps no persistent id (plain_outlines, 30.12.2026).
PER_CURVE, PER_LINE, PER_NODE, PER_PART = 18.5, 10., 75.7, 1220.
REFUSE_SHARE = 1.15          # ... so only an estimate this far over the limit stops a build


def planned(program):
    """The native recipes of a program, its parameters under the names a new part gives them."""
    from .shape_equations import plan_recipes
    return plan_recipes(program, {name: f'D{i + 1}@ShapeParameters'
                                  for i, name in enumerate(program.get('parameters') or {})})


def native_counts(program, specs=None):
    """(nodes, curves) of a compiled program: what the size of its native map depends on."""
    curves = 0
    if specs is None:
        try:
            specs = planned(program)
        except Exception:
            specs = []
    for spec in specs:
        curves += sum(len(sketch.get('curves') or []) for sketch in spec.get('sketches') or [])
    return len(program.get('nodes') or []), curves


def plain_sides(specs):
    """How many of the planned curves are drawn as plain lines."""
    from .plain_outlines import planned as outline
    return sum(len(sketch['curves']) for spec in specs for sketch in spec.get('sketches') or []
               if sketch.get('curves') and outline(sketch))


def estimate(program, source='', specs=None):
    """About how many characters the record of a program will take, before anything is built."""
    from .shape_equations import topology
    if specs is None:
        specs = planned(program)
    nodes, curves = native_counts(program, specs)
    lines = plain_sides(specs)
    known = {'schema_version': 1, 'program': program, 'source': source, 'native': {'recipe_topology': topology(specs)}}
    return int(len(encode(known)[0]) + PER_PART + PER_NODE * nodes + PER_CURVE * (curves - lines) + PER_LINE * lines)


def forecast(program, source='', specs=None, before=None):
    """{'used', 'limit', 'share', 'estimated': True} of a program that is not built yet. before: the record of the part
    an edit starts from; its real size against its estimate corrects the new one."""
    used = estimate(program, source, specs)
    if before is not None:
        try:
            known = {key: value for key, value in before.items() if key not in SIDECAR_KEYS}
            used = used * len(encode(known)[0]) / estimate(before['program'], before.get('source') or '')
        except Exception:                    # an older record this release cannot plan: the plain estimate stands
            pass
    return {**usage(used), 'estimated': True}


def nearly_full(use):
    """RECORD_NEARLY_FULL for a record that fills most of its room, None otherwise."""
    if not use or use['share'] < NEARLY_FULL:
        return None
    return {'code': 'RECORD_NEARLY_FULL', **use,
            'action': f"the record of this part (program, source, native map) takes {use['share']:.0%} of the "
                      f"{use['limit'] // 1000} thousand characters a part keeps it in: a larger program fails with "
                      'RECORD_LIMIT. Split the part, or draw repeated geometry with one component (pattern, one outline '
                      'of many contours)'}


def refuse_oversized(program, source='', specs=None, before=None):
    """RECORD_LIMIT before the first native feature when the record cannot fit; answers the forecast."""
    use = forecast(program, source, specs, before)
    if use['share'] > REFUSE_SHARE:
        from .shape_program import ProgramError
        error = ProgramError('RECORD_LIMIT', f"The record of this part would take about {use['used']} characters, the "
                             f"limit is {use['limit']}: nothing was built. Split the part or draw repeated geometry "
                             'with one component', **use)
        error.fix = 'code'
        raise error
    return use
