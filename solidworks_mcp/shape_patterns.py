"""Joint and stripe patterns drawn on a plane of the program.

17.12: the brick wall of a game model (0.5 mm joints over every outer face, about 800 bricks) took three rewrites of a
generator of the agent's own (INVALID_OUTLINE: 256 segments, PROGRAM_LIMIT: 50000 line steps, a false END_MISMATCH)
and ended as 41 outlines, 190 components and 395 s per create. The yellow-black stripes for an AMS print (phase,
islands, cutters past the edge) were computed in shapely outside the server. These functions give the polygons in
plane coordinates (u, v); shape_program turns them into outlines of at most MAX_SEGMENTS segments and extrudes.
"""

from __future__ import annotations

import math

# kind: the sizes a pattern needs, those it may have (mm; angle in degrees, offset a share of a brick)
KEYS = {'brick': (('course', 'brick'), ('bed_joint', 'head_joint', 'offset')), 'grid': (('cell_u', 'cell_v'), ('joint',)),
        'lines': (('pitch',), ('width', 'angle')), 'stripes': (('pitch',), ('width', 'angle'))}
SLIVER_MM = .3               # a strip of material or a stripe thinner than this is a sliver


def _shapely():
    from shapely.geometry import MultiPolygon, Polygon, box
    from shapely.ops import unary_union
    return MultiPolygon, Polygon, box, unary_union


def lacking(pattern):
    """What a pattern of a known kind is short of, in words; '' for a complete one."""
    needed, more = KEYS[pattern['kind']]
    short = [key for key in needed if key not in pattern]
    if not short:
        return ''
    unknown = [str(key) for key in pattern if key not in (*needed, *more, 'kind')]
    return (f"a pattern of kind '{pattern['kind']}' needs {' and '.join(short)}; it may have {', '.join(more)}" +
            (f" ({', '.join(unknown)} says nothing to it)" if unknown else ''))


def polygons_of(geometry):
    """Polygons of a shapely geometry (a polygon, a multipolygon or a collection), empty ones left out."""
    if geometry is None or geometry.is_empty:
        return []
    if geometry.geom_type == 'Polygon':
        return [geometry]
    return [part for part in getattr(geometry, 'geoms', []) if part.geom_type == 'Polygon' and not part.is_empty]


def brick_courses(region, pattern):
    """[(course index, polygon of its joints)]: the bed joint under the course and its head joints, which run up
    into the bed joint above by half its width (two neighbouring courses overlap there, so a course and the next
    are cut by different features; the courses of one parity never touch)."""
    MultiPolygon, Polygon, box, unary_union = _shapely()
    u0, v0, u1, v1 = region
    course, brick = float(pattern['course']), float(pattern['brick'])
    bed, head = float(pattern.get('bed_joint', .5)), float(pattern.get('head_joint', .5))
    offset = float(pattern.get('offset', .5))
    if not (0 < bed < course and 0 < head < brick):
        raise ValueError('INVALID_PATTERN', 'joints must be narrower than the course and the brick')
    found = []
    count = int(math.ceil((v1 - v0) / course))
    for k in range(count):
        base = v0 + k * course
        shapes = [box(u0, base, u1, base + bed)]
        shift = (offset * brick * (k % 2)) % brick
        u = u0 + shift - brick
        top = min(base + course + bed / 2., v1)
        while u <= u1:
            if u + head >= u0:
                shapes.append(box(max(u, u0), base + bed / 2., min(u + head, u1), top))
            u += brick
        found.append((k, unary_union(shapes)))
    return found


def grid_rows(region, pattern):
    """[(row, polygon)] of a tile grid: a horizontal joint under each row with the vertical joints of the row."""
    pattern = {'course': pattern['cell_v'], 'brick': pattern['cell_u'], 'bed_joint': pattern.get('joint', .5),
               'head_joint': pattern.get('joint', .5), 'offset': 0.}
    return brick_courses(region, pattern)


def line_strips(region, pattern):
    """[(index, polygon)] of parallel grooves pitch apart, width wide, at angle degrees from the u axis."""
    MultiPolygon, Polygon, box, unary_union = _shapely()
    from shapely import affinity
    u0, v0, u1, v1 = region
    pitch, width = float(pattern['pitch']), float(pattern.get('width', .5))
    angle = float(pattern.get('angle', 0.))
    if not 0 < width < pitch:
        raise ValueError('INVALID_PATTERN', 'width must be smaller than the pitch')
    centre = ((u0 + u1) / 2., (v0 + v1) / 2.)
    reach = math.hypot(u1 - u0, v1 - v0)
    found, k = [], 0
    phase = float(pattern.get('phase', 0.))
    v = -reach + phase
    while v <= reach:
        strip = box(centre[0] - reach, centre[1] + v, centre[0] + reach, centre[1] + v + width)
        found.append((k, affinity.rotate(strip, angle, origin=centre)))
        v += pitch
        k += 1
    return found


def clip(pieces, region, exclude=(), grow=0.):
    """The pieces inside region, without the exclude polygons (grown by grow)."""
    MultiPolygon, Polygon, box, unary_union = _shapely()
    area = box(*region)
    holes = unary_union([Polygon(points).buffer(grow, join_style=2) for points in exclude]) if exclude else None
    result = []
    for key, piece in pieces:
        piece = piece.intersection(area)
        if holes is not None:
            piece = piece.difference(holes)
        for part in polygons_of(piece):
            if part.area > 1e-6:
                result.append((key, part))
    return result


def slivers(pieces, limit=SLIVER_MM):
    """Pieces narrower than limit (twice the area over the perimeter of a strip)."""
    return [key for key, part in pieces if part.length > 0 and 2 * part.area / part.length < limit / 2.]


def loops(polygon, digits=4):
    """[[(u, v), ...]] of a polygon: its outer ring counter-clockwise, then its holes, without repeated points."""
    from shapely.geometry.polygon import orient
    polygon = orient(polygon.simplify(1e-6), 1.)
    rings = [polygon.exterior] + list(polygon.interiors)
    found = []
    for ring in rings:
        points = [(round(x, digits), round(y, digits)) for x, y in list(ring.coords)[:-1]]
        unique = [p for i, p in enumerate(points) if p != points[i - 1]]
        if len(unique) >= 3:
            found.append(unique)
    return found


def batches(polygons, limit):
    """Lists of polygons whose loops together have at most limit segments (one outline each)."""
    groups, current, size = [], [], 0
    for polygon in polygons:
        count = sum(len(loop) for loop in loops(polygon))
        if count > limit:
            raise ValueError('PATTERN_PIECE_TOO_COMPLEX', f'one piece of the pattern has {count} segments (at most '
                             f'{limit})')
        if current and size + count > limit:
            groups.append(current)
            current, size = [], 0
        current.append(polygon)
        size += count
    if current:
        groups.append(current)
    return groups
