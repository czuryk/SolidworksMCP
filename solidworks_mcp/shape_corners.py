"""What a drafted body has at a place once its fillets and chamfers are made: the draft leaves both out, so a cut that ends
in a corner they take away reads as one that leaves a skin (NEAR_COINCIDENT_CUT in the hubs and rings of a real project,
31.12.2026). Pure and COM-free; mm.
"""

from __future__ import annotations

import math

import numpy as np

CREASE_COS = math.cos(math.radians(20.))     # less of a turn may be the facets of a curved face


def _loops(edges, chosen):
    """(loop, face) of every edge of flat faces: a number of the closed line it belongs to and one of the face."""
    parent = {}

    def find(v):
        while parent.setdefault(v, v) != v:
            parent[v] = parent[parent[v]]
            v = parent[v]
        return v
    for a, b in edges:
        parent[find(int(a))] = find(int(b))
    loop = [find(int(a)) for a, _ in edges]
    parent = {}
    for a, b, c in chosen:
        parent[find(int(a))] = find(int(b))
        parent[find(int(b))] = find(int(c))
    return loop, [find(int(a)) for a, _ in edges]


def selected_edges(node, solid, owners, nodes):
    """(low, high, first normal, second normal) of the sharp outer edges a fillet or chamfer takes on the draft of its body."""
    from .build_refusals import _neighbours
    from .shape_edges import end_triangles
    from .shape_solids import mesh_arrays
    vertices, triangles, origin = mesh_arrays(solid)
    first, second, cosine, low, high = _neighbours(vertices, triangles)
    corners = vertices[triangles]
    normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    normals /= np.maximum(np.linalg.norm(normals, axis=1), 1e-300)[:, None]
    opposite = triangles[second].sum(axis=1) - low - high
    keep = (cosine < CREASE_COS) & (np.einsum('ij,ij->i', normals[first], vertices[opposite] - vertices[low]) < 0)
    selector = node['geometry'].get('edges') or {}
    pair = selector.get('between') or selector.get('faces_between')
    if 'planar_loop' in selector:
        loop = selector['planar_loop']
        flat = end_triangles(vertices, triangles, loop['axis'], loop['side'])
        keep &= flat[first] != flat[second]
        wanted = loop.get('loops') or 'outer'
        if wanted != 'all' and keep.any():
            places = np.flatnonzero(keep)
            loops, faces = _loops(np.column_stack([low, high])[places], triangles[flat])
            size = {}
            for number in set(loops):
                points = vertices[low[places[[at for at, item in enumerate(loops) if item == number]]]]
                size[number] = float(np.linalg.norm(np.ptp(points, axis=0)))
            outer = {}
            for number, face in zip(loops, faces):
                if face not in outer or size[number] > size[outer[face]]:
                    outer[face] = number
            keep[places] = [(number == outer[face]) == (wanted == 'outer') for number, face in zip(loops, faces)]
    elif pair:
        names = np.array([owners.get(int(value), '') for value in np.unique(origin)] or [''], object)
        place = np.searchsorted(np.unique(origin), origin)
        parts = [_made_of(side, nodes) for side in pair]
        a, b = (np.array([name in part for name in names])[place] for part in parts)
        keep &= (a[first] & b[second]) | (b[first] & a[second])
    elif not selector.get('all'):
        return None
    return vertices[low[keep]], vertices[high[keep]], normals[first[keep]], normals[second[keep]]


class Rounded:
    """The bodies of a draft with the corners their fillets and chamfers take away."""

    def __init__(self, nodes, solids, owners, primitives):
        self.nodes, self.solids, self.owners, self.primitives = nodes, solids, owners, primitives
        self._under, self._corners = {}, {}

    def under(self, name):
        """Whether the component is made with a fillet or chamfer nothing has moved since."""
        if name not in self._under:
            self._under[name] = False
            node = self.nodes.get(name) or {}
            self._under[name] = node.get('kind') in ('fillet', 'chamfer') or any(map(self.under, self._parts(node)))
        return self._under[name]

    @staticmethod
    def _parts(node):
        """The components whose material stays where it was in this one; none of what moves or makes a body of its own."""
        g = node.get('geometry') or {}
        seeds = g.get('seeds') or []
        if node.get('kind') in ('fillet', 'chamfer'):
            return seeds[:1]
        if node.get('kind') == 'combine':
            return seeds[:int(g.get('targets') or 1)] if g.get('operation') == 'difference' else seeds
        if node.get('kind') == 'extrude':
            return [seeds[index] for index in (g.get('roles') or {}).get('scope') or []]
        return []

    def has(self, name, point):
        """Whether the part has material at a place inside the drafted component."""
        node = self.nodes.get(name) or {}
        if not self.under(name):
            return _inside(self.solids.get(name), point)
        parts = self._parts(node)
        if node['kind'] in ('fillet', 'chamfer'):
            return self.has(parts[0], point) and not any(_taken(point, *corner) for corner in self._corner(name))
        if node['kind'] == 'combine' and node['geometry']['operation'] == 'intersection':
            return all(self.has(part, point) for part in parts)
        if node['kind'] == 'extrude' and node['geometry'].get('operation') != 'cut' and \
                _inside(self.primitives.get(name), point):
            return True
        return any(self.has(part, point) for part in parts)

    def _corner(self, name):
        if name not in self._corners:
            self._corners[name] = []
            node = self.nodes[name]
            g = node['geometry']
            solid = self.solids.get(g['seeds'][0])
            sizes = [float(g[key]) for key in ('size', 'size2') if key in g]
            if solid is not None and not solid.is_empty() and sizes and min(sizes) > 0:
                # Of two sizes the smaller one: its corner lies inside that of the other. A full round names none.
                edges = selected_edges(node, solid, self.owners, self.nodes)
                if edges is not None and len(edges[0]):
                    self._corners[name] = [(node['kind'], min(sizes), *edges)]
        return self._corners[name]


def _inside(solid, point):
    """Whether a point lies in a draft solid; True when there is none to ask."""
    if solid is None:
        return True
    from .shape_contacts import _inside as inside
    return bool(inside(solid, point))


def _made_of(name, nodes):
    found, waiting = set(), [name]
    while waiting:
        key = waiting.pop()
        if key not in found:
            found.add(key)
            waiting.extend(((nodes.get(key) or {}).get('geometry') or {}).get('seeds') or [])
    return found


def _taken(point, kind, size, low, high, first, second):
    """Whether point lies in the corner of any edge: between the two faces and outside the arc (or the flat) that joins
    them size away from the edge."""
    along = high - low
    length = np.maximum(np.linalg.norm(along, axis=1), 1e-300)
    along = along / length[:, None]
    offset = point - low
    way = np.einsum('ij,ij->i', offset, along)
    near = (way > -.1 * size) & (way < length + .1 * size)
    v = offset - way[:, None] * along
    near &= np.einsum('ij,ij->i', v, v) < 100. * size * size
    if not near.any():
        return False
    v, n1, n2 = v[near], first[near], second[near]
    c = np.einsum('ij,ij->i', n1, n2)
    across = np.maximum(1. - c * c, 1e-12)
    if kind == 'fillet':
        w = v + (n1 + n2) * (size / np.maximum(1. + c, 1e-9))[:, None]      # from the centre of the arc
        a, b = np.einsum('ij,ij->i', w, n1), np.einsum('ij,ij->i', w, n2)
        inner = size * 1.01 + 1e-6      # inside both faces: another part of the body beyond them is no corner of this edge
        between = (a - c * b >= 0) & (b - c * a >= 0) & (a <= inner) & (b <= inner)
        return bool(np.any(between & (np.einsum('ij,ij->i', w, w) > size * size)))
    # A chamfer: v = x along the first face + y along the second one, both away from the edge.
    x = -np.einsum('ij,ij->i', v, n2) / np.sqrt(across)
    y = -np.einsum('ij,ij->i', v, n1) / np.sqrt(across)
    return bool(np.any((x >= -1e-9) & (y >= -1e-9) & (x + y < size)))
