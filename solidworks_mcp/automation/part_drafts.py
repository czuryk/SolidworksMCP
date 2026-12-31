"""Drafts of the parts of an assembly kept on disk; COM-free.

An analyze of an assembly took 24 to 144 s and the one right after it 3 s: the drafts of its parts lived in the memory
of one server process, 64 of them. Here the box, the ports and planes and the mesh of a part draft stay in
%LOCALAPPDATA%\\SolidworksMCP\\part-drafts, by the text of its program, its parameters and the drafting code, so a new
process reads what an earlier one computed. create and edit keep the draft of the part they built. A file that cannot be
read is no draft; the oldest ones go above SOLIDWORKS_MCP_PART_DRAFTS_MB (1024).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

LIMIT_VARIABLE = 'SOLIDWORKS_MCP_PART_DRAFTS_MB'
LIMIT_MB = 1024.
FORMAT = 1
# The modules a draft goes through beside every shape_*.py: another text of one of them is another draft. A test follows
# the imports and names a module that is missing here.
CODE = ('build_refusals', 'cache_budget', 'channels', 'curved_mesh', 'facet_error', 'facet_winding', 'mesh_compare',
        'mesh_faces', 'mesh_features', 'mesh_gap', 'mesh_numbers', 'model_probe', 'plane_reach', 'print_measures',
        'program_hints', 'program_include', 'program_limits', 'projected_outline', 'reference_probe', 'reference_set',
        'sheet_cuts', 'surface_points', 'triangle_boxes', 'union_contacts')
WORTH_SEC = .05             # a draft made faster than this is made again instead of read
# A solid read back from its mesh is cleaned of its slivers: a hull part of 145 336 facets came back 2.7e-6 smaller.
# With a limit of 1e-6 its draft was refused every time and made again in 20 s.
SAME_VOLUME = 2e-5
_code_key = None


def folder():
    return Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'SolidworksMCP' / 'part-drafts'


def code_files():
    """The files of the drafting code."""
    root = Path(__file__).resolve().parents[1]
    return sorted(root.glob('shape_*.py')) + [root / f'{name}.py' for name in CODE]


def code_key():
    """Hash of the drafting code of this process, read once; '' when a file of it is another one since the process
    started: it drafts with the code it loaded, and the next process with the new one."""
    global _code_key
    from ..build_info import BASELINE
    files = code_files()
    try:
        if any(BASELINE.get(path.name) != (stat.st_mtime_ns, stat.st_size) for path in files for stat in [path.stat()]):
            return ''
        if _code_key is None:
            digest = hashlib.sha256(str(FORMAT).encode())
            for path in files:
                digest.update(path.name.encode() + path.read_bytes())
            _code_key = digest.hexdigest()
    except OSError:
        return ''
    return _code_key


def in_use():
    """Whether drafts are kept and read here: a limit above zero and a code that can be named."""
    return bool(limit_bytes() and code_key())


def draft_file(source, overrides, light=False):
    """The file of a draft; light: the one without its solid (assembly_program.boxes_only)."""
    from ..program_include import fingerprint
    text = json.dumps([fingerprint(source), overrides or {}, code_key()],
                      sort_keys=True)
    return folder() / (hashlib.sha256(text.encode('utf-8')).hexdigest()[:32] + ('.box' if light else '') + '.npz')


def load(source, overrides, light=False):
    """The kept draft {'box', 'entities', 'solid', 'solids', 'program_hash', 'estimated'}, or None. light: its box and
    entities are enough: from the full draft when there is one (exact), else from the one without a solid."""
    if not in_use():
        return None
    found = _read(draft_file(source, overrides), not light)
    return found if found is not None or not light else _read(draft_file(source, overrides, True), False)


def _read(path, with_solid):
    try:
        if not path.is_file():
            return None
        with open(path, 'rb') as stream, np.load(stream, allow_pickle=False) as kept:
            facts = json.loads(str(kept['facts']))
            solid = None
            if facts.pop('has_solid') and with_solid:
                from manifold3d import Manifold, Mesh64
                solid = Manifold(Mesh64(vert_properties=kept['vertices'], tri_verts=kept['triangles'].astype(np.uint64),
                                        merge_from_vert=kept['merge_from'].astype(np.uint64),
                                        merge_to_vert=kept['merge_to'].astype(np.uint64)))
                if solid.is_empty() or abs(solid.volume() - facts['volume']) > SAME_VOLUME * max(1., abs(facts['volume'])):
                    raise ValueError('the kept mesh is another solid')
            facts.pop('volume', None)
        os.utime(path)                  # the oldest by use go first
    except Exception as exc:
        logger.info('Part draft %s is not used: %s', path.name, exc)
        return None
    entities = {(kind, name): value for kind, name, value in facts.pop('entities')}
    return {**facts, 'entities': entities, 'solid': solid}


def keep(source, overrides, draft, light=False):
    """Write a draft; the file, or None when it cannot be kept (never an error)."""
    if not in_use():
        return None
    path = draft_file(source, overrides, light)
    temporary = path.with_name(f'{path.stem}.{os.getpid()}.tmp.npz')
    try:
        solid = draft.get('solid')
        facts = {key: draft.get(key) for key in ('box', 'solids', 'program_hash', 'estimated')}
        facts.update({'empty': True} if draft.get('empty') else {})
        facts['entities'] = [[kind, name, value] for (kind, name), value in (draft.get('entities') or {}).items()]
        facts['has_solid'] = solid is not None
        arrays = {}
        if solid is not None:
            mesh = solid.to_mesh64()
            facts['volume'] = float(solid.volume())
            arrays = {'vertices': np.asarray(mesh.vert_properties, np.float64)[:, :3],
                      'triangles': np.asarray(mesh.tri_verts, np.uint32),
                      'merge_from': np.asarray(mesh.merge_from_vert, np.uint32),
                      'merge_to': np.asarray(mesh.merge_to_vert, np.uint32)}
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez(temporary, facts=np.array(json.dumps(facts, default=float)), **arrays)
        os.replace(temporary, path)
    except Exception as exc:
        logger.info('Part draft %s is not kept: %s', path.name, exc)
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    trim()
    return path


def keep_built(source, program, drafted):
    """Keep the draft an edit or a create of a part has made anyway: an assembly analyzed next finds it."""
    from .assembly_program import draft_facts
    meta = getattr(drafted, 'meta', None) or {}
    if not limit_bytes() or not drafted or meta.get('timed_out') or not source:
        return None
    try:
        values = {name: item['value'] for name, item in (program.get('parameters') or {}).items()
                  if isinstance(item, dict) and 'value' in item}
        facts = draft_facts(program, drafted)
        solid = facts['solid']
        if solid is None or solid.num_tri() < 20_000:
            return None                 # drafted again in a moment
        return keep(source, values, facts)
    except Exception as exc:
        logger.info('The draft of the part is not kept: %s', exc)
        return None


def limit_bytes():
    """SOLIDWORKS_MCP_PART_DRAFTS_MB in bytes; 0 keeps and reads nothing."""
    try:
        value = float(os.environ.get(LIMIT_VARIABLE, '') or LIMIT_MB)
    except ValueError:
        value = LIMIT_MB
    return max(0., value) * 2**20


def trim():
    """Delete the drafts used longest ago above the limit; how many."""
    limit, files, removed = limit_bytes(), [], 0
    try:
        for path in folder().glob('*.npz'):
            stat = path.stat()
            # What a killed process left half written.
            files.append((0. if path.name.endswith('.tmp.npz') and time.time() - stat.st_mtime > 3600 else
                          stat.st_mtime, stat.st_size, path))
    except OSError:
        return 0
    total = sum(size for _, size, _ in files)
    for used, size, path in sorted(files, key=lambda item: item[0]):
        if total <= limit and used:
            break
        try:
            path.unlink()
            total -= size
            removed += 1
        except OSError:
            pass                        # another process reads it
    return removed
