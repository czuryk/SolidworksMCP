"""Offsets of a closed outline in its plane with mitred corners: the clearance pocket of create_multibody_insert and
the insert and pocket outlines of insert_and_pocket share this one worker.

GEOS (shapely) is the robust choice for offsets of concave polygons, but its DLL can deadlock when it is first loaded
after SOLIDWORKS COM: the polygon goes to an isolated Python process with no COM state, never into this one.
"""

from __future__ import annotations

import json
import subprocess
import sys

WORKER = r"""
import json
import sys
from shapely.geometry import Polygon

payload = json.loads(sys.stdin.read())
polygon = Polygon(payload["points"])
if not polygon.is_valid or polygon.area <= 0:
    raise ValueError("Insert profile is not a valid polygon")
shape, rings = polygon, []
for distance in payload["steps"]:
    if distance:
        shape = shape.buffer(float(distance), join_style=2, mitre_limit=float(payload["mitre_limit"]))
    if shape.geom_type != "Polygon" or shape.is_empty:
        raise ValueError("Clearance offset produced multiple regions")
    rings.append({"coordinates": list(shape.exterior.coords), "area": float(shape.area)})
print(json.dumps({"rings": rings}))
"""
TIMEOUT_SEC = 20
MITRE_LIMIT = 5.0          # shapely's default: create_multibody_insert has always offset with it


def offset_rings(points, steps, mitre_limit=MITRE_LIMIT, timeout=TIMEOUT_SEC):
    """[{coordinates, area}] of a closed 2D polygon after each step: steps are buffer distances applied in turn
    (negative shrinks, 0 keeps the shape), corners mitred. coordinates close the ring (the last point repeats the
    first). Raises ValueError with the worker's message (an invalid polygon, several regions, a timeout)."""
    creation_flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    try:
        completed = subprocess.run(
            [sys.executable, '-I', '-c', WORKER],
            input=json.dumps({'points': [[float(v) for v in point[:2]] for point in points],
                              'steps': [float(step) for step in steps], 'mitre_limit': float(mitre_limit)}),
            capture_output=True, text=True, timeout=timeout, check=False, creationflags=creation_flags)
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f'Clearance offset worker exceeded {timeout} seconds') from exc
    if completed.returncode != 0:
        error = (completed.stderr or completed.stdout or 'unknown isolated geometry error').strip()
        raise ValueError(f'Clearance offset worker failed: {error[-500:]}')
    try:
        rings = json.loads(completed.stdout)['rings']
    except Exception as exc:
        raise ValueError('Clearance offset worker returned invalid JSON') from exc
    for ring in rings:
        if len(ring['coordinates']) < 4:
            raise ValueError('Clearance offset returned a degenerate polygon')
    return rings
