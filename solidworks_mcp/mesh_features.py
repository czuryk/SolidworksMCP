"""Shape features of triangle meshes beyond point distances; COM-free.

The eye judges a surface by its shading (normals), its creases and its profile lines. A
deviation below the distance tolerance can still turn a face by 15 degrees or move an edge
by a millimetre. This module measures those properties on any triangle soup (a reference
STL or the tessellation of the built bodies):

* oriented plane sections chained into polylines (the solid is on the left of each loop);
* creases of a polyline: where its tangent turns by more than min_turn_deg within a window,
  located at the half-turn point (the corner itself when sharp, the middle of a rounded edge);
* straight runs between creases with their slope;
* crease points of a whole mesh found by slicing it along X, Y and Z, and their matching
  between two meshes (shift in the section plane);
* connected regions of flagged samples (orientation, sub-tolerance offsets) and a coarse
  voxel field of deviations for run-to-run comparison.

Nothing here assumes a model size or a tessellation density: lengths follow detail_scale (the
size of the compared region) and normals are interpolated over the facets of a smooth surface
(corner_normals), so a 10 mm knob, a 2 m car, a fine scan and a coarse low-poly STL are read
the same way.
"""

from __future__ import annotations

import math

import numpy as np

AXES = ('X', 'Y', 'Z')
# In-plane coordinates of an axis section: the two other model axes in alphabetical order.
PLANE_AXES = {'X': (1, 2), 'Y': (0, 2), 'Z': (0, 1)}
AXIS_NAMES = 'xyz'


def triangle_normals(triangles):
    cross = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    length = np.linalg.norm(cross, axis=1)
    normals = np.divide(cross, length[:, None], out=np.zeros_like(cross), where=length[:, None] > 1e-15)
    return normals, length / 2


def crop_triangles(triangles, low, high, margin=0.):
    """Triangles whose box touches [low - margin, high + margin]."""
    low = np.asarray(low, float) - margin
    high = np.asarray(high, float) + margin
    tmin, tmax = triangles.min(axis=1), triangles.max(axis=1)
    keep = np.all((tmax >= low) & (tmin <= high), axis=1)
    return triangles[keep], np.flatnonzero(keep)


def detail_scale(extent_mm):
    """Length (mm) that sets the resolution of the shape checks in a region of this size.

    1 mm for regions of 40-160 mm, the size the defaults were chosen on, and proportional to
    the region outside that range: a 10 mm knob and a 2 m car keep the same relative detail.
    Section step, crease window, search radius and minimum finding areas are multiples of it.
    """
    extent = float(extent_mm)
    if not math.isfinite(extent) or extent <= 0:
        return 1.
    return max(extent / 160., min(1., extent / 40.))


def weld(triangles, tolerance=None):
    """Vertex ids (N, 3) of the triangle corners, merging corners closer than the tolerance."""
    flat = triangles.reshape(-1, 3)
    if tolerance is None:
        extent = float(np.ptp(flat, axis=0).max()) if len(flat) else 1.
        tolerance = max(extent * 1e-7, 1e-9)
    keys = np.round(flat / tolerance).astype(np.int64)
    _, ids = np.unique(keys, axis=0, return_inverse=True)
    return ids.reshape(-1, 3)


def corner_normals(triangles, limit_deg=15., max_fan=24, chunk=50000):
    """Normals at the three corners of every triangle (N, 3, 3).

    Each corner averages (by area) the faces around its vertex that turn less than limit_deg
    from its own face: the facets of a smooth surface share one normal there, while a crease
    sharper than limit_deg keeps a separate normal on each side. Interpolated over a triangle
    (interpolate_normals) these approximate the smooth surface a coarse STL was cut from.
    """
    normals, areas = triangle_normals(triangles)
    count = len(triangles)
    if not count:
        return np.zeros((0, 3, 3))
    corners = weld(triangles).reshape(-1)
    faces = np.repeat(np.arange(count), 3)
    order = np.argsort(corners, kind='stable')
    ordered = corners[order]
    starts = np.flatnonzero(np.r_[True, ordered[1:] != ordered[:-1]])
    sizes = np.diff(np.r_[starts, len(ordered)])
    group = np.repeat(np.arange(len(starts)), sizes)
    position = np.arange(len(ordered)) - starts[group]
    width = int(min(max_fan, sizes.max()))
    # Faces around every vertex, padded with -1; a rare wider fan keeps its first max_fan faces.
    fan = np.full((len(starts), width), -1, dtype=np.int64)
    kept = position < width
    fan[group[kept], position[kept]] = faces[order][kept]
    group_of_vertex = np.empty(int(corners.max()) + 1, dtype=np.int64)
    group_of_vertex[ordered[starts]] = np.arange(len(starts))
    cos_limit = math.cos(math.radians(limit_deg))
    result = np.empty((len(corners), 3))
    for begin in range(0, len(corners), chunk):
        part = slice(begin, begin + chunk)
        rows = fan[group_of_vertex[corners[part]]]
        valid = rows >= 0
        safe = np.where(valid, rows, 0)
        around = normals[safe]
        own = normals[faces[part]]
        use = valid & (np.einsum('kwi,ki->kw', around, own) >= cos_limit)
        summed = np.einsum('kw,kwi->ki', use * areas[safe], around)
        length = np.linalg.norm(summed, axis=1)
        result[part] = np.where(length[:, None] > 1e-15, summed / np.maximum(length, 1e-15)[:, None], own)
    return result.reshape(count, 3, 3)


def interpolate_normals(triangles, corners, owner, points):
    """Corner normals of each owner triangle interpolated at points (barycentric, clamped).

    A point off its triangle (the nearest point of another surface) is projected onto the
    triangle's plane and clamped to the triangle.
    """
    a, b, c = triangles[owner, 0], triangles[owner, 1], triangles[owner, 2]
    v0, v1, v2 = b - a, c - a, points - a
    d00, d01, d11 = (v0 * v0).sum(1), (v0 * v1).sum(1), (v1 * v1).sum(1)
    d20, d21 = (v2 * v0).sum(1), (v2 * v1).sum(1)
    denominator = d00 * d11 - d01 * d01
    good = np.abs(denominator) > 1e-30
    safe = np.where(good, denominator, 1.)
    v = np.where(good, (d11 * d20 - d01 * d21) / safe, 1 / 3)
    w = np.where(good, (d00 * d21 - d01 * d20) / safe, 1 / 3)
    weights = np.clip(np.column_stack([1 - v - w, v, w]), 0., None)
    weights /= np.maximum(weights.sum(axis=1, keepdims=True), 1e-12)
    normal = np.einsum('ki,kij->kj', weights, corners[owner])
    length = np.linalg.norm(normal, axis=1)
    facet, _ = triangle_normals(triangles[owner])
    return np.where(length[:, None] > 1e-12, normal / np.maximum(length, 1e-12)[:, None], facet)


# ---------------------------------------------------------------------------------------------
# Oriented sections
# ---------------------------------------------------------------------------------------------

def axis_section(triangles, axis, offset, normals=None, return_index=False):
    """Oriented 2D segments (S, 2, 2) where the plane axis = offset cuts the triangles (return_index: and the index of
    the triangle of every segment).

    Coordinates are the two other model axes (X: y, z; Y: x, z; Z: x, y). Each segment runs
    with the solid on its left when the triangle normals point outward, so chained loops of
    a closed solid run counter-clockwise around material and convex corners turn left.
    """
    index = AXES.index(axis)
    a, b = PLANE_AXES[axis]
    if normals is None:
        normals, _ = triangle_normals(triangles)
    side = triangles[:, :, index] - offset
    side = np.where(np.abs(side) < 1e-9, 1e-9, side)
    crossing = (side.min(axis=1) < 0) & (side.max(axis=1) > 0)
    if not crossing.any():
        return (np.zeros((0, 2, 2)), np.zeros(0, int)) if return_index else np.zeros((0, 2, 2))
    index_of = np.flatnonzero(crossing)
    tri, d, nrm = triangles[crossing], side[crossing], normals[crossing]
    points = []
    for i, j in ((0, 1), (1, 2), (2, 0)):
        cut = (d[:, i] < 0) != (d[:, j] < 0)
        t = np.where(cut, d[:, i] / np.where(cut, d[:, i] - d[:, j], 1), 0)
        points.append(np.where(cut[:, None], tri[:, i] + (tri[:, j] - tri[:, i]) * t[:, None], np.nan))
    stacked = np.stack(points, axis=1)                                   # (S, 3 edges, 3)
    valid = ~np.isnan(stacked[..., 0])
    ok = valid.sum(axis=1) >= 2
    stacked, valid, nrm, index_of = stacked[ok], valid[ok], nrm[ok], index_of[ok]
    # The first two valid edge points of every row.
    order = np.argsort(~valid, axis=1, kind='stable')[:, :2]
    rows = np.arange(len(stacked))[:, None]
    ends = stacked[rows, order][:, :, [a, b]]                            # (S, 2, 2)
    direction = ends[:, 1] - ends[:, 0]
    # Outward in-plane normal: the face normal without its axis component.
    outward = nrm[:, [a, b]]
    # Solid on the left: the outward normal is the direction turned clockwise, (dy, -dx).
    flip = (direction[:, 1] * outward[:, 0] - direction[:, 0] * outward[:, 1]) < 0
    ends[flip] = ends[flip][:, ::-1]
    length = np.linalg.norm(ends[:, 1] - ends[:, 0], axis=1)
    if return_index:
        return ends[length > 1e-9], index_of[length > 1e-9]
    return ends[length > 1e-9]


def chain_segments(segments, tolerance=1e-5):
    """Polylines from oriented segments: [(points (n, 2), closed)], longest first."""
    if not len(segments):
        return []
    scale = 1.0 / tolerance
    starts = np.round(segments[:, 0] * scale).astype(np.int64)
    ends = np.round(segments[:, 1] * scale).astype(np.int64)
    keys = {}
    for index, key in enumerate(map(tuple, starts)):
        keys.setdefault(key, []).append(index)
    used = np.zeros(len(segments), bool)
    # Segments that some other segment ends into are not loop starts of open chains.
    incoming = set(map(tuple, ends))
    order = sorted(range(len(segments)), key=lambda i: tuple(starts[i]) in incoming)
    result = []
    for first in order:
        if used[first]:
            continue
        used[first] = True
        chain = [segments[first, 0], segments[first, 1]]
        current = first
        closed = False
        while True:
            key = tuple(ends[current])
            candidates = [i for i in keys.get(key, ()) if not used[i]]
            if not candidates:
                closed = key == tuple(starts[first])
                break
            current = candidates[0]
            used[current] = True
            chain.append(segments[current, 1])
        points = np.asarray(chain)
        if closed:
            points = points[:-1]
        if len(points) >= 2:
            result.append((points, closed))
    result.sort(key=lambda item: -polyline_length(*item))
    return result


# The union of the bodies of a section is closed by this much (mm) to join faces that coincide up to rounding: an inlay
# flush in its pocket, two bodies sharing a face tessellated apart.
UNION_EPS_MM = 1e-4


def section_loops(triangles, axis, offset, normals=None, bodies=None):
    """[(points (n, 2), closed)] of one section, longest first, as chain_segments gives them.

    With bodies (a label per triangle), a section across two or more bodies whose loops all close is the outline of
    their union: where bodies touch (a turret on its base, an inlay flush in its pocket) it is the outer skin a
    reference mesh shows, not the contour of each body. compare_mesh read every such contact as a missing and an extra
    crease (6.46.0rc64: 12 false findings on a model equal to its reference)."""
    if bodies is None:
        return chain_segments(axis_section(triangles, axis, offset, normals))
    segments, index = axis_section(triangles, axis, offset, normals, return_index=True)
    labels = np.asarray(bodies)[index]
    present = np.unique(labels)
    if len(present) < 2:
        return chain_segments(segments)
    per_body = {}
    for label in present:
        loops = chain_segments(segments[labels == label])
        if not loops or not all(closed for _, closed in loops):
            return chain_segments(segments)
        per_body[label] = [points for points, _ in loops]
    united = _union_loops(per_body)
    return chain_segments(segments) if united is None else united


def _union_loops(per_body):
    """[(ring (n, 2), True)] of the union of the bodies of a section, each body its loops filled even-odd: outer rings
    counter-clockwise, holes clockwise (solid on the left, as chained section loops run); None when shapely cannot
    form it."""
    try:
        import shapely
        from shapely.geometry import Polygon
        from shapely.geometry.polygon import orient
        regions = []
        for rings in per_body.values():
            region = None
            for ring in rings:
                if len(ring) < 3:
                    continue
                polygon = Polygon(ring)
                if not polygon.is_valid:
                    polygon = shapely.make_valid(polygon)
                region = polygon if region is None else region.symmetric_difference(polygon)
            if region is not None and not region.is_empty:
                regions.append(region)
        if not regions:
            return None
        union = shapely.union_all(regions)
        union = union.buffer(UNION_EPS_MM, join_style='mitre').buffer(-UNION_EPS_MM, join_style='mitre')
        polygons = [item for item in getattr(union, 'geoms', [union])
                    if item.geom_type == 'Polygon' and item.area > 100 * UNION_EPS_MM ** 2]
        loops = []
        for polygon in polygons:
            polygon = orient(polygon, 1.0)
            for ring in [polygon.exterior] + list(polygon.interiors):
                points = np.asarray(ring.coords, float)[:-1, :2]
                if len(points) >= 3 and abs(Polygon(points).area) > 100 * UNION_EPS_MM ** 2:
                    loops.append((points, True))
        loops.sort(key=lambda item: -polyline_length(*item))
        return loops
    except Exception:
        return None


def polyline_length(points, closed=False):
    if len(points) < 2:
        return 0.
    steps = np.diff(points, axis=0)
    total = float(np.linalg.norm(steps, axis=1).sum())
    if closed:
        total += float(np.linalg.norm(points[0] - points[-1]))
    return total


def resample(points, closed, step):
    """Points every step along the polyline (arc length), and their arc length."""
    path = np.vstack([points, points[:1]]) if closed else points
    lengths = np.linalg.norm(np.diff(path, axis=0), axis=1)
    keep = np.concatenate([[True], lengths > 1e-12])
    path = path[keep]
    lengths = lengths[lengths > 1e-12]
    if not len(lengths):
        return points[:1], np.zeros(1)
    s = np.concatenate([[0.], np.cumsum(lengths)])
    total = s[-1]
    count = max(2, int(math.ceil(total / step)) + 1)
    targets = np.linspace(0, total, count)
    if closed:
        targets = targets[:-1]
    x = np.interp(targets, s, path[:, 0])
    y = np.interp(targets, s, path[:, 1])
    return np.column_stack([x, y]), targets


def _curved_segment(points, closed, min_turn_deg=1., max_turn_deg=20.):
    """Median length of the segments of a polyline that meet at a gentle turn (a facetted curve), or 0."""
    points = np.asarray(points, float)
    following = np.roll(points, -1, axis=0) if closed else points[1:]
    delta = following - (points if closed else points[:-1])
    length = np.linalg.norm(delta, axis=1)
    keep = length > 1e-9
    delta, length = delta[keep], length[keep]
    if len(delta) < 3:
        return 0.
    heading = np.arctan2(delta[:, 1], delta[:, 0])
    after = np.roll(heading, -1) if closed else heading[1:]
    turn = np.degrees(np.abs(np.angle(np.exp(1j * (after - (heading if closed else heading[:-1]))))))
    gentle = (turn > min_turn_deg) & (turn < max_turn_deg)
    if not gentle.any():
        return 0.
    nxt = np.roll(length, -1) if closed else length[1:]
    lengths = np.concatenate([(length if closed else length[:-1])[gentle], nxt[gentle]])
    return float(np.median(lengths))


# A turning interval up to this many windows long is one crease; a longer one is a curve.
CURVE_WINDOWS = 3.
# Intervals grow while the windowed turn stays above this share of the crease threshold.
HYSTERESIS = .6


SIDES = (-1., -.5, 0., .5, 1.)      # of half a window: where the line is looked at on both sides of a corner


def polyline_corners(points, closed, *, min_turn_deg=25., window_mm=2., step_mm=None, min_length_mm=None, sides=False):
    """Creases of one polyline.

    The tangent turn over a window (window_mm, centred) marks crease intervals; each crease is
    placed at its half-turn point: the corner itself when sharp, the middle of a rounded edge.
    An interval grows while the turn stays above HYSTERESIS of the threshold, so a turn that
    hovers at the threshold is one interval and not a scatter of pieces. A curve (an arc that
    keeps turning for more than CURVE_WINDOWS windows, the end of a slot) is no crease; only
    turns that stand out of its steady turning (a corner where the arc meets a flat) count.
    Returns [{'at': (u, v), 's': arc length, 'turn_deg': signed (left positive),
              'before': unit direction, 'after': unit direction}]; with sides also 'around': the
    points of the line at SIDES of half a window from the corner.
    """
    total = polyline_length(points, closed)
    if min_length_mm is None:
        min_length_mm = window_mm
    if total < max(min_length_mm, 2 * window_mm / 3):
        return []
    # A coarse polyline turns only at its vertices: the window spans at least two and a half of
    # its curved segments, or a facetted arc would read as a row of corners.
    window_mm = max(window_mm, 2.5 * _curved_segment(points, closed))
    step = step_mm or max(min(window_mm / 10., total / 64.), 0.02)
    sampled, s = resample(points, closed, step)
    n = len(sampled)
    if n < 4:
        return []
    following = np.roll(sampled, -1, axis=0) if closed else sampled[1:]
    delta = following - (sampled if closed else sampled[:-1])
    angle = np.unwrap(np.arctan2(delta[:, 1], delta[:, 0]))      # tangent of each step
    m = len(angle)
    half = max(1, int(round(window_mm / 2 / step)))
    index = np.arange(m)
    if closed:
        if half >= m // 2:
            return []
        # Unwrapped angles of a loop grow by the loop turn (about 2 pi) per lap.
        total_turn = _loop_turn(angle)
        ahead = angle[(index + half) % m] + total_turn * (index + half >= m)
        behind = angle[(index - half) % m] - total_turn * (index - half < 0)
        turn = ahead - behind
    else:
        ahead = angle[np.minimum(index + half, m - 1)]
        behind = angle[np.maximum(index - half, 0)]
        turn = ahead - behind
    threshold = math.radians(min_turn_deg)
    if not (np.abs(turn) >= threshold).any():
        return []
    flagged = np.abs(turn) >= HYSTERESIS * threshold
    reach = np.round(np.asarray(SIDES) * half).astype(int)

    def around(at):
        ids = (at + reach) % n if closed else np.clip(at + reach, 0, n - 1)
        return {'around': sampled[ids]} if sides else {}
    # Intervals of consecutive flagged steps with one turning sign.
    sign = np.sign(turn)
    corners = []
    visited = np.zeros(m, bool)
    for start in np.flatnonzero(flagged):
        if visited[start]:
            continue
        members = [start]
        visited[start] = True
        j = start
        while True:
            nxt = (j + 1) % m if closed else j + 1
            if nxt >= m or visited[nxt] or not flagged[nxt] or sign[nxt] != sign[start]:
                break
            visited[nxt] = True
            members.append(nxt)
            j = nxt
        if closed:
            j = start
            while True:
                prv = (j - 1) % m
                if visited[prv] or not flagged[prv] or sign[prv] != sign[start]:
                    break
                visited[prv] = True
                members.insert(0, prv)
                j = prv
        members = np.asarray(members)
        strength = np.abs(turn[members])
        if strength.max() < threshold:
            continue
        if len(members) * step > CURVE_WINDOWS * window_mm:
            # A curve: its steady turning is no crease; a corner on it turns well beyond that.
            plateau = float(np.median(strength))
            peaks = strength >= plateau + threshold
            if not peaks.any():
                continue
            # Each run of peak steps is a corner of its own, at its strongest step.
            runs = np.split(np.flatnonzero(peaks), np.flatnonzero(np.diff(np.flatnonzero(peaks)) > 1) + 1)
            for run in runs:
                at = int(members[run[np.argmax(strength[run])]])
                a = angle[(at - half) % m] if closed else angle[max(at - half, 0)]
                b = angle[(at + half) % m] if closed else angle[min(at + half, m - 1)]
                if closed and at - half < 0:
                    a -= _loop_turn(angle)
                if closed and at + half >= m:
                    b += _loop_turn(angle)
                position = sampled[at % n]
                corners.append({'at': (float(position[0]), float(position[1])), 's': float(s[at % n]),
                                'turn_deg': float(math.degrees(b - a)),
                                'before': (math.cos(a), math.sin(a)), 'after': (math.cos(b), math.sin(b)),
                                **around(at)})
            continue
        members = members.tolist()
        # Half-turn point: the step where the cumulative turn of the interval reaches half.
        first, last = members[0], members[-1]
        if closed and last < first:
            # The interval runs over the start of the loop: unroll its indices.
            last += m
        lo, hi = first - half, last + half
        steps = np.arange(lo, hi + 1)
        if closed:
            ids = steps % m
            seq = np.unwrap(angle[ids])
        else:
            ids = np.clip(steps, 0, m - 1)
            seq = angle[ids]
        dtheta = np.diff(seq)
        local = np.abs(dtheta) * (np.sign(dtheta) == sign[start])
        if local.sum() <= 0:
            continue
        cumulative = np.cumsum(local)
        k = int(np.searchsorted(cumulative, cumulative[-1] / 2))
        at_step = ids[min(k + 1, len(ids) - 1)]
        position = sampled[at_step % n]
        before = seq[0]
        after = seq[-1]
        corners.append({'at': (float(position[0]), float(position[1])), 's': float(s[at_step % n]),
                        'turn_deg': float(math.degrees(after - before)),
                        'before': (math.cos(before), math.sin(before)),
                        'after': (math.cos(after), math.sin(after)), **around(int(at_step))})
    corners.sort(key=lambda item: item['s'])
    return corners


def _loop_turn(angle):
    """Total turning of a closed polyline from its unwrapped step angles (about +-2 pi)."""
    closing = math.atan2(math.sin(angle[0] - angle[-1]), math.cos(angle[0] - angle[-1]))
    return float(angle[-1] - angle[0] + closing)


def straight_runs(points, closed, corners, min_length_mm=1.):
    """Pieces between creases: start, end, length, slope dv/du and direction angle."""
    if len(points) < 2:
        return []
    sampled, s = resample(points, closed, max(polyline_length(points, closed) / 400., 0.05))
    cuts = [c['s'] for c in corners]
    total = s[-1] if len(s) else 0.
    bounds = []
    if closed and cuts:
        for a, b in zip(cuts, cuts[1:] + [cuts[0] + total]):
            bounds.append((a, b))
    else:
        edges = [0.] + cuts + [total]
        bounds = list(zip(edges[:-1], edges[1:]))
    runs = []
    for a, b in bounds:
        if b - a < min_length_mm:
            continue
        margin = min(0.15 * (b - a), 1.0)
        a2, b2 = a + margin, b - margin
        pick = ((s >= a2) & (s <= b2)) if b2 <= total else ((s >= a2) | (s <= b2 - total))
        chosen = sampled[pick]
        if len(chosen) < 3:
            continue
        centre = chosen.mean(axis=0)
        _, _, vt = np.linalg.svd(chosen - centre, full_matrices=False)
        direction = vt[0]
        residual = float(np.abs((chosen - centre) @ vt[1]).max())
        start = chosen[0]
        end = chosen[-1]
        if (end - start) @ direction < 0:
            direction = -direction
        slope = float(direction[1] / direction[0]) if abs(direction[0]) > 1e-9 else float('inf')
        runs.append({'from': [round(float(v), 3) for v in start], 'to': [round(float(v), 3) for v in end],
                     'length_mm': round(float(b - a), 3), 'slope': round(slope, 4) if math.isfinite(slope) else None,
                     'angle_deg': round(math.degrees(math.atan2(direction[1], direction[0])), 2),
                     'straightness_mm': round(residual, 3)})
    return runs


def crossings(points, closed, axis_index, value):
    """Where the polyline crosses coordinate axis_index = value: the other coordinates."""
    path = np.vstack([points, points[:1]]) if closed else points
    a, b = path[:-1], path[1:]
    da, db = a[:, axis_index] - value, b[:, axis_index] - value
    hit = (da == 0) | (np.sign(da) != np.sign(db))
    hit &= ~((da == 0) & (db == 0))
    t = np.where(hit, da / np.where(da - db == 0, 1, da - db), 0)
    other = 1 - axis_index
    values = (a[:, other] + (b[:, other] - a[:, other]) * t)[hit]
    return sorted(set(round(float(v), 4) for v in values))


# ---------------------------------------------------------------------------------------------
# Crease points of a mesh by slicing, and their comparison
# ---------------------------------------------------------------------------------------------

def slice_offsets(low, high, step, limit=240):
    span = high - low
    if span <= 0:
        return np.array([])
    step = max(step, span / limit)
    count = int(math.floor(span / step))
    first = low + (span - count * step) / 2
    return first + step * np.arange(count + 1)


def _empty_creases():
    return {'point': np.zeros((0, 3)), 'axis': np.zeros(0), 'offset': np.zeros(0), 'uv': np.zeros((0, 2)),
            'turn_deg': np.zeros(0), 'before': np.zeros((0, 2)), 'after': np.zeros((0, 2)),
            'around': np.zeros((0, len(SIDES), 3))}


def crease_points(triangles, low, high, *, axes=AXES, step_mm=1.0, min_turn_deg=25., window_mm=2.,
                  normals=None, max_slices=240, bodies=None):
    """Crease points of a mesh inside a box, found on sections along each axis.

    Returns a dict of arrays: point (N, 3), axis (N,), offset (N,), uv (N, 2) in the section
    plane, turn_deg (N,) signed (positive convex for an outward-wound closed mesh), the
    unit in-plane directions before/after (N, 2) and around (N, 5, 3), the section line on both
    sides of the crease.
    """
    low, high = np.asarray(low, float), np.asarray(high, float)
    triangles, kept = crop_triangles(np.asarray(triangles, float), low, high, margin=window_mm)
    out = {'point': [], 'axis': [], 'offset': [], 'uv': [], 'turn_deg': [], 'before': [], 'after': [], 'around': []}
    if not len(triangles):
        return _empty_creases()
    normals = triangle_normals(triangles)[0] if normals is None else np.asarray(normals)[kept]
    # bodies: a label per triangle; sections across several bodies are read on the outline of their union.
    bodies = None if bodies is None else np.asarray(bodies)[kept]
    for axis in axes:
        index = AXES.index(axis)
        a, b = PLANE_AXES[axis]
        tmin, tmax = triangles[:, :, index].min(axis=1), triangles[:, :, index].max(axis=1)
        for offset in slice_offsets(low[index], high[index], step_mm, max_slices):
            near = np.flatnonzero((tmin <= offset) & (tmax >= offset))
            if not len(near):
                continue
            loops = section_loops(triangles[near], axis, offset, normals[near],
                                  None if bodies is None else bodies[near])
            for points, closed in loops:
                for corner in polyline_corners(points, closed, min_turn_deg=min_turn_deg, window_mm=window_mm, sides=True):
                    u, v = corner['at']
                    point = np.zeros(3)
                    point[index], point[a], point[b] = offset, u, v
                    if np.any(point < low - 1e-9) or np.any(point > high + 1e-9):
                        continue
                    out['point'].append(point)
                    out['axis'].append(index)
                    out['offset'].append(offset)
                    out['uv'].append((u, v))
                    out['turn_deg'].append(corner['turn_deg'])
                    out['before'].append(corner['before'])
                    out['after'].append(corner['after'])
                    line = np.full((len(SIDES), 3), offset)
                    line[:, [a, b]] = corner['around']
                    out['around'].append(line)
    if not out['point']:
        return _empty_creases()
    return {key: np.asarray(value, float) for key, value in out.items()}


def match_creases(reference, model, *, search_mm=3., max_turn_difference_deg=40., max_direction_deg=35.):
    """For every reference crease point the nearest model crease in the same section plane.

    Same plane means the same axis and offset; a match also needs the same turning sense, a
    similar turn and similar directions of both sides (loops run with the solid on the left,
    so the directions agree between meshes). Returns shift (N,) in mm (nan when unmatched)
    and the matched model index.
    """
    limit = math.cos(math.radians(max_direction_deg))
    count = len(reference['turn_deg'])
    shift = np.full(count, np.nan)
    matched = np.full(count, -1, dtype=np.int64)
    if not count or not len(model['turn_deg']):
        return shift, matched
    from scipy.spatial import cKDTree
    keys_ref = np.round(np.column_stack([reference['axis'], reference['offset']]), 6)
    keys_model = np.round(np.column_stack([model['axis'], model['offset']]), 6)
    groups = {}
    for i, key in enumerate(map(tuple, keys_model)):
        groups.setdefault(key, []).append(i)
    trees = {}
    for i, key in enumerate(map(tuple, keys_ref)):
        members = groups.get(key)
        if not members:
            continue
        if key not in trees:
            trees[key] = (cKDTree(model['uv'][members]), np.asarray(members))
        tree, ids = trees[key]
        distance, found = tree.query(reference['uv'][i], k=min(4, len(ids)), distance_upper_bound=search_mm)
        for d, f in zip(np.atleast_1d(distance), np.atleast_1d(found)):
            if not np.isfinite(d) or f >= len(ids):
                continue
            j = ids[f]
            t_ref, t_model = reference['turn_deg'][i], model['turn_deg'][j]
            if np.sign(t_ref) != np.sign(t_model):
                continue
            if abs(t_ref - t_model) > max(max_turn_difference_deg, .5 * abs(t_ref)):
                continue
            if (reference['before'][i] @ model['before'][j] < limit or
                    reference['after'][i] @ model['after'][j] < limit):
                continue
            shift[i], matched[i] = d, j
            break
    return shift, matched


def group_points(points, radius, normals=None, max_turn_deg=25., turn_rate_deg_per_mm=None, base_turn_deg=3.):
    """Connected groups of points within radius: labels (N,).

    With normals, two neighbours join only when their normals differ by less than max_turn_deg,
    or with turn_rate_deg_per_mm by less than base_turn_deg + rate * their distance: groups then
    stop at creases (a rounding tighter than 57.3 / rate mm) and each one is a smooth patch.
    """
    if not len(points):
        return np.zeros(0, dtype=np.int64)
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree
    pairs = cKDTree(points).query_pairs(radius, output_type='ndarray')
    if normals is not None and len(pairs):
        dots = np.einsum('ij,ij->i', normals[pairs[:, 0]], normals[pairs[:, 1]])
        if turn_rate_deg_per_mm:
            distance = np.linalg.norm(points[pairs[:, 0]] - points[pairs[:, 1]], axis=1)
            limit = np.cos(np.radians(np.minimum(base_turn_deg + turn_rate_deg_per_mm * distance, max_turn_deg)))
            pairs = pairs[dots >= limit]
        else:
            pairs = pairs[dots >= math.cos(math.radians(max_turn_deg))]
    graph = coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])), shape=(len(points), len(points)))
    return connected_components(graph, directed=False)[1]


def chain_creases(creases, step_mm, subset=None, *, reach_mm=None, min_points=3):
    """Crease points joined into lines: [member index arrays], longest first.

    Points of one slicing axis are linked from one station to the next when they lie close in
    the section plane, turn the same way and have similar side directions. A crease running
    diagonally is found by two or three axis families; a line mostly covered by a longer one
    is dropped.
    """
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree
    index = np.arange(len(creases['turn_deg'])) if subset is None else np.asarray(subset)
    if not len(index):
        return []
    reach = reach_mm or max(2.0 * step_mm, 1.5)
    rows, cols = [], []
    for axis in np.unique(creases['axis'][index]):
        family = index[creases['axis'][index] == axis]
        offsets = creases['offset'][family]
        stations = np.unique(np.round(offsets, 6))
        by_station = {s: family[np.isclose(offsets, s)] for s in stations}
        for s0, s1 in zip(stations[:-1], stations[1:]):
            if s1 - s0 > 1.5 * step_mm + 1e-6:
                continue
            here, there = by_station[s0], by_station[s1]
            tree = cKDTree(creases['uv'][there])
            pairs = tree.query_ball_point(creases['uv'][here], reach)
            for i, found in zip(here, pairs):
                for f in found:
                    j = there[f]
                    if np.sign(creases['turn_deg'][i]) != np.sign(creases['turn_deg'][j]):
                        continue
                    if (creases['before'][i] @ creases['before'][j] < .8 or
                            creases['after'][i] @ creases['after'][j] < .8):
                        continue
                    rows.append(i)
                    cols.append(j)
    count = len(creases['turn_deg'])
    graph = coo_matrix((np.ones(len(rows)), (rows, cols)), shape=(count, count))
    labels = connected_components(graph, directed=False)[1]
    groups = {}
    for i in index:
        groups.setdefault(labels[i], []).append(i)
    lines = sorted((np.asarray(g) for g in groups.values() if len(g) >= min_points), key=len, reverse=True)
    kept, kept_points = [], None
    for members in lines:
        points = creases['point'][members]
        if kept_points is not None and len(kept_points):
            near, _ = cKDTree(kept_points).query(points, distance_upper_bound=max(step_mm, 1.))
            if np.isfinite(near).mean() > .6:
                continue
        kept.append(members)
        kept_points = points if kept_points is None else np.vstack([kept_points, points])
    return kept


def on_both(creases, members, surface, within_mm, least_deg=25.):
    """Which of these crease points the other mesh has as well, whether or not a corner was found on it there (the turns of
    a thread are alike, so a corner found on one mesh only is matched with the next turn). An edge that moved by s leaves
    its faces s times the sine of the turn apart: the section line of the crease must lie closer to the surface than an
    edge moved by within_mm would. A crest narrower than the window turns there and back: at least least_deg, the turn of
    a crease, counts. surface: mesh_compare.Surface."""
    line = creases['around'][members]
    off = np.abs(surface.signed_distance(line.reshape(-1, 3))[0]).reshape(len(members), -1).max(axis=1)
    return off <= within_mm * np.sin(np.radians(np.clip(np.abs(creases['turn_deg'][members]), min(least_deg, 90.), 90.)))


def crease_lines(reference, model, shift, matched, *, step_mm, threshold_mm, max_lines=12, known=None):
    """Reference crease points grouped into lines with their shift; model creases nobody matched, without the known ones
    (a flag per model crease). A shift of 0 without a match: on_both."""
    lines = []
    if len(reference['turn_deg']):
        for members in chain_creases(reference, step_mm):
            pts = reference['point'][members]
            found = np.isfinite(shift[members])
            values = shift[members][found]
            axis_counts = np.bincount(reference['axis'][members].astype(int), minlength=3)
            axis = int(np.argmax(axis_counts))
            record = {'center_mm': [round(float(v), 2) for v in pts.mean(axis=0)],
                      'bbox_mm': [[round(float(v), 2) for v in pts.min(axis=0)],
                                  [round(float(v), 2) for v in pts.max(axis=0)]],
                      'points': int(len(members)), 'sliced_along': AXES[axis],
                      'mean_turn_deg': round(float(np.abs(reference['turn_deg'][members]).mean()), 1),
                      'matched_share': round(float(found.mean()), 3)}
            if len(values):
                record.update(mean_shift_mm=round(float(values.mean()), 3), max_shift_mm=round(float(values.max()), 3))
                worst = members[found][int(np.argmax(values))]
                record['worst_at_mm'] = [round(float(v), 2) for v in reference['point'][worst]]
                place = model['point'][matched[worst]] if matched[worst] >= 0 else reference['point'][worst]
                record['worst_model_at_mm'] = [round(float(v), 2) for v in place]
            record['_members'] = members
            long_enough = len(members) * step_mm >= max(4 * step_mm, 4.)
            record['status'] = ('MISSING' if found.mean() < .5 and long_enough else
                                'SHIFTED' if (long_enough and len(values) >= 3 and
                                              float(np.percentile(values, 75)) > threshold_mm) else 'MATCHED')
            # A short profile along the slicing axis: station, reference and model positions.
            profile = []
            same_axis = members[reference['axis'][members] == axis]
            stations = np.unique(np.round(reference['offset'][same_axis], 4))
            if len(stations) > 8:
                stations = stations[np.linspace(0, len(stations) - 1, 8).round().astype(int)]
            for station in stations:
                at = same_axis[np.isclose(reference['offset'][same_axis], station)]
                if not len(at):
                    continue
                i = at[0]
                item = [round(float(station), 2), [round(float(v), 2) for v in reference['uv'][i]]]
                item.append([round(float(v), 2) for v in model['uv'][matched[i]]] if matched[i] >= 0 else
                            list(item[1]) if shift[i] == 0 else None)
                profile.append(item)
            record['profile'] = {'axes': [AXES[axis].lower()] + [AXIS_NAMES[k] for k in PLANE_AXES[AXES[axis]]],
                                 'rows': profile}
            lines.append(record)
    order = {'SHIFTED': 0, 'MISSING': 1, 'MATCHED': 2}
    lines.sort(key=lambda r: (order[r['status']], -(r.get('max_shift_mm') or 0), -r['points']))
    extra = []
    if len(model['turn_deg']):
        used = np.zeros(len(model['turn_deg']), bool)
        used[matched[matched >= 0]] = True
        loose = np.flatnonzero(~used if known is None else ~used & ~known)
        if len(loose):
            for members in chain_creases(model, step_mm, loose):
                pts = model['point'][members]
                extra.append({'center_mm': [round(float(v), 2) for v in pts.mean(axis=0)],
                              'bbox_mm': [[round(float(v), 2) for v in pts.min(axis=0)],
                                          [round(float(v), 2) for v in pts.max(axis=0)]],
                              'points': int(len(members)),
                              'mean_turn_deg': round(float(np.abs(model['turn_deg'][members]).mean()), 1)})
            extra.sort(key=lambda r: -r['points'])
    return lines[:max_lines], extra[:max_lines], len(lines), len(extra)


# ---------------------------------------------------------------------------------------------
# Regions of flagged samples
# ---------------------------------------------------------------------------------------------

def regions(points, flagged, spacing, area_per_sample, *, min_area_mm2, min_width_mm=0., values=None,
            threshold=None, split_extent_mm=None, levels=3, normals=None):
    """Connected regions of flagged samples: [(member indices into points, area, extent)].

    A region narrower than min_width_mm (area over its longest extent) is a strip along an
    edge, not a surface property, and is left out. With values and threshold, a region wider
    than split_extent_mm is grouped again from its samples beyond twice the threshold (up to
    levels times), so one broad network of small differences becomes its distinct cores.
    With normals (per point) regions stop at creases: each one is a smooth patch.
    """
    index = np.flatnonzero(flagged)
    if not len(index):
        return []
    labels = group_points(points[index], 2.5 * spacing, None if normals is None else normals[index])
    found = []
    for label in np.unique(labels):
        members = index[labels == label]
        area = len(members) * area_per_sample
        if area < min_area_mm2:
            continue
        chosen = points[members]
        extent = float(np.linalg.norm(chosen.max(axis=0) - chosen.min(axis=0)))
        if (values is not None and split_extent_mm and extent > split_extent_mm and levels > 0):
            deeper = np.zeros(len(points), bool)
            deeper[members[values[members] >= 2 * threshold]] = True
            if deeper.sum() * area_per_sample >= min_area_mm2:
                found.extend(regions(points, deeper, spacing, area_per_sample, min_area_mm2=min_area_mm2,
                                     min_width_mm=min_width_mm, values=values, threshold=2 * threshold,
                                     split_extent_mm=split_extent_mm, levels=levels - 1, normals=normals))
                continue
        if min_width_mm and extent > 0 and area / extent < min_width_mm:
            continue
        found.append((members, area, extent))
    found.sort(key=lambda item: -item[1])
    return found


def smooth_patches(triangles, crease_deg=20., tolerance=1e-5):
    """Face labels of a triangle soup without CAD faces: patches joined across edges that turn less
    than crease_deg (a stand-in for the B-rep faces of a tessellated body)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    triangles = np.asarray(triangles, float)
    count = len(triangles)
    if not count:
        return np.zeros(0, dtype=np.int64)
    normals, _ = triangle_normals(triangles)
    keys = np.round(triangles.reshape(-1, 3) / tolerance).astype(np.int64)
    _, vertex = np.unique(keys, axis=0, return_inverse=True)
    vertex = vertex.reshape(count, 3)
    edges = np.concatenate([vertex[:, [0, 1]], vertex[:, [1, 2]], vertex[:, [2, 0]]])
    owner = np.tile(np.arange(count), 3)
    edges = np.sort(edges, axis=1)
    order = np.lexsort((edges[:, 1], edges[:, 0]))
    edges, owner = edges[order], owner[order]
    same = np.all(edges[1:] == edges[:-1], axis=1)
    a, b = owner[:-1][same], owner[1:][same]
    smooth = np.einsum('ij,ij->i', normals[a], normals[b]) >= math.cos(math.radians(crease_deg))
    graph = coo_matrix((np.ones(int(smooth.sum())), (a[smooth], b[smooth])), shape=(count, count))
    return connected_components(graph, directed=False)[1]


def surface_patches(points, normals, spacing, *, band_radius_mm=1.0, band_turn_deg=20.):
    """Smooth patches of a sampled surface, separated by its crease bands: labels (N,), -1 in a band.

    A sample whose normal turns by more than band_turn_deg within band_radius_mm lies on a
    crease (sharp or rounded tighter than about 57.3 * band_radius / band_turn mm); the
    remaining samples are joined to their neighbours, so the patches are the faces of the
    surface as the eye splits it.
    """
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree
    count = len(points)
    labels = np.full(count, -1, dtype=np.int64)
    if not count:
        return labels
    pairs = cKDTree(points).query_pairs(max(band_radius_mm, 2.5 * spacing), output_type='ndarray')
    if not len(pairs):
        return np.arange(count)
    dots = np.einsum('ij,ij->i', normals[pairs[:, 0]], normals[pairs[:, 1]])
    distance = np.linalg.norm(points[pairs[:, 0]] - points[pairs[:, 1]], axis=1)
    lowest = np.ones(count)
    near = distance <= band_radius_mm
    np.minimum.at(lowest, pairs[near, 0], dots[near])
    np.minimum.at(lowest, pairs[near, 1], dots[near])
    band = lowest < math.cos(math.radians(band_turn_deg))
    link = (distance <= 2.5 * spacing) & ~band[pairs[:, 0]] & ~band[pairs[:, 1]]
    graph = coo_matrix((np.ones(int(link.sum())), (pairs[link, 0], pairs[link, 1])), shape=(count, count))
    components = connected_components(graph, directed=False)[1]
    labels[~band] = components[~band]
    return labels


def normal_clusters(normals, *, k_max=4, coherence=.9, iterations=6):
    """Labels splitting unit normals into at most k_max directions, each one coherent if possible."""
    count = len(normals)
    if not count:
        return np.zeros(0, dtype=np.int64)
    labels = np.zeros(count, dtype=np.int64)
    if normal_coherence(normals) >= coherence:
        return labels
    for k in range(2, k_max + 1):
        centres = [mean_normal(normals)]
        for _ in range(1, k):
            similarity = np.max(np.stack([normals @ c for c in centres]), axis=0)
            centres.append(normals[int(np.argmin(similarity))])
        centres = np.asarray(centres)
        for _ in range(iterations):
            labels = np.argmax(normals @ centres.T, axis=1)
            centres = np.asarray([mean_normal(normals[labels == j]) if np.any(labels == j) else centres[j]
                                  for j in range(k)])
        if all(normal_coherence(normals[labels == j]) >= coherence for j in range(k) if np.any(labels == j)):
            break
    return labels


def normal_coherence(normals):
    """Length of the mean of unit normals: 1 for a flat patch, small for ribs, steps and grooves."""
    return float(np.linalg.norm(normals.mean(axis=0))) if len(normals) else 0.


def describe_region(points, members, area):
    chosen = points[members]
    return {'center_mm': [round(float(v), 2) for v in chosen.mean(axis=0)],
            'bbox_mm': [[round(float(v), 2) for v in chosen.min(axis=0)],
                        [round(float(v), 2) for v in chosen.max(axis=0)]],
            'area_mm2': round(float(area), 1)}


def angle_between(a, b):
    """Angles in degrees between unit vectors row by row."""
    return np.degrees(np.arccos(np.clip(np.einsum('ij,ij->i', a, b), -1., 1.)))


def mean_normal(normals):
    total = normals.sum(axis=0)
    length = np.linalg.norm(total)
    return total / length if length > 1e-12 else total


def tilt_hint(reference_normal, model_normal):
    """Words for the difference of two mean normals: which way the model face is turned."""
    angle = float(np.degrees(np.arccos(np.clip(reference_normal @ model_normal, -1, 1))))
    axis = np.cross(reference_normal, model_normal)
    words = []
    if np.linalg.norm(axis) > 1e-9:
        axis = axis / np.linalg.norm(axis)
        k = int(np.argmax(np.abs(axis)))
        words.append(f'model face turned {angle:.1f} deg about {"-" if axis[k] < 0 else "+"}{"XYZ"[k]}')
    return {'reference_normal': [round(float(v), 3) for v in reference_normal],
            'model_normal': [round(float(v), 3) for v in model_normal],
            'turn_deg': round(angle, 1), 'hint': '; '.join(words)}


# ---------------------------------------------------------------------------------------------
# Coarse deviation field for comparing two runs
# ---------------------------------------------------------------------------------------------

def voxel_field(points, values, angles, voxel_mm):
    """{'voxel_mm', 'keys' (K, 3) int, 'distance' (K,) mean |d|, 'signed' (K,), 'angle' (K,), 'count'}."""
    if not len(points):
        return {'voxel_mm': voxel_mm, 'keys': [], 'distance': [], 'signed': [], 'angle': [], 'count': []}
    keys = np.floor(points / voxel_mm).astype(np.int64)
    unique, inverse = np.unique(keys, axis=0, return_inverse=True)
    inverse = inverse.reshape(-1)
    count = np.bincount(inverse)
    distance = np.bincount(inverse, weights=np.abs(values)) / count
    signed = np.bincount(inverse, weights=values) / count
    angle = (np.bincount(inverse, weights=angles) / count) if angles is not None else np.zeros(len(count))
    return {'voxel_mm': voxel_mm, 'keys': unique.tolist(), 'distance': np.round(distance, 4).tolist(),
            'signed': np.round(signed, 4).tolist(), 'angle': np.round(angle, 2).tolist(), 'count': count.tolist()}


def field_delta(before, after, *, distance_step_mm, angle_step_deg, min_voxels=2, limit=6):
    """Regions where the deviation field got better or worse between two runs."""
    if not before.get('keys') or not after.get('keys') or before.get('voxel_mm') != after.get('voxel_mm'):
        return None
    voxel = float(after['voxel_mm'])
    old = {tuple(k): i for i, k in enumerate(before['keys'])}
    rows = []
    for j, key in enumerate(map(tuple, after['keys'])):
        i = old.get(key)
        if i is None:
            continue
        rows.append((key, after['distance'][j] - before['distance'][i], after['angle'][j] - before['angle'][i]))
    if not rows:
        return {'compared_voxels': 0}
    keys = np.array([r[0] for r in rows], float)
    d_distance = np.array([r[1] for r in rows])
    d_angle = np.array([r[2] for r in rows])
    result = {'compared_voxels': len(rows), 'voxel_mm': voxel,
              'mean_distance_change_mm': round(float(d_distance.mean()), 4),
              'mean_angle_change_deg': round(float(d_angle.mean()), 2)}
    for name, mask in (('improved', (d_distance <= -distance_step_mm) | (d_angle <= -angle_step_deg)),
                       ('worse', (d_distance >= distance_step_mm) | (d_angle >= angle_step_deg))):
        index = np.flatnonzero(mask)
        items = []
        if len(index):
            labels = group_points(keys[index], 1.01 * math.sqrt(3))
            for label in np.unique(labels):
                members = index[labels == label]
                if len(members) < min_voxels:
                    continue
                centres = (keys[members] + .5) * voxel
                items.append({'center_mm': [round(float(v), 1) for v in centres.mean(axis=0)],
                              'bbox_mm': [[round(float(v), 1) for v in centres.min(axis=0) - voxel / 2],
                                          [round(float(v), 1) for v in centres.max(axis=0) + voxel / 2]],
                              'voxels': int(len(members)),
                              'distance_change_mm': round(float(d_distance[members].mean()), 3),
                              'angle_change_deg': round(float(d_angle[members].mean()), 1)})
            items.sort(key=lambda r: -r['voxels'])
        result[name] = items[:limit]
    return result
