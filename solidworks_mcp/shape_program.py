"""Composable symbolic shape programs independent of COM and image tracing."""

from __future__ import annotations

import ast
import contextvars
import copy as copy_module
import hashlib
import io
import json
import math
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass

from .shape_freeform import (DIRECTION_COS, DRAFT_SIDES, FREEFORM_KINDS, HELPER_KINDS, MAX_POINTS, MAX_SEGMENTS,
                             OPERATIONS, SHEET_KINDS, STANDARD_PLANES, SWEPT_KINDS, output_of, plan_freeform,
                             plane_frame)


class ProgramError(ValueError):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code, self.details = code, details
        # 'code' when the shape program must change; set by run_program for its own errors.
        self.fix = None


PROGRAM_FILE = "<shape_program>"
# model.part_color(look=): ambient, diffuse, specular, shininess. matte is a printed filament.
LOOKS = {'matte': (1., 1., .25, .3), 'satin': (1., 1., .45, .35), 'gloss': (1., 1., .9, .7)}


def program_lines():
    """(innermost, outermost) line numbers of the running shape program, or (None, None).

    The innermost line is where a constructor was called, possibly inside a helper the
    program defines; the outermost one is the top-level statement that led there.
    """
    frame = sys._getframe(1)
    lines = []
    while frame is not None:
        if frame.f_code.co_filename == PROGRAM_FILE:
            lines.append(frame.f_lineno)
        frame = frame.f_back
    return (lines[0], lines[-1]) if lines else (None, None)


# The program that is running, for comparisons of its parameters.
_ACTIVE_PROGRAM = contextvars.ContextVar('active_shape_program', default=None)


@dataclass(frozen=True)
class Expr:
    op: str
    args: tuple

    def _decide(self, op, other):
        """A comparison decided at the parameter values of the running program (H-21: an optional window that
        disappears on a short leg). It is recorded: BRANCH_FIXED_AT_BUILD says the branch is chosen when the program
        runs (an edit with other parameters runs it again), not by the native parameters."""
        model = _ACTIVE_PROGRAM.get()
        if model is None:
            raise ProgramError('SYMBOLIC_CONDITION', 'Parameter expressions are compared inside a shape program')
        left = self.evaluate(model.values)
        right = scalar(other).evaluate(model.values) if not isinstance(other, Expr) else other.evaluate(model.values)
        result = {'lt': left < right, 'le': left <= right, 'gt': left > right, 'ge': left >= right}[op]
        model._note_branch(self, other, result)
        return result

    def __lt__(self, other):
        return self._decide('lt', other)

    def __le__(self, other):
        return self._decide('le', other)

    def __gt__(self, other):
        return self._decide('gt', other)

    def __ge__(self, other):
        return self._decide('ge', other)

    def __float__(self):
        model = _ACTIVE_PROGRAM.get()
        if model is None:
            raise ProgramError('SYMBOLIC_CONDITION', 'float() of a parameter expression works inside a shape program')
        value = self.evaluate(model.values)
        model._note_branch(self, None, value)
        return float(value)

    def __int__(self):
        return int(self.__float__())

    def parameter_names(self):
        if self.op == 'parameter':
            return {self.args[0]}
        return set().union(*(v.parameter_names() for v in self.args if isinstance(v, Expr))) if self.args else set()

    def _binary(self, op, other):
        return Expr(op, (self, scalar(other)))

    def __add__(self, other):
        return self._binary("add", other)

    __radd__ = __add__

    def __sub__(self, other):
        return self._binary("sub", other)

    def __rsub__(self, other):
        return scalar(other)._binary("sub", self)

    def __mul__(self, other):
        return self._binary("mul", other)

    __rmul__ = __mul__

    def __truediv__(self, other):
        return self._binary("div", other)

    def __rtruediv__(self, other):
        return scalar(other)._binary("div", self)

    def __neg__(self):
        return Expr("neg", (self,))

    def __bool__(self):
        raise ProgramError("SYMBOLIC_CONDITION", "Use model.value() in conditions")

    def evaluate(self, values):
        if self.op == "literal":
            result = self.args[0]
        elif self.op == "parameter":
            result = values[self.args[0]]
        else:
            a = [v.evaluate(values) for v in self.args]
            operations = {
                "add": lambda: a[0] + a[1], "sub": lambda: a[0] - a[1],
                "mul": lambda: a[0] * a[1], "div": lambda: a[0] / a[1],
                "neg": lambda: -a[0], "sin": lambda: math.sin(a[0]),
                "cos": lambda: math.cos(a[0]), "sqrt": lambda: math.sqrt(a[0]),
            }
            result = operations[self.op]()
        if not math.isfinite(result):
            raise ProgramError("INVALID_NUMBER", "A parameter expression is not finite")
        return result

    def serialize(self):
        return {"op": self.op, "args": [
            v.serialize() if isinstance(v, Expr) else v for v in self.args]}


def scalar(value):
    if isinstance(value, Expr):
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProgramError("INVALID_NUMBER", "Expected a number or parameter expression")
    value = float(value)
    if not math.isfinite(value):
        raise ProgramError("INVALID_NUMBER", "Numbers must be finite")
    return Expr("literal", (value,))


def vector(value):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ProgramError("INVALID_POINT", "Model points must contain x, y, z in mm")
    return tuple(scalar(v) for v in value)


def encode(value):
    if isinstance(value, Expr):
        return value.serialize()
    if isinstance(value, (list, tuple)):
        return [encode(v) for v in value]
    if isinstance(value, dict):
        return {k: encode(v) for k, v in value.items()}
    return value


def resolve(value, parameters):
    if isinstance(value, Expr):
        return value.evaluate(parameters)
    if isinstance(value, (tuple, list)):
        return [resolve(v, parameters) for v in value]
    if isinstance(value, dict):
        return {k: resolve(v, parameters) for k, v in value.items()}
    return value


AXES = ('X', 'Y', 'Z')
# Model axes of the two cross-section directions for a build axis (alphabetical order).
CROSS_AXES = {'X': ('Y', 'Z'), 'Y': ('X', 'Z'), 'Z': ('X', 'Y')}
# Model axes of the (a, b) outline coordinates of a prism per extrusion axis.
PRISM_PLANE_AXES = {'Z': ('x', 'y'), 'Y': ('x', 'z'), 'X': ('z', 'y')}
# Section-curve recipes of sectioned_solid; a recipe id of another kind under the same name is ignored.
SECTION_RECIPES = {'rational_quarters_v2', 'rational_quarters', 'trig_halves'}
# The provisional side of a half_space slab without size, and what compile()
# adds to twice the reach of its targets.
AUTO_SLAB_MM = 60.
AUTO_SLAB_MARGIN_MM = 10.
MAX_STATIONS = 64           # sections of a loft, points of a path; 24 until 6.46.0rc67


def build_axis(value, *, signed=False):
    """Validate a construction axis; a signed axis may point along the negative direction."""
    allowed = AXES + (('-X', '-Y', '-Z') if signed else ())
    if value not in allowed:
        raise ProgramError('INVALID_AXIS', 'axis must be one of ' + ', '.join(allowed))
    return value


def from_axis_frame(axis, along, a, b):
    """Model (x, y, z) of a point given along the build axis and in its two cross directions."""
    values = {axis: along, CROSS_AXES[axis][0]: a, CROSS_AXES[axis][1]: b}
    return tuple(values[k] for k in AXES)


def identifier(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,47}", name):
        raise ProgramError("INVALID_NAME", "Names must use 1-48 ASCII letters, digits or underscores")
    return name


@dataclass(frozen=True)
class Component:
    name: str
    start: tuple | None = None
    end: tuple | None = None


@dataclass(frozen=True)
class FaceAnchor:
    """Deferred native ray/face attachment, never a sampled coordinate tuple."""
    host: str
    origin: tuple
    direction: tuple


@dataclass(frozen=True)
class FaceRef:
    """A face of a live body (model.face): the first positive hit of a ray from origin along direction.

    Not a component: every build casts the ray again, so the face follows the host when it changes."""
    host: str
    origin: tuple
    direction: tuple


def trig_pair(angle):
    """Keep exact cardinal directions free from floating-point residue."""
    a = scalar(angle)
    if a.op == 'literal':
        quarter = round(a.args[0] / (math.pi / 2))
        if abs(a.args[0] - quarter * math.pi / 2) < 1e-12:
            return scalar((0, 1, 0, -1)[quarter % 4]), scalar((1, 0, -1, 0)[quarter % 4])
    return Expr('sin', (a,)), Expr('cos', (a,))


@dataclass(frozen=True)
class Frame:
    """Right-handed extrinsic X, then Y, then Z rotation in radians."""
    origin: tuple
    rotation: tuple

    def direction(self, value):
        x, y, z = vector(value)
        sx, cx = trig_pair(self.rotation[0])
        sy, cy = trig_pair(self.rotation[1])
        sz, cz = trig_pair(self.rotation[2])
        y, z = cx*y-sx*z, sx*y+cx*z
        x, z = cy*x+sy*z, -sy*x+cy*z
        return (cz*x-sz*y, sz*x+cz*y, z)

    def point(self, value):
        return tuple(a+b for a, b in zip(self.origin, self.direction(value)))


def panel_sector(inner, outer, h0, h1, a0, a1):
    """One swept sector of a surface_panel: radial range, heights along the axis, angles in degrees."""
    return {'inner': inner, 'outer': outer, 'heights': (h0, h1), 'angles': (a0, a1)}


class ShapeProgram:
    MAX_COMPONENTS = 1024     # 512 until 6.46.0rc67; a large part had 473

    def __init__(self, overrides=None, recipe_versions=None):
        self.parameters = {}
        self.overrides = dict(overrides or {})
        self.nodes = []
        self._names = set()
        self._kinds = {}     # component -> its kind
        self._outputs = {}   # component -> what it makes: solid, sheet, plane, outline or curve
        self._consumed = {}  # consumed component -> the component that consumed it
        self._freeform_plans = {}  # planes, outlines and extrudes resolved by compile()
        self.evaluated_parameters = set()
        self._surface = None                # the last surface on_surface asked, by program and component
        self._recipe_versions = dict(recipe_versions or {})
        # Program line of every component: (innermost, top-level). Kept out of the nodes, so a
        # line moved by an edit does not change the program hash or what is rebuilt.
        self.lines = {}
        self.parameter_lines = {}
        # Warnings the program declares harmless (model.accept_warning); not part of the hash.
        self.accepted_warnings = []
        # Face colours applied after every build (model.appearance); not part of the hash either.
        self.appearances = []
        # The colour of the whole part (model.part_color); not part of the hash.
        self.part_colour = None
        # How export_model prints the bodies (model.print_settings,
        # print_group, print_option); not part of the hash: printing changes no geometry.
        self.print_rules = {'settings': {}, 'groups': [], 'options': []}
        # R-09/R-11: warnings of the pattern helpers (RELIEF_SLIVER, PATTERN_ISLANDS), for program_warnings.
        self.pattern_warnings = []
        # R-10: the parts whose programs give a footprint ({part, program_hash}); in the compiled program.
        self.footprint_sources = []
        # H-21: comparisons and float() of parameter expressions, by program line.
        self.branches = {}
        # Recipes (model.recess, inlay, raised_strip, facet, groove): {name, kind, host, result, nodes}.
        self.recipes = []
        # Half spaces (model.half_space, plane_cut): {name: {point, normal, slab, size, target}}. size None: compile()
        # sizes the slab by the box of what it cuts.
        self._half_spaces = {}
        # Feature tree folders (model.folder, 6.46.0rc66): the folder path of the section a component was made in,
        # and the lists of model.folder(name, components); not part of the hash: folders change no geometry.
        self._folder = None
        self.folder_placed = {}
        self.folder_lists = []
        self.folder_lines = {}
        self._run = None                    # what model.include needs of the running program (_run_program)

    def _colour(self, rgb):
        """[r, g, b] 0..255 of '#rrggbb' or three channels (0-255, or 0-1 with fractions)."""
        if isinstance(rgb, str):
            if not re.fullmatch(r'#?[0-9a-fA-F]{6}', rgb.strip()):
                raise ProgramError('INVALID_COLOR', 'A colour is (r, g, b) 0-255 or "#rrggbb"')
            text = rgb.strip().lstrip('#')
            return [int(text[i:i + 2], 16) for i in (0, 2, 4)]
        try:
            values = [float(scalar(v).evaluate(self.values)) for v in rgb]
        except Exception as exc:
            raise ProgramError('INVALID_COLOR', 'A colour is (r, g, b) 0-255 or "#rrggbb"') from exc
        if len(values) != 3 or any(not 0 <= v <= 255 for v in values):
            raise ProgramError('INVALID_COLOR', 'A colour is (r, g, b) with channels 0-255')
        if max(values) <= 1 and any(v % 1 for v in values):
            values = [v * 255 for v in values]
        return [int(round(v)) for v in values]

    def _clearness(self, transparency):
        value = float(scalar(transparency).evaluate(self.values))
        if not 0 <= value <= 1:
            raise ProgramError('INVALID_COLOR', 'transparency is 0 (opaque) to 1')
        return value

    def part_color(self, rgb, *, transparency=None, look=None):
        """The colour of the whole part after every build: one value every face without a colour of its own
        (model.appearance) shows, so it costs nothing on a part of thousands of faces.

        model.part_color('#7d6556', look='matte'); rgb (r, g, b) 0-255 or '#rrggbb'; transparency 0 (opaque) to 1;
        look 'matte' (a printed filament), 'satin' or 'gloss'; what is not given stays as it is. Rebuilds nothing.
        Parts already built, or all parts of an assembly: the expert tool set_part_color.
        """
        if look is not None and look not in LOOKS:
            raise ProgramError('INVALID_COLOR', 'look is ' + ', '.join(LOOKS))
        self.part_colour = {'rgb': self._colour(rgb), **({'look': look} if look is not None else {}),
                            **({'transparency': self._clearness(transparency)} if transparency is not None else {})}

    def appearance(self, target, rgb, *, surface_kind=None, bbox=None, transparency=None):
        """Colour the faces a component made (and the components it consumed) after every build.

        model.appearance(torso, (40, 42, 46)); model.appearance('ShoulderActL', '#aab0b6',
        surface_kind='cylinder'). Later calls win on the faces they share; bodies made by a mirror
        take the colour of the mirror-image face unless a call names them. Changing colours
        rebuilds nothing.
        """
        name = target.name if isinstance(target, Component) else identifier(target)
        rule = {'component': name, 'rgb': self._colour(rgb)}
        if surface_kind is not None:
            if surface_kind not in {'plane', 'cylinder', 'cone', 'sphere', 'torus', 'bspline'}:
                raise ProgramError('INVALID_COLOR', 'surface_kind is plane, cylinder, cone, sphere, torus or bspline')
            rule['surface_kind'] = surface_kind
        if bbox is not None:
            try:
                low, high = ([float(scalar(v).evaluate(self.values)) for v in corner] for corner in bbox)
                assert len(low) == 3 and len(high) == 3
            except Exception as exc:
                raise ProgramError('INVALID_COLOR', 'bbox is ((min x, y, z), (max x, y, z))') from exc
            rule['bbox'] = [[min(a, b) for a, b in zip(low, high)], [max(a, b) for a, b in zip(low, high)]]
        if transparency is not None:
            rule['transparency'] = self._clearness(transparency)
        if len(self.appearances) >= 512:
            raise ProgramError('INVALID_COLOR', 'At most 512 appearance rules')
        self.appearances.append(rule)

    def _note_branch(self, expression, other, result):
        names = set(expression.parameter_names()) | (other.parameter_names() if isinstance(other, Expr) else set())
        if not names:
            return
        line = program_lines()[0]
        entry = self.branches.setdefault(line, {'line': line, 'parameters': set(), 'results': []})
        entry['parameters'] |= names
        if len(entry['results']) < 8:
            entry['results'].append(result if isinstance(result, bool) else round(float(result), 6))

    def _plane_normal(self, plane):
        """The normal of a plane of the program ('Front' +Z, 'Top' +Y, 'Right' +X, or a model.plane)."""
        named = {'Front': (0., 0., 1.), 'Top': (0., 1., 0.), 'Right': (1., 0., 0.)}
        if isinstance(plane, str) and plane in named:
            return named[plane]
        key = plane.name if isinstance(plane, Component) else plane
        node = next((n for n in self.nodes if n['id'] == key and n['kind'] == 'plane'), None)
        if node is None:
            raise ProgramError('INVALID_PLANE', f'{key} is not a plane of the program', component=key)
        g = node['geometry']
        if g['mode'] == 'normal':
            normal = [float(scalar(v).evaluate(self.values)) for v in g['normal']]
        else:
            p0, p1, p2 = ([float(scalar(v).evaluate(self.values)) for v in p] for p in g['points'][:3])
            a, b = [y - x for x, y in zip(p0, p1)], [y - x for x, y in zip(p0, p2)]
            normal = [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
        length = math.sqrt(sum(v * v for v in normal)) or 1.
        return tuple(v / length for v in normal)

    def _pattern_cuts(self, name, host, plane, pieces, depth, direction, families=2):
        """Outlines of at most MAX_SEGMENTS segments of the pattern pieces [(key, polygon)] and one cut extrude of
        each into host; pieces whose keys differ in parity may overlap (separate cuts). The last cut is name."""
        from .shape_patterns import batches, loops
        groups = []
        for parity in range(families):
            family = [piece for key, piece in pieces if key % families == parity]
            groups.extend(batches(family, MAX_SEGMENTS))
        if not groups:
            raise ProgramError('PATTERN_EMPTY', f"{name}: the pattern leaves nothing in its region", component=name)
        if direction is None:
            direction = tuple(-v for v in self._plane_normal(plane))
        current = host
        for index, group in enumerate(groups, 1):
            segments = [('line', a, b) for polygon in group for loop in loops(polygon)
                        for a, b in zip(loop, loop[1:] + loop[:1])]
            outline = self.outline(f'{name}_Outline{index}', plane, segments)
            current = self.extrude(name if index == len(groups) else f'{name}_Cut{index}', outline, operation='cut',
                                   direction=direction, depth=depth, scope=[current])
        return current

    def relief(self, name, host, plane, *, pattern, region, depth=.5, exclude=(), direction=None):
        """Joints cut into a flat face of host: pattern {'kind': 'brick',
        'course': 2.4, 'brick': 6.0, 'bed_joint': 0.5, 'head_joint': 0.8, 'offset': 0.5}, {'kind': 'grid', 'cell_u',
        'cell_v', 'joint'} or {'kind': 'lines', 'pitch', 'width', 'angle'}; region (u0, v0, u1, v1) in plane
        coordinates; exclude: polygons [(u, v), ...] without joints (openings, 0.3 mm around them too); depth along
        direction (default against the plane normal). A few cut features of up to 256 segments each instead of one
        per brick; RELIEF_SLIVER warns of strips of material under 0.3 mm."""
        from .shape_patterns import brick_courses, clip, grid_rows, line_strips, slivers
        generators = {'brick': brick_courses, 'grid': grid_rows, 'lines': line_strips}
        if not isinstance(pattern, dict) or pattern.get('kind') not in generators:
            raise ProgramError('INVALID_PATTERN', "pattern is {'kind': 'brick' | 'grid' | 'lines', ...}", component=name)
        numbers = self._pattern_numbers(name, pattern)
        try:
            area = [float(scalar(v).evaluate(self.values)) for v in region]
        except (ProgramError, TypeError):
            area = []
        if len(area) != 4 or area[0] >= area[2] or area[1] >= area[3]:
            raise ProgramError('INVALID_PATTERN', 'region of a relief is a box (u0, v0, u1, v1) with u0 < u1 and '
                               'v0 < v1 in plane coordinates; leave openings out with exclude=[polygons]',
                               component=name)
        holes = [[tuple(float(scalar(v).evaluate(self.values)) for v in point) for point in polygon]
                 for polygon in exclude]
        try:
            pieces = clip(generators[pattern['kind']](area, numbers), area, holes, grow=.3)
        except (ValueError, KeyError) as exc:
            raise ProgramError('INVALID_PATTERN', f'{name}: {exc.args[-1] if exc.args else exc}',
                               component=name) from None
        material = []
        if numbers['kind'] == 'brick':
            material = [('brick height', numbers['course'] - numbers.get('bed_joint', .5)),
                        ('brick length', numbers['brick'] - numbers.get('head_joint', .5))]
        elif numbers['kind'] == 'grid':
            material = [('tile', min(numbers['cell_u'], numbers['cell_v']) - numbers.get('joint', .5))]
        else:
            material = [('land between lines', numbers['pitch'] - numbers.get('width', .5))]
        thin = [label for label, size in material if size < .3] + (['joint pieces'] if slivers(pieces) else [])
        if thin:
            self.pattern_warnings.append({'code': 'RELIEF_SLIVER', 'component': name, 'thin': thin,
                                          'action': 'strips under 0.3 mm print as slivers or break: widen the '
                                                    'bricks or narrow the joints'})
        return self._pattern_cuts(name, host, plane, pieces, depth, direction)

    def _plane_frame(self, plane):
        """(origin, x, y, normal) of a plane in model mm: plane coordinates u = (p - origin) . x, v = (p - origin) . y
        ('Front': X, Y; 'Top': X, -Z; 'Right': -Z, Y; a model.plane: its origin and x_dir)."""
        named = {'Front': ((0., 0., 0.), (1., 0., 0.), (0., 1., 0.), (0., 0., 1.)),
                 'Top': ((0., 0., 0.), (1., 0., 0.), (0., 0., -1.), (0., 1., 0.)),
                 'Right': ((0., 0., 0.), (0., 0., -1.), (0., 1., 0.), (1., 0., 0.))}
        if isinstance(plane, str) and plane in named:
            return named[plane]
        key = plane.name if isinstance(plane, Component) else plane
        node = next((n for n in self.nodes if n['id'] == key and n['kind'] == 'plane'), None)
        if node is None or node['geometry']['mode'] != 'normal':
            raise ProgramError('INVALID_PLANE', f'{key}: a footprint takes Front, Top, Right or a model.plane with '
                               'origin and normal', component=key)
        g = node['geometry']
        origin = [float(scalar(v).evaluate(self.values)) for v in g['origin']]
        n = self._plane_normal(plane)
        x = [float(scalar(v).evaluate(self.values)) for v in g['x_dir']] if g.get('x_dir') else \
            ([0., 0., -1.] if abs(n[0]) > .9 else [1., 0., 0.])
        d = sum(a * b for a, b in zip(x, n))
        x = [a - d * b for a, b in zip(x, n)]
        size = math.sqrt(sum(v * v for v in x))
        x = [v / size for v in x]
        y = [n[1] * x[2] - n[2] * x[1], n[2] * x[0] - n[0] * x[2], n[0] * x[1] - n[1] * x[0]]
        return tuple(origin), tuple(x), tuple(y), tuple(n)

    def footprint(self, name, part, plane='Top', *, bodies=None, offset=.25, tolerance=.02):
        """The outline of the bodies of another part projected onto plane, grown by offset: pockets for the modules of a
        game model were computed in shapely outside the server and pasted as numbers, so a change of a module silently
        broke its seat. part: the absolute path of a part a shape program made (its .shape.json); bodies: the component
        names of its bodies (default all). The footprint follows that program each time this one runs; get_model_context
        of this part names a source that changed since this part was built (FOOTPRINT_SOURCE_CHANGED). Returns an
        outline for model.extrude."""
        import json as _json
        from pathlib import Path as _Path
        source = _Path(str(part))
        sidecar = source.with_suffix('.shape.json')
        if not source.is_absolute() or not sidecar.is_file():
            raise ProgramError('FOOTPRINT_SOURCE_MISSING', f"footprint '{name}': {part} is not an absolute path of a "
                               'part a shape program made (no .shape.json beside it)', component=name)
        record = _json.loads(sidecar.read_text(encoding='utf-8'))
        values = {key: item['value'] for key, item in ((record.get('program') or {}).get('parameters') or {}).items()
                  if isinstance(item, dict) and 'value' in item}
        from .program_include import of_record
        from .shape_draft import draft_components
        other = run_program(of_record(record, built=True), values)
        drafted = draft_components(other)
        wanted = set(bodies) if bodies else None
        solids = [item['solid'] for key, item in drafted.items()
                  if item.get('solid') is not None and not item.get('consumed_by') and not item.get('helper')
                  and (wanted is None or key in wanted)]
        if not solids:
            raise ProgramError('FOOTPRINT_EMPTY', f"footprint '{name}': no drafted body of {source.name}"
                               + (f' named {sorted(wanted)}' if wanted else ''), component=name)
        from manifold3d import JoinType, Manifold
        origin, x, y, n = self._plane_frame(plane)
        moved = [[x[0], x[1], x[2], -sum(a * b for a, b in zip(x, origin))],
                 [y[0], y[1], y[2], -sum(a * b for a, b in zip(y, origin))],
                 [n[0], n[1], n[2], -sum(a * b for a, b in zip(n, origin))]]
        union = Manifold.batch_boolean(solids, __import__('manifold3d').OpType.Add) if len(solids) > 1 else solids[0]
        shadow = union.transform(moved).project()
        grow = float(scalar(offset).evaluate(self.values))
        if grow:
            shadow = shadow.offset(grow, JoinType.Round, 2., 32)
        rings = [ring for ring in shadow.simplify(float(tolerance)).to_polygons() if len(ring) >= 3]
        segments = []
        for ring in rings:
            points = [(round(float(u), 4), round(float(v), 4)) for u, v in ring]
            segments += [('line', a, b) for a, b in zip(points, points[1:] + points[:1]) if a != b]
        if not segments or len(segments) > MAX_SEGMENTS:
            raise ProgramError('FOOTPRINT_TOO_COMPLEX', f"footprint '{name}': {len(segments)} segments (at most "
                               f'{MAX_SEGMENTS}): raise tolerance or name fewer bodies', component=name,
                               segments=len(segments))
        self.footprint_sources.append({'component': name, 'part': str(source),
                                       'program_hash': (record.get('program') or {}).get('program_hash')})
        return self.outline(name, plane, segments)

    def pattern_inlay(self, name, host, plane, region, depth, *, pattern, colors, clearance=0., min_width=.8,
                      direction=None):
        """A multi-colour inlay by a pattern: a pocket of region (a polygon
        [(u, v), ...] in plane coordinates) depth deep in host, and the bodies that fill it, stripes of colors[0] and
        the land between them of colors[1] ({'kind': 'stripes', 'pitch': 3.2, 'width': 1.6, 'angle': 45}). The phase
        of the stripes is chosen so that no piece is narrower than min_width (two lines of a 0.4 mm nozzle); pieces
        still narrower join the other colour (PATTERN_ISLANDS names them). clearance shrinks every piece by half of
        it a side. Each piece is a body named <name>_A<i> / <name>_B<i> with its colour. Returns the host with the
        pocket (named name)."""
        from shapely.geometry import Polygon
        from .shape_patterns import line_strips, loops, polygons_of
        if not isinstance(pattern, dict) or pattern.get('kind') != 'stripes':
            raise ProgramError('INVALID_PATTERN', "pattern is {'kind': 'stripes', 'pitch', 'width', 'angle'}",
                               component=name)
        if not isinstance(colors, (list, tuple)) or len(colors) != 2:
            raise ProgramError('INVALID_PATTERN', 'colors are two colours: the stripes and the land', component=name)
        numbers = self._pattern_numbers(name, pattern)
        outline = Polygon(self._region_points(name, region))
        if not outline.is_valid or outline.area <= 0:
            raise ProgramError('INVALID_PATTERN', 'region is a box (u0, v0, u1, v1) or a simple polygon of three or '
                               'more points [(u, v), ...] in plane coordinates', component=name)
        limit, gap = float(scalar(min_width).evaluate(self.values)), float(scalar(clearance).evaluate(self.values))
        box = outline.bounds

        def split(phase):
            stripes = [piece for _, piece in line_strips(box, {**numbers, 'phase': phase})]
            from shapely.ops import unary_union
            a = unary_union(stripes).intersection(outline)
            b = outline.difference(a)
            pieces_a, pieces_b = polygons_of(a), polygons_of(b)
            thin = [p for p in pieces_a + pieces_b if p.length and 2 * p.area / p.length < limit / 2.]
            return thin, pieces_a, pieces_b
        best = min((split(numbers['pitch'] * k / 16.) for k in range(16)), key=lambda found: (len(found[0]),
                                                                                             -min((p.area for p in found[1] + found[2]), default=0)))
        thin, pieces_a, pieces_b = best
        if thin:
            # A piece still too thin joins its neighbour of the other colour.
            pieces_a = [p for p in pieces_a if p not in thin]
            from shapely.ops import unary_union
            pieces_b = polygons_of(outline.difference(unary_union(pieces_a))) if pieces_a else [outline]
            self.pattern_warnings.append({'code': 'PATTERN_ISLANDS', 'component': name, 'count': len(thin),
                                          'action': f'{len(thin)} piece(s) under {limit:g} mm joined the other colour'})
        if direction is None:
            direction = tuple(-v for v in self._plane_normal(plane))
        ring = loops(outline)
        segments = [('line', a, b) for loop in ring for a, b in zip(loop, loop[1:] + loop[:1])]
        pocket_outline = self.outline(f'{name}_PocketOutline', plane, segments)
        pocket = self.extrude(name, pocket_outline, operation='cut', direction=direction, depth=depth, scope=[host])
        for label, colour, pieces in (('A', colors[0], pieces_a), ('B', colors[1], pieces_b)):
            for index, piece in enumerate(pieces, 1):
                if gap > 0:
                    piece = piece.buffer(-gap / 2., join_style=2)
                for part in polygons_of(piece):
                    loop_list = loops(part)
                    if not loop_list:
                        continue
                    piece_name = f'{name}_{label}{index}'
                    segments = [('line', a, b) for loop in loop_list for a, b in zip(loop, loop[1:] + loop[:1])]
                    profile = self.outline(piece_name + '_Outline', plane, segments)
                    body = self.extrude(piece_name, profile, operation='new', direction=direction, depth=depth)
                    self.appearance(body, colour)
                    break
        return pocket

    def _pattern_numbers(self, name, pattern):
        """The sizes of a pattern; one that is missing or no number is named (29.12.2026: 'N5: course' was all)."""
        from .shape_patterns import lacking
        short = lacking(pattern)
        if short:
            raise ProgramError('INVALID_PATTERN', f"'{name}': {short}", component=name)
        numbers = {'kind': pattern['kind']}
        for key, value in pattern.items():
            if key != 'kind':
                try:
                    numbers[key] = float(scalar(value).evaluate(self.values))
                except ProgramError as exc:
                    raise ProgramError(exc.code, f"'{name}': {key} of the pattern is a number", component=name) from None
        return numbers

    def _region_points(self, name, region):
        """[(u, v), ...] of a region given as a box (u0, v0, u1, v1), as relief takes it, or as a polygon. The MCP check
        of 6.46.0rc58 passed the box of a relief to pattern_inlay and got a TypeError instead of an answer."""
        try:
            values = list(region)
            if len(values) == 4 and not any(isinstance(v, (list, tuple)) for v in values):
                u0, v0, u1, v1 = [float(scalar(v).evaluate(self.values)) for v in values]
                return [(u0, v0), (u1, v0), (u1, v1), (u0, v1)]
            points = [tuple(float(scalar(v).evaluate(self.values)) for v in point) for point in values]
        except (ProgramError, TypeError, ValueError):
            points = []
        if len(points) < 3 or any(len(point) != 2 for point in points):
            raise ProgramError('INVALID_PATTERN', 'region is a box (u0, v0, u1, v1) or a polygon [(u, v), ...] of three '
                               'or more points in plane coordinates', component=name)
        return points

    def print_settings(self, target, *, down=None, supports=None, brim_mm=None, min_wall_mm=None):
        """How export_model prints the body of a component.

        down: the direction (model coordinates) that goes onto the bed, e.g. (0, -1, 0); without it the
        orientation is chosen from the flat faces (contact area, overhangs, height). supports: 'tree',
        'normal' or 'none'; brim_mm: a brim of that width. min_wall_mm: analyze warns (WALL_TOO_THIN) when a cut leaves
        a thinner wall in the draft of the body. Changes no geometry and rebuilds
        nothing.
        """
        name = target.name if isinstance(target, Component) else identifier(target)
        rule = {}
        if down is not None:
            rule['down'] = self._print_down(down)
        if supports is not None:
            if supports not in ('tree', 'normal', 'none'):
                raise ProgramError('INVALID_PRINT', "supports is 'tree', 'normal' or 'none'")
            rule['supports'] = supports
        if brim_mm is not None:
            value = float(scalar(brim_mm).evaluate(self.values))
            if not 0 <= value <= 50:
                raise ProgramError('INVALID_PRINT', 'brim_mm is 0 to 50')
            rule['brim_mm'] = value
        if min_wall_mm is not None:
            value = float(scalar(min_wall_mm).evaluate(self.values))
            if not 0 < value <= 50:
                raise ProgramError('INVALID_PRINT', 'min_wall_mm is above 0 and at most 50')
            rule['min_wall_mm'] = value
        self.print_rules['settings'][name] = {**self.print_rules['settings'].get(name, {}), **rule}

    def _print_down(self, down):
        """The direction a print rule turns onto the bed, in model coordinates: three numbers, not all zero."""
        try:
            values = [float(scalar(v).evaluate(self.values)) for v in down]
            assert len(values) == 3 and math.sqrt(sum(v * v for v in values)) > 1e-9
        except Exception as exc:
            raise ProgramError('INVALID_PRINT', 'down is a direction (x, y, z) in model coordinates') from exc
        return values

    def print_group(self, name, members, *, down=None):
        """Print several components as one multi-colour object (an AMS plate): model.print_group('Hazard insert',
        [yellow, black]). down as in print_settings, for the group as a whole."""
        label = str(name).strip()
        names = [item.name if isinstance(item, Component) else identifier(item) for item in members]
        if not label or len(label) > 64 or not names:
            raise ProgramError('INVALID_PRINT', 'print_group takes a name and a list of components')
        group = {'name': label, 'components': names}
        if down is not None:
            group['down'] = self._print_down(down)
        self.print_rules['groups'].append(group)

    def print_option(self, name, members, *, replaces=(), plate=None, down=None):
        """Components printed instead of others as one object, on a plate of their own named OPTION: model.print_option(
        'Door_AMS', [door_ams, emblem_ams], replaces=['Door', 'Emblem']). Options with the same plate share one
        OPTION plate (two objects of one variant, plate='AMS'). replaces may name bodies of other parts of an
        assembly: the plate label names them. down as in print_group, for the object as a whole (without it the
        orientation is chosen as for any object)."""
        label = str(name).strip()
        names = [item.name if isinstance(item, Component) else identifier(item) for item in members]
        replaced = [item.name if isinstance(item, Component) else identifier(item) for item in replaces]
        if not label or len(label) > 64 or not names:
            raise ProgramError('INVALID_PRINT', 'print_option takes a name and a list of components')
        rule = {'name': label, 'components': names, 'replaces': replaced}
        if plate is not None:
            shared = str(plate).strip()
            if not shared or len(shared) > 64:
                raise ProgramError('INVALID_PRINT', 'plate of print_option is a name of at most 64 characters')
            rule['plate'] = shared
        if down is not None:
            rule['down'] = self._print_down(down)
        self.print_rules['options'].append(rule)

    def include(self, path, prefix='', *, only=None, parameters=None):
        """Run a shared program file inside this one: its components become components
        of this part, named with prefix; answers what the file defines (functions, components, numbers) as attributes.

        path: absolute, or relative to the folder of this program's file. Inside the file names go without the prefix.
        only: keep just these components of the file and what they are built from. parameters {name: value} replace
        model.parameter declarations of the file by numbers or expressions of this program; the others become parameters
        of this part. The part keeps the text of the file: get_model_context says INCLUDE_CHANGED when the file is newer,
        an edit of the part (the same program) takes it.
        """
        from .program_include import include
        return include(self, path, prefix, only=only, parameters=parameters)

    def only(self, components):
        """Drop every component made so far that the named ones do not need; what a dropped one consumed is free again."""
        from .program_include import keep_only
        keep_only(self, components if isinstance(components, (list, tuple)) else [components])

    def folder(self, path, components=None):
        """Folders of the FeatureManager tree (6.46.0rc66). model.folder('Body'): the components made after this line
        go into the folder Body, until the next model.folder; model.folder('Wheels/Front'): the subfolder Front of
        Wheels; model.folder(None) ends the folder. model.folder('Lamps', [lamp_l, 'LampR']): those components go into
        Lamps wherever they are made (a list wins over a section). A component outside every folder follows the
        components that use it when they share one folder. The tree follows the program: the components of a folder
        that do not follow one another make pieces Name, Name (2) (FOLDER_SPLIT). Folders change no geometry, and an
        edit that changes only them rebuilds nothing."""
        from .shape_folders import parse_path
        names = parse_path(path)
        line = program_lines()[0]
        for name in names or ():
            self.folder_lines.setdefault(name, line)
        if components is None:
            self._folder = names
            return None
        if names is None:
            raise ProgramError('INVALID_FOLDER', 'model.folder(None) takes no components: it ends the folder')
        if not isinstance(components, Sequence) or isinstance(components, (str, bytes)):
            raise ProgramError('INVALID_FOLDER', "components is a list of components or their names: "
                               "model.folder('Lamps', [lamp_l, 'LampR'])")
        listed = [item.name if isinstance(item, Component) else identifier(item) for item in components]
        if not listed:
            raise ProgramError('INVALID_FOLDER', 'model.folder with a list needs at least one component')
        self.folder_lists.append((names, listed, line))
        return None

    def accept_warning(self, code, *, component=None, min_gap_mm=None, warning_id=None, reason=None):
        """Accept a known, harmless warning: it leaves warnings and is listed in accepted_warnings.

        model.accept_warning('NEAR_COINCIDENT_CUT', component='SillGroove', min_gap_mm=0.1) accepts the
        skins that cutter leaves when they are at least 0.1 mm thick; warning_id accepts one exact warning.
        """
        if not isinstance(code, str) or not re.fullmatch(r'[A-Z][A-Z0-9_]{2,63}', code):
            raise ProgramError('INVALID_ACCEPT', 'accept_warning needs a warning code such as NEAR_COINCIDENT_CUT')
        rule = {'code': code}
        if component is not None:
            rule['component'] = component.name if isinstance(component, Component) else identifier(component)
        if min_gap_mm is not None:
            rule['min_gap_mm'] = float(scalar(min_gap_mm).evaluate(self.values))
        if warning_id is not None:
            if not isinstance(warning_id, str) or not warning_id:
                raise ProgramError('INVALID_ACCEPT', 'warning_id is the warning_id string of a warning')
            rule['warning_id'] = warning_id
        if reason is not None:
            rule['reason'] = str(reason)[:200]
        if len(self.accepted_warnings) >= 256:
            raise ProgramError('INVALID_ACCEPT', 'At most 256 accepted warnings')
        self.accepted_warnings.append(rule)

    def parameter(self, name, value, *, unit="mm"):
        identifier(name)
        if name in self.parameters:
            raise ProgramError("DUPLICATE_PARAMETER", name)
        if unit not in {"mm", "ratio"}:
            raise ProgramError("UNSUPPORTED_UNIT", "Parameters use mm or ratio")
        try:
            original = scalar(value).evaluate({})
        except KeyError as exc:
            raise ProgramError('INVALID_PARAMETER', f"parameter '{name}' takes a number, not a value made of parameter "
                               f"{exc}: write {name} = ... in the program without model.parameter, it follows the "
                               'parameters it is made of', parameter=name) from None
        actual = scalar(self.overrides.get(name, original)).evaluate({})
        self.parameters[name] = {"value": actual, "default": original, "unit": unit}
        # Errors about a parameter name its program line.
        self.parameter_lines[name] = program_lines()[0]
        return Expr("parameter", (name,))

    def value(self, expression):
        def record(expr):
            if not isinstance(expr,Expr): return
            if expr.op=='parameter': self.evaluated_parameters.add(expr.args[0])
            else:
                for arg in expr.args: record(arg)
        record(expression)
        return scalar(expression).evaluate(self.values)

    @property
    def values(self):
        return {k: v["value"] for k, v in self.parameters.items()}

    def sin(self, value):
        return Expr("sin", (scalar(value),))

    def cos(self, value):
        return Expr("cos", (scalar(value),))

    def sqrt(self, value):
        return Expr("sqrt", (scalar(value),))

    def _add(self, name, kind, **geometry):
        identifier(name)
        if name in self._names:
            raise ProgramError("DUPLICATE_COMPONENT", name)
        if len(self.nodes) >= self.MAX_COMPONENTS:
            raise ProgramError(
                "PROGRAM_LIMIT", f"Shape component limit exceeded: attempted {len(self.nodes) + 1}, "
                f"maximum {self.MAX_COMPONENTS}.", limit_kind="shape_components",
                existing_components=len(self.nodes), attempted_components=len(self.nodes) + 1,
                max_components=self.MAX_COMPONENTS, component=name, component_kind=kind)
        self._names.add(name)
        self._kinds[name] = kind
        self._outputs[name] = output_of(kind, geometry)
        self.nodes.append({"id": name, "kind": kind, "geometry": geometry})
        self.lines[name] = program_lines()
        if self._folder:
            self.folder_placed[name] = self._folder
        return Component(name)

    def _axis_options(self, axis, origin, center_xz, *, signed=False):
        """Optional construction axis and origin; defaults add nothing to the stored geometry."""
        options = {}
        if build_axis(axis, signed=signed) != 'Y':
            options['axis'] = axis
        if origin is not None:
            if any(scalar(v).op != 'literal' or scalar(v).args[0] != 0 for v in center_xz):
                raise ProgramError('INVALID_POINT', 'Use either origin or center_xz, not both')
            options['origin'] = vector(origin)
        elif axis != 'Y' and any(scalar(v).op != 'literal' or scalar(v).args[0] != 0 for v in center_xz):
            raise ProgramError('INVALID_POINT', 'center_xz belongs to the default Y axis; use origin with axis')
        return options

    def _recipe(self, name, prefix, default):
        """A saved component keeps its native recipe; recipe ids are namespaced by kind."""
        stored = self._recipe_versions.get(name)
        return stored if isinstance(stored, str) and stored.startswith(prefix) else default

    def sectioned_solid(self, name, sections, *, center_xz=(0, 0), axis='Y', origin=None, spans='smooth'):
        """Create an elliptical solid from (height, radius, radius) stations along an axis.

        Default axis Y: sections are (y, rx, rz). Axis X: (x, ry, rz). Axis Z: (z, rx, ry).
        A section may also carry the offset of its centre in the same two cross directions,
        (height, ra, rb, ca, cb): a leaning or curved axis. spans='linear' joins neighbouring
        sections with ruled faces instead of one smooth loft; spans='auto' builds one smooth loft
        and, when SolidWorks rejects it, smooth pieces split at the spans that fail, joined in one body.
        """
        if not 2 <= len(sections) <= MAX_STATIONS or any(len(s) not in (3, 5) for s in sections):
            raise ProgramError("INVALID_SECTIONS", f"Use 2-{MAX_STATIONS} (height, radius, radius) sections, optionally "
                               "(height, radius, radius, centre offset, centre offset)")
        if len(center_xz) != 2:
            raise ProgramError("INVALID_POINT", "center_xz must contain two numbers")
        if spans not in {'smooth', 'linear', 'auto'}:
            raise ProgramError('INVALID_SPANS', "spans must be 'smooth', 'linear' or 'auto'")
        stored = self._recipe_versions.get(name)
        if any(len(s) == 5 for s in sections) and stored not in (None, 'rational_quarters_v2'):
            raise ProgramError('INVALID_SECTIONS', 'Centre offsets need the current section recipe; '
                               'rebuild this component under a new name')
        options = self._axis_options(axis, origin, center_xz)
        # Two sections are one ruled span already; the flag would only add native features.
        if spans in {'linear', 'auto'} and len(sections) > 2:
            options['spans'] = spans
        return self._add(name, "sectioned_solid",
                         sections=[tuple(scalar(v) for v in s) for s in sections],
                         center_xz=tuple(scalar(v) for v in center_xz),
                         profile_representation=(stored if stored in SECTION_RECIPES
                                                 else 'rational_quarters_v2'), **options)

    def loft(self, name, sections, *, axis='Z', origin=(0, 0, 0), spans='linear'):
        """Loft through sections with the same number of corners; corner k joins corner k.

        sections: [{'at': height, 'points': [(a, b), ...]}, ...], 2-64 sections of 3-64 points each,
        heights along axis from origin strictly increasing; (a, b) are the two cross directions of
        the axis in alphabetical order (Z: X, Y; Y: X, Z; X: Y, Z), relative to origin. Or outlines
        [model.outline, ...] on planes of their own (no axis and origin), with arcs and splines: segment k of one
        is joined with segment k of the next, all run the same way round, and a circle takes the corners of its
        neighbour (a round to square duct); they are consumed. spans='linear' joins neighbouring sections with
        ruled faces (a tapering duct, a quad vent); 'smooth' makes one smooth loft through all of them.
        """
        identifier(name)
        if not isinstance(sections, (list, tuple)) or not 2 <= len(sections) <= MAX_STATIONS:
            raise ProgramError('INVALID_SECTIONS', f'loft needs 2-{MAX_STATIONS} sections', component=name)
        if spans not in {'linear', 'smooth'}:
            raise ProgramError('INVALID_SPANS', "spans must be 'linear' or 'smooth'", component=name)
        build_axis(axis)
        if any(isinstance(section, (str, Component)) for section in sections):
            if not all(isinstance(section, (str, Component)) for section in sections) or axis != 'Z' or \
                    any(self._number(v) != 0 for v in origin):
                raise ProgramError('INVALID_SECTIONS', f"loft '{name}': outlines lie on planes of their own: give only outlines, "
                                   'without axis and origin', component=name)
            from .shape_lofts import loft
            return loft(self, name, sections, spans)
        parsed = []
        for index, section in enumerate(sections):
            if not isinstance(section, dict) or set(section) != {'at', 'points'}:
                raise ProgramError('INVALID_SECTIONS', f"loft '{name}', section {index+1}: use {{'at': height, "
                                   "'points': [(a, b), ...]}", component=name, station=index+1)
            points = section['points']
            if (not isinstance(points, (list, tuple)) or not 3 <= len(points) <= 64 or
                    any(not isinstance(q, (list, tuple)) or len(q) != 2 for q in points)):
                raise ProgramError('INVALID_PROFILE', f"loft '{name}', section {index+1}: use 3-64 (a, b) points",
                                   component=name, station=index+1)
            parsed.append((scalar(section['at']), [tuple(scalar(v) for v in q) for q in points]))
        if len({len(points) for _, points in parsed}) != 1:
            raise ProgramError('INVALID_SECTIONS', f"loft '{name}': every section needs the same number of points "
                               '(vertex k of one section joins vertex k of the next)', component=name)
        options = {} if axis == 'Z' else {'axis': axis}
        origin = vector(origin)
        if any(v.op != 'literal' or v.args[0] != 0 for v in origin):
            options['origin'] = origin
        if spans == 'linear' and len(parsed) > 2:
            options['spans'] = 'linear'
        elif spans == 'smooth' and len(parsed) > 2:
            options['spans'] = 'smooth'
        return self._add(name, 'loft', sections=parsed, **options)

    def half_space(self, name, point, normal, *, size=None):
        """A solid slab filling the side of the plane through point that normal points to.

        A size x size square on the plane, size deep along normal; combine it as a difference to cut
        a body by the plane (model.plane_cut does both). normal is a constant direction; point may use
        parameters. Natively one prism and one placement, no helper geometry.

        size=None (the default): the slab covers what it cuts. compile()
        makes it 2 x (the distance from point to the farthest corner of the drafted box of its targets) + 10 mm and
        writes that into the slab, so the native cut is the same. Up to 6.46.0rc55 the default was a 60 mm square
        around point: bodies farther than 30 mm from it kept their far side without a word.
        """
        identifier(name)
        if len(name) > 42:
            raise ProgramError('INVALID_NAME', 'half_space names use at most 42 characters', component=name)
        if size is not None and (isinstance(size, bool) or not isinstance(size, (int, float, Expr))):
            raise ProgramError('INVALID_NUMBER', 'half_space size is a number of mm or None (sized to its target)',
                               component=name)
        direction = vector(normal)
        if any(v.op != 'literal' for v in direction):
            raise ProgramError('INVALID_DIRECTION', 'half_space normal must be a constant vector', component=name)
        nx, ny, nz = (v.args[0] for v in direction)
        length = math.sqrt(nx * nx + ny * ny + nz * nz)
        if length < 1e-12:
            raise ProgramError('INVALID_DIRECTION', 'half_space normal must be nonzero', component=name)
        nx, ny, nz = nx / length, ny / length, nz / length
        # A provisional 60 mm until compile() knows the box of the target.
        side = scalar(AUTO_SLAB_MM if size is None else size)
        half = side / 2
        slab = self.prism(name + '_Slab', [(-half, -half), (half, -half), (half, half), (-half, half)], side,
                          center=(0, 0, half), axis='Z')
        self._half_spaces[name] = {'point': vector(point), 'normal': (nx, ny, nz), 'slab': name + '_Slab',
                                   'size': None if size is None else side, 'target': None}
        # Extrinsic X then Y rotation that turns local +Z onto the normal.
        rx = -math.asin(max(-1., min(1., ny)))
        ry = math.atan2(nx, nz) if math.hypot(nx, nz) > 1e-12 else 0.
        rotation = tuple(0. if abs(v) < 1e-12 else v for v in (rx, ry, 0.))
        point = vector(point)
        if all(v == 0. for v in rotation) and all(p.op == 'literal' and p.args[0] == 0 for p in point):
            raise ProgramError('INVALID_DIRECTION', 'half_space through the origin along +Z: use a nonzero point '
                               'or build the prism directly', component=name)
        return self.place(name, [slab], frame=self.frame(origin=point, rotation=rotation))

    def plane_cut(self, name, component, point, normal, *, size=None):
        """Cut away the side of the plane through point that normal points to: a difference with a half_space.

        size=None (the default): the cutter covers the whole component on that side (R-01); a number keeps a
        size x size square around point, and analyze warns PLANE_CUT_PARTIAL when the component reaches past it.
        """
        cutter = self.half_space(name + '_Cut', point, normal, size=size)
        self._half_spaces[name + '_Cut']['target'] = component.name if isinstance(component, Component) else component
        return self.combine(name, [component, cutter], operation='difference')

    def tube(self, name, points, radius):
        """Create a circular native sweep along a spatial interpolating path."""
        if not 2 <= len(points) <= MAX_STATIONS:
            # The refusal names the tube and the count.
            raise ProgramError("INVALID_PATH", f"tube '{name}': {len(points)} path points; use 2-{MAX_STATIONS} spatial path "
                               "points", component=name, kind='tube', points=len(points))
        points = tuple(vector(p) for p in points)
        options = {}
        if len(points) == 2:
            # A straight tube is an analytic cylinder. Parts saved before this recipe keep the sweep.
            recipe = self._recipe(name, 'tube_', 'tube_cylinder_v3')
            if recipe != 'tube_sweep_v1':
                options['recipe'] = recipe
        else:
            options.update(self._path_recipe(name))
        self._add(name, "tube", points=points, radius=scalar(radius), **options)
        return Component(name, points[0], points[-1])

    def pipe(self, name, points, radius, bend_radius):
        """A tube along straight runs through points with every corner rounded by an arc of bend_radius tangent to
        both runs: one sweep along lines and arcs, exact bends instead of
        a spline: natively cylinders and tori. bend_radius must exceed radius
        (BEND_RADIUS_TOO_SMALL); a bend must fit its runs (PIPE_BEND_TOO_LONG). path_point and path_tangent work on
        it as on a tube."""
        from .shape_pipe import pipe_segments
        if not 2 <= len(points) <= MAX_STATIONS:
            raise ProgramError('INVALID_PATH', f"pipe '{name}': {len(points)} points; use 2-{MAX_STATIONS} corner points",
                               component=name, kind='pipe', points=len(points))
        points = tuple(vector(p) for p in points)
        radius, bend = scalar(radius), scalar(bend_radius)
        r, b = float(radius.evaluate(self.values)), float(bend.evaluate(self.values))
        if not b > r:
            raise ProgramError('BEND_RADIUS_TOO_SMALL', f"pipe '{name}': bend_radius {b:g} must exceed the pipe radius "
                               f'{r:g}', component=name, bend_radius=b, radius=r)
        try:
            pipe_segments([[float(scalar(v).evaluate(self.values)) for v in p] for p in points], b)
        except ValueError as exc:
            code, message, details = exc.args
            raise ProgramError(code, f"pipe '{name}': {message}", component=name, **details) from None
        if len(points) == 2:
            recipe = self._recipe(name, 'tube_', 'tube_cylinder_v3')
        else:
            # A pipe saved before 6.46.0rc68 keeps its equation curves, whose faces are splines.
            recipe = self._recipe(name, 'pipe_', 'pipe_lines_v2')
            recipe = recipe if recipe == 'pipe_lines_v2' else recipe[len('pipe_'):]
        options = {} if recipe in ('tube_sweep_v1', 'path_v1') else {'recipe': recipe}
        self._add(name, 'tube', points=points, radius=radius, bend_radius=bend, **options)
        return Component(name, points[0], points[-1])

    def helix(self, name, radius, pitch, turns, wire_radius, *, center=(0, 0, 0), axis='Y', handed='right',
              start_deg=0):
        """A coil: a circle of wire_radius swept along a helix of radius about axis through center, climbing pitch
        per turn for turns turns. The helix is one exact equation curve;
        handed='left' turns the other way. Turns that touch (2 x wire_radius >= pitch) are refused."""
        if axis not in ('X', 'Y', 'Z') or handed not in ('right', 'left'):
            raise ProgramError('INVALID_HELIX', "axis is 'X', 'Y' or 'Z'; handed is 'right' or 'left'", component=name)
        values = {key: float(scalar(value).evaluate(self.values)) for key, value in
                  (('radius', radius), ('pitch', pitch), ('turns', turns), ('wire', wire_radius),
                   ('start', start_deg))}
        if not (values['radius'] > 0 and values['pitch'] > 0 and 0 < values['turns'] <= 200 and values['wire'] > 0):
            raise ProgramError('INVALID_HELIX', f"helix '{name}': radius, pitch and wire_radius are positive, turns 0-200",
                               component=name)
        if values['wire'] >= values['radius']:
            raise ProgramError('INVALID_HELIX', f"helix '{name}': wire_radius {values['wire']:g} must be smaller than "
                               f"the helix radius {values['radius']:g}", component=name)
        if 2 * values['wire'] >= values['pitch']:
            raise ProgramError('COIL_TURNS_TOUCH', f"helix '{name}': the turns touch (2 x wire_radius "
                               f"{2 * values['wire']:g} >= pitch {values['pitch']:g})", component=name)
        return self._helix_node(name, values, center, axis, handed, scalar(wire_radius))

    def _cosmetic_thread(self, name, host, *, radius, pitch, length, depth, center, axis, internal):
        """The node of thread(profile='cosmetic'): a SolidWorks cosmetic thread on the round edge of host of radius
        on the axis through center (the nearest one), length long; its diameter is radius - depth (external, the
        minor diameter) or radius + depth (internal, the major one). A helper: no body; returns host."""
        identifier(name)
        host_key = self._host(host)
        if axis not in ('X', 'Y', 'Z'):
            raise ProgramError('INVALID_THREAD', f"thread '{name}': axis is 'X', 'Y' or 'Z'", component=name)
        values = {key: float(scalar(value).evaluate(self.values)) for key, value in
                  (('radius', radius), ('pitch', pitch), ('length', length), ('depth', depth))}
        if not all(value > 0 for value in values.values()) or (not internal and values['depth'] >= values['radius']):
            raise ProgramError('INVALID_THREAD', f"thread '{name}': radius, pitch, length and depth are positive and an "
                               'external depth is below the radius', component=name)
        self._add(name, 'cosmetic_thread', seeds=[host_key], roles={'host': 0}, **values, axis=axis,
                  center=[float(scalar(v).evaluate(self.values)) for v in vector(center)], internal=bool(internal))
        return host

    def _helix_node(self, name, values, center, axis, handed, wire, section=None):
        """The tube node of a helix: its exact path and, by default, a circle of wire swept along it; section
        [(radial, along), ...] mm is a polygon instead, in the plane normal to the helix at its start (radial: away
        from the axis, along: the binormal, close to the axis), the profile of a 60-degree thread."""
        center = vector(center)
        geometry = {'radius': values['radius'], 'pitch': values['pitch'], 'turns': values['turns'],
                    'center': [float(scalar(v).evaluate(self.values)) for v in center], 'axis': axis,
                    'handed': handed, 'start_deg': values['start']}
        from .shape_pipe import helix_point
        start, end = helix_point(geometry, 0.), helix_point(geometry, 1.)
        extra = {'section': [[float(a), float(b)] for a, b in section]} if section is not None else {}
        self._add(name, 'tube', points=(tuple(scalar(v) for v in start), tuple(scalar(v) for v in end)),
                  radius=wire, helix=geometry, **extra)
        return Component(name, tuple(scalar(v) for v in start), tuple(scalar(v) for v in end))

    def thread(self, name, host, *, radius, pitch, length, depth, center=(0, 0, 0), axis='Y', internal=False,
               handed='right', profile='round', starts=1, play=0, lead_in=0):
        """A thread on host (H-20): along a helix of radius (the surface of the rod, or of the hole with
        internal=True) over length from center along axis, depth deep, joined to host (external) or cut from it
        (internal). profile 'round': a coil of wire radius depth (a knuckle thread, kind to the printer); 'v60': the
        60-degree flanks of a metric thread with a crest flat of pitch/8, swept along the helix; 'cosmetic': no
        geometry, a SolidWorks cosmetic thread on the round edge of host at center (for drawings), the host stays
        as it is and is returned.

        starts: so many threads side by side (a quick thread); pitch stays the distance from ridge to ridge, one turn
        climbs starts x pitch. play: the gap to the thread of the same numbers it runs in, all round the profile; give
        it to one of the two, usually the nut. lead_in: mm of a cone at both ends (or a pair, 0 for an end at a head)
        that starts the thread and takes its protruding end away."""
        if profile not in ('round', 'v60', 'cosmetic'):
            raise ProgramError('INVALID_THREAD', f"thread '{name}': profile is 'round', 'v60' or 'cosmetic'",
                               component=name)
        if isinstance(starts, bool) or not isinstance(starts, int) or not 1 <= starts <= 8:
            raise ProgramError('INVALID_THREAD', f"thread '{name}': starts is 1 to 8", component=name)
        cones = lead_in if isinstance(lead_in, (list, tuple)) else (lead_in, lead_in)
        if len(cones) != 2:
            raise ProgramError('INVALID_THREAD', f"thread '{name}': lead_in is a length or a pair (at center, at the far end)",
                               component=name)
        cones = [float(scalar(v).evaluate(self.values)) for v in cones]
        gap = float(scalar(play).evaluate(self.values))
        if starts > 1 or gap or any(cones):
            from .shape_threads import wide_thread
            return wide_thread(self, name, host, radius=radius, pitch=pitch, length=length, depth=depth, center=center,
                               axis=axis, internal=internal, handed=handed, profile=profile, starts=starts, play=gap,
                               cones=cones)
        if profile == 'cosmetic':
            return self._cosmetic_thread(name, host, radius=radius, pitch=pitch, length=length, depth=depth,
                                         center=center, axis=axis, internal=internal)
        step = float(scalar(pitch).evaluate(self.values))
        if not step > 0:
            raise ProgramError('INVALID_THREAD', f"thread '{name}': pitch is positive", component=name)
        turns = float(scalar(length).evaluate(self.values)) / step
        if profile == 'round':
            coil = self.helix(name + '_Coil', radius, pitch, turns, depth, center=center, axis=axis, handed=handed)
            return self.combine(name, [host, coil], operation='difference' if internal else 'union')
        values = {key: float(scalar(value).evaluate(self.values)) for key, value in
                  (('radius', radius), ('pitch', pitch), ('depth', depth))}
        if axis not in ('X', 'Y', 'Z') or handed not in ('right', 'left'):
            raise ProgramError('INVALID_HELIX', "axis is 'X', 'Y' or 'Z'; handed is 'right' or 'left'", component=name)
        if not (values['radius'] > 0 and values['pitch'] > 0 and values['depth'] > 0 and 0 < turns <= 200):
            raise ProgramError('INVALID_THREAD', f"thread '{name}': radius, pitch, length and depth are positive, at most "
                               '200 turns', component=name)
        # The flanks meet the surface a little inside it (overlap), so the union or cut never ends on its faces.
        overlap = min(.05 * values['depth'], .05)
        crest = values['pitch'] / 8.
        half = crest / 2. + (values['depth'] + overlap) * math.tan(math.radians(30.))
        if 2 * half >= values['pitch'] or (not internal and values['depth'] >= values['radius']):
            raise ProgramError('THREAD_FLANKS_TOUCH', f"thread '{name}': a 60-degree profile {values['depth']:g} mm deep "
                               f"is {2 * half:g} mm wide at its root, not below the pitch {values['pitch']:g}: make it "
                               f"at most {(values['pitch'] * 7 / 8) / (2 * math.tan(math.radians(30.))) - overlap:.3g} mm "
                               'deep', component=name)
        section = [(-overlap, -half), (-overlap, half), (values['depth'], crest / 2.), (values['depth'], -crest / 2.)]
        coil = self._helix_node(name + '_Coil', {**values, 'turns': turns, 'start': 0.}, center, axis, handed,
                                scalar(values['depth']), section=section)
        return self.combine(name, [host, coil], operation='difference' if internal else 'union')

    def _path_recipe(self, name):
        """New interpolated paths draw each segment in the direction SolidWorks solves without a warning."""
        recipe = self._recipe(name, 'path_', 'path_chord_v2')
        return {} if recipe == 'path_v1' else {'recipe': recipe}

    def dome(self, name, radius, height, *, center=(0, 0, 0), axis='Y'):
        """Create a spherical cap; center is the center of its flat base, axis points to its apex. radius=(a, b): an
        oval base, half sizes along the two other axes in the order of the alphabet (Y: X, Z), a round cap of the
        larger one (<name>_Round) scaled across."""
        if isinstance(radius, (list, tuple)):
            from .shape_constructors import oval_dome
            return oval_dome(self, name, radius, height, center, axis)
        options = {'axis': axis} if build_axis(axis, signed=True) != 'Y' else {}
        return self._add(name, "dome", radius=scalar(radius),
                         height=scalar(height), center=vector(center), **options)

    def ellipsoid(self, name, radii, *, center=(0, 0, 0), approximate=False):
        """Use exact constant aspect, or opt into a native guided approximation."""
        if not isinstance(approximate, bool):
            raise ProgramError('INVALID_APPROXIMATION', 'approximate must be a boolean')
        options = {'approximate': True} if approximate else {}
        return self._add(name, 'ellipsoid', radii=vector(radii), center=vector(center), **options)

    def rounded_prism(self, name, width, height, depth, corner_radius, *, center=(0, 0, 0), axis='Z'):
        """Extrude a rounded rectangle symmetrically along an axis.

        Axis Z (default): width along X, height along Y. Axis Y: width X, height Z.
        Axis X: width Z, height Y. corner_radius = min(width, height)/2 gives a slot
        (stadium) with true cylindrical ends, or a cylinder when width == height.
        """
        options = {'axis': axis} if build_axis(axis) != 'Z' else {}
        options.update(self._prism_recipe(name))
        return self._add(name,'rounded_prism',width=scalar(width),height=scalar(height),
                         depth=scalar(depth),corner_radius=scalar(corner_radius),center=vector(center),
                         **options)

    def _prism_recipe(self, name):
        """New prisms are swept profiles without equation-manager entries; saved ones stay extrusions."""
        recipe = self._recipe(name, 'prism_', 'prism_sweep_v2')
        return {} if recipe == 'prism_extrude_v1' else {'recipe': recipe}

    def prism(self, name, points, depth, *, center=(0, 0, 0), axis='Z'):
        """Extrude a closed polygon symmetrically along an axis.

        points are (a, b) pairs relative to center in the profile plane; the outline closes
        itself. Axis Z (default): a along X, b along Y. Axis Y: a along X, b along Z.
        Axis X: a along Z, b along Y.
        """
        if not isinstance(points, (list, tuple)) or not 3 <= len(points) <= 64 or any(
                not isinstance(q, (list, tuple)) or len(q) != 2 for q in points):
            count = len(points) if isinstance(points, (list, tuple)) else None
            raise ProgramError('INVALID_PROFILE', f"prism '{name}': use 3-64 (a, b) outline points" +
                               (f' ({count} given)' if count is not None else ''), component=name, kind='prism',
                               **({'points': count} if count is not None else {}))
        options = {'axis': axis} if build_axis(axis) != 'Z' else {}
        options.update(self._prism_recipe(name))
        return self._add(name, 'prism', points=[tuple(scalar(v) for v in q) for q in points],
                         depth=scalar(depth), center=vector(center), **options)

    def _edge_selector(self, edges):
        """Edge sets that do not depend on native face numbering."""
        if edges == 'all':
            return {'all': True}
        from .shape_edges import SELECTORS, planar_loop
        if isinstance(edges, dict) and set(edges) == {'planar_loop'}:
            return {'planar_loop': planar_loop(edges['planar_loop'])}
        if isinstance(edges, dict) and len(edges) == 1 and next(iter(edges)) in {'between', 'faces_between'}:
            key = next(iter(edges))
            pair = edges[key]
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ProgramError('INVALID_EDGES', f'{key} names two components')
            names = [c.name if isinstance(c, Component) else c for c in pair]
            if names[0] == names[1] or any(n not in self._names for n in names):
                raise ProgramError('INVALID_EDGES', f'{key} needs two distinct existing components')
            return {key: names}
        raise ProgramError('INVALID_EDGES', SELECTORS)

    def _edge_feature(self, kind, name, component, size, edges, full_round=False, along=None):
        from .shape_edges import chamfer_geometry, fillet_geometry
        seeds = self._seeds([component])
        selector = self._edge_selector(edges)
        if 'faces_between' in selector and kind != 'fillet':
            raise ProgramError('INVALID_EDGES', 'faces_between makes a face fillet; a chamfer uses edges')
        for owner in selector.get('between', []) + selector.get('faces_between', []):
            # The joined faces must have reached this body through its dependencies.
            if owner != seeds[0] and not self._descends(seeds[0], owner):
                raise ProgramError('INVALID_EDGES', f'{owner} is not part of {seeds[0]}')
        geometry = (fillet_geometry(name, size, selector, full_round, along) if kind == 'fillet' else
                    chamfer_geometry(name, size, selector))
        geometry.update({key: scalar(geometry[key]) for key in ('size', 'size2') if key in geometry})
        result = self._add(name, kind, seeds=seeds, **geometry, edges=selector)
        self._consumed[seeds[0]] = name
        return result

    def _descends(self, component, ancestor):
        node = next(n for n in self.nodes if n['id'] == component)
        seeds = node['geometry'].get('seeds') or []
        return ancestor in seeds or any(self._descends(seed, ancestor) for seed in seeds)

    def fillet(self, name, component, radius=None, *, edges='all', along=None, full_round=False):
        """Round selected edges with a native Fillet, on every body of the component; consumes it. radius=(r1, r2) grows
        from r1 at the low end of the edges to r2 at the high end along the axis along (default their longest way), as
        SolidWorks lets it: smoothly, with flat ends, half the way at the middle. full_round=True, without a radius, makes
        the flat end face of a plate (planar_loop) one round between its two long neighbours."""
        return self._edge_feature('fillet', name, component, radius, edges, bool(full_round), along)

    def chamfer(self, name, component, distance, *, edges='all'):
        """Bevel selected edges with a native Chamfer, on every body of the component; consumes it. distance=(a, b) with
        planar_loop: a on the flat face and b down its walls; with between: a on the faces of the first component and b on
        those of the second; (d, d) with any edges, for those whose faces turn by 45 degrees or less."""
        return self._edge_feature('chamfer', name, component, distance, edges)

    def face_anchor(self, host, *, origin, direction):
        """First positive ray hit; a native plane follows the actual host face."""
        key = self._seeds([host])[0]
        direction = vector(direction)
        if any(v.op != 'literal' for v in direction):
            raise ProgramError('ANCHOR_DIRECTION_DOMAIN', 'Anchor direction must be a constant vector')
        length = math.hypot(*resolve(direction, {}))
        if length < 1e-10:
            raise ProgramError('ANCHOR_DIRECTION_DOMAIN', 'Anchor direction must be nonzero')
        return FaceAnchor(key, vector(origin), tuple(scalar(v.args[0]/length) for v in direction))

    def anchored_extrude(self, name, anchor, profile, depth):
        """Extrude a circle/ellipse or rounded rectangle in a native anchor plane."""
        if not isinstance(anchor, FaceAnchor):
            raise ProgramError('INVALID_FACE_ANCHOR', 'Use model.face_anchor()')
        seeds = self._seeds([anchor.host])
        if not isinstance(profile, dict) or len(profile) != 1:
            raise ProgramError('INVALID_ANCHOR_PROFILE', 'Use {circle: radius}, {ellipse: (rx,ry)} or {rounded_rectangle: (width,height,radius)}')
        kind, values = next(iter(profile.items()))
        if kind == 'circle':
            values = [values]
        elif kind not in {'ellipse', 'rounded_rectangle'} or not isinstance(values, (list, tuple)) or len(values) != (2 if kind == 'ellipse' else 3):
            raise ProgramError('INVALID_ANCHOR_PROFILE', 'Unsupported profile or wrong profile dimensions')
        return self._add(name, 'anchored_extrude', seeds=seeds, origin=anchor.origin,
                         direction=anchor.direction, profile_kind=kind,
                         profile_values=[scalar(v) for v in values], depth=scalar(depth))

    def variable_tube(self, name, points, radii):
        """Loft circular stations normal to a native spatial centerline."""
        if not 2 <= len(points) <= MAX_STATIONS or len(points) != len(radii):
            raise ProgramError('INVALID_SECTIONS', f'Use 2-{MAX_STATIONS} points with one radius per point')
        points = tuple(vector(p) for p in points)
        self._add(name, 'variable_tube', points=points, radii=[scalar(r) for r in radii],
                  **(self._path_recipe(name) if len(points) > 2 else {}))
        return Component(name, points[0], points[-1])

    def frame(self, *, origin=(0, 0, 0), rotation=(0, 0, 0)):
        """Map local points/directions or place bodies; angles are radians."""
        return Frame(vector(origin), vector(rotation))

    def place(self, name, components, *, frame, keep=False):
        """Consume explicit components with native rotation and translation; keep=True leaves them where they are and
        makes a moved copy (natively Move/Copy; its numbers are those of the parameters now)."""
        if not isinstance(frame, Frame):
            raise ProgramError('INVALID_FRAME', 'Use model.frame()')
        if not isinstance(keep, bool):
            raise ProgramError('INVALID_FRAME', 'keep is True (the components stay, name is a moved copy) or False')
        items = [components] if isinstance(components, (str, Component)) else components
        seeds = self._seeds(items)
        if keep:
            from .shape_constructors import placed_copy
            self._add(name, 'pattern', **placed_copy(self, name, seeds, frame))
        else:
            self._add(name, 'place', seeds=seeds, origin=frame.origin, rotation=frame.rotation)
            self._consumed.update(dict.fromkeys(seeds, name))
        if len(items) == 1 and isinstance(items[0], Component) and items[0].start is not None:
            return Component(name, frame.point(items[0].start), frame.point(items[0].end))
        return Component(name)

    def _seeds(self, components, output='solid', argument='components'):
        """Names of existing, unconsumed components whose kind gives output ('solid' bodies, 'sheet' surface
        bodies, 'plane', 'outline' or 'curve', or a tuple of them); INVALID_COMPONENT_TYPE names the component of
        another kind."""
        if not isinstance(components, Sequence) or isinstance(components, (str, bytes)):
            raise ProgramError('INVALID_SEEDS',
                f'{argument} must be a sequence of components or names; use [seed] for one component',
                argument=argument)
        for index, component in enumerate(components):
            if not isinstance(component, (Component, str)):
                raise ProgramError('INVALID_SEEDS',
                    f'{argument}[{index}] must be a component or its name; for example [seed, "Other"]',
                    argument=argument, index=index)
        seeds = [c.name if isinstance(c, Component) else c for c in components]
        if not seeds or len(seeds) != len(set(seeds)):
            raise ProgramError('INVALID_SEEDS', 'Specify distinct existing components')
        if any(s not in self._names for s in seeds):
            missing = [s for s in seeds if s not in self._names]
            raise ProgramError('UNKNOWN_COMPONENT', 'Dependencies must already exist: ' + ', '.join(missing[:8]),
                               components=missing[:8])
        for seed in seeds:
            if seed in self._consumed:
                raise ProgramError('COMPONENT_CONSUMED',
                    f'{seed} is consumed by {self._consumed[seed]}; use that resulting component',
                    component=seed, consumed_by=self._consumed[seed])
            actual = self._outputs[seed]
            allowed = (output,) if isinstance(output, str) else tuple(output)
            if actual not in allowed:
                names = {'solid': 'a component with solid bodies', 'sheet': 'a surface (sheet)',
                         'plane': "a plane (model.plane) or 'Front', 'Top', 'Right'",
                         'outline': 'an outline (model.outline)', 'curve': 'a curve',
                         'region': 'a split region (model.split_region)', 'port': 'a port (model.port)'}
                wanted = ' or '.join(names[item] for item in allowed)
                raise ProgramError('INVALID_COMPONENT_TYPE',
                    f'{argument}: {seed} is a {self._kinds[seed]} ({actual}); {argument} takes {wanted}',
                    component=seed, argument=argument, kind=self._kinds[seed], output=actual,
                    expected=allowed[0] if len(allowed) == 1 else list(allowed))
        return seeds

    def _host(self, host, argument='host'):
        """The one live solid component a ray or projection reads; HOST_CONSUMED once a Boolean took it."""
        name = host.name if isinstance(host, Component) else host
        if isinstance(name, str) and name in self._consumed:
            raise ProgramError('HOST_CONSUMED',
                f'{argument}: {name} is consumed by {self._consumed[name]} and has no body of its own any more; '
                'use the resulting component, or refer to the host before the Boolean',
                component=name, consumed_by=self._consumed[name], argument=argument)
        return self._seeds([host], argument=argument)[0]

    # -----------------------------------------------------------------------------------------
    # Planes, outlines, curves, faces and extrudes
    # -----------------------------------------------------------------------------------------

    @staticmethod
    def _point_list(points, size, what, low=2, high=MAX_POINTS):
        if not isinstance(points, (list, tuple)) or not low <= len(points) <= high:
            raise ProgramError('INVALID_POINT', f'{what} needs {low} to {high} points' if low != high else
                               f'{what} needs {low} points')
        result = []
        for index, point in enumerate(points, start=1):
            if not isinstance(point, (list, tuple)) or len(point) != size:
                raise ProgramError('INVALID_POINT', f"{what}, point {index}: use "
                                   f"({'x, y, z' if size == 3 else 'u, v'}) in mm", point=index)
            result.append(tuple(scalar(v) for v in point))
        return result

    def plane(self, name, *, origin=None, normal=None, x_dir=None, points=None, fit=None, curve=None, at=0):
        """A reference plane: through origin with normal, through three points, fitted to points, or square to a curve.

        model.plane('Glass', origin=(0, 40, 10), normal=(0, 1, 0.3)); points=(p0, p1, p2) gives the normal
        (p1 - p0) x (p2 - p0); fit=[points] the least-squares plane of 3 to 256 points (its normal has a
        positive largest component; the answer lists the residual). Plane coordinates start at origin, at p0
        or at the centroid of the fit; x_dir sets their x axis (projected onto the plane), by default model X
        projected, or -Z for a plane facing X, and with points= the direction from p0 toward p1 (the car-body-lite
        window: its corners are the three points, (0, 0) and (|p1 - p0|, 0) in plane coordinates). curve=<curve>:
        the plane square to it where at (0 its start, 1 its end) of its length is done, for the outline of a sweep or a
        section along it; the numbers are those of the curve now, an edit computes them again. A plane is
        a helper: no body, never consumed, hidden in the part.
        """
        identifier(name)
        if curve is not None:
            if any(value is not None for value in (origin, normal, points, fit)):
                raise ProgramError('INVALID_PLANE', f"plane '{name}': curve= takes at= and x_dir= only", component=name)
            from .shape_constructors import plane_on_curve
            origin, normal = plane_on_curve(self, name, curve, at)
        elif scalar(at).op != 'literal' or scalar(at).args[0] != 0:
            raise ProgramError('INVALID_PLANE', f"plane '{name}': at is the place along curve=", component=name)
        modes = [mode for mode, value in (('normal', normal), ('points', points), ('fit', fit)) if value is not None]
        if len(modes) != 1 or (modes == ['normal']) != (origin is not None):
            raise ProgramError('INVALID_PLANE', f"plane '{name}' takes origin= and normal=, points=(p0, p1, p2) "
                               'or fit=[points]', component=name)
        geometry = {'mode': modes[0]}
        if modes[0] == 'normal':
            geometry.update(origin=vector(origin), normal=vector(normal))
        elif modes[0] == 'points':
            geometry['points'] = self._point_list(points, 3, f"plane '{name}'", 3, 3)
        else:
            geometry['points'] = self._point_list(fit, 3, f"plane '{name}' fit", 3, MAX_POINTS)
        if x_dir is not None:
            geometry['x_dir'] = vector(x_dir)
        return self._add(name, 'plane', **geometry)

    def port(self, name, origin, axis, x_axis=None):
        """A port: a named coordinate system an assembly mates the part by.

        origin (x, y, z) mm; axis is the direction of its Z axis (the joint axis); x_axis its X axis, projected
        normal to the axis (by default model X projected, -Z for an axis near X). Natively the coordinate system
        <name>, the reference axis <name>_Axis along Z and the plane <name>_Plane through the origin normal to Z,
        built from the 3D sketch <name>_Points and hidden. A helper: no body, never consumed.
        """
        identifier(name)
        geometry = {'origin': vector(origin), 'axis': vector(axis)}
        if x_axis is not None:
            geometry['x_axis'] = vector(x_axis)
        return self._add(name, 'port', **geometry)

    def outline(self, name, plane, segments, *, coords='plane'):
        """A closed planar profile of lines, arcs, splines and circles on a plane, for model.extrude.

        plane: a model.plane component or 'Front', 'Top', 'Right'. segments, in order around each loop:
        ('line', a, b), ('arc', a, mid, b) (through mid), ('spline', points) or ('spline', points, True)
        for a closed one, ('circle', center, radius). coords='plane': points are (u, v) along the x and
        y axes of the plane (Front: X, Y; Top: X, -Z; Right: -Z, Y); 'model': (x, y, z) on the plane.
        A loop closes where its last segment ends at its first point (1e-6 mm); several loops are outer
        loops, holes in them and islands in the holes. Errors name the segment.
        """
        identifier(name)
        if coords not in ('plane', 'model'):
            raise ProgramError('INVALID_OUTLINE', "coords is 'plane' (u, v on the plane) or 'model' (x, y, z)",
                               component=name)
        geometry = {}
        if isinstance(plane, str) and plane in STANDARD_PLANES:
            geometry['plane'] = plane
        else:
            geometry['seeds'] = self._seeds([plane], output='plane', argument='plane')
        if not isinstance(segments, (list, tuple)) or not 1 <= len(segments) <= MAX_SEGMENTS:
            raise ProgramError('INVALID_OUTLINE', f"outline '{name}' needs 1 to {MAX_SEGMENTS} segments" +
                               (f' ({len(segments)} given)' if isinstance(segments, (list, tuple)) else ''),
                               component=name, kind='outline',
                               **({'segments_given': len(segments)} if isinstance(segments, (list, tuple)) else {}))
        size = 2 if coords == 'plane' else 3
        usage = "use ('line', a, b), ('arc', a, mid, b), ('spline', points[, True]) or ('circle', center, radius)"

        def point(value, number):
            if not isinstance(value, (list, tuple)) or len(value) != size:
                raise ProgramError('INVALID_OUTLINE', f"outline '{name}', segment {number}: a point is "
                                   f"({'u, v' if size == 2 else 'x, y, z'}) with coords='{coords}'",
                                   component=name, segment=number)
            return tuple(scalar(v) for v in value)
        items = []
        for number, segment in enumerate(segments, start=1):
            kind = segment[0] if isinstance(segment, (list, tuple)) and segment else None
            arity = {'line': (3,), 'arc': (4,), 'spline': (2, 3), 'circle': (3,)}.get(kind)
            if arity is None or len(segment) not in arity:
                raise ProgramError('INVALID_OUTLINE', f"outline '{name}', segment {number}: {usage}",
                                   component=name, segment=number)
            if kind == 'circle':
                items.append({'kind': kind, 'center': point(segment[1], number), 'radius': scalar(segment[2])})
                continue
            if kind == 'spline':
                closed = len(segment) == 3 and segment[2]
                if len(segment) == 3 and not isinstance(segment[2], bool):
                    raise ProgramError('INVALID_OUTLINE', f"outline '{name}', segment {number}: the third item of a "
                                       'spline is True for a closed one', component=name, segment=number)
                if not isinstance(segment[1], (list, tuple)) or not 2 <= len(segment[1]) <= MAX_POINTS:
                    raise ProgramError('INVALID_OUTLINE', f"outline '{name}', segment {number}: a spline has 2 to "
                                       f'{MAX_POINTS} points', component=name, segment=number)
                items.append({'kind': kind, 'points': [point(p, number) for p in segment[1]],
                              **({'closed': True} if closed else {})})
                continue
            items.append({'kind': kind, 'points': [point(p, number) for p in segment[1:]]})
        geometry.update(coords=coords, segments=items)
        return self._add(name, 'outline', **geometry)

    def curve(self, name, points, *, closed=False, bend_radius=None):
        """A 3D spline through 2 to 256 model points (a line for two); closed=True joins the last point to the
        first smoothly. bend_radius: straight runs through the points instead, their corners rounded by arcs (the path
        of model.pipe), for model.sweep, model.plane(curve=) and model.pattern(along=). One native 3D sketch per curve; a
        helper, no body."""
        identifier(name)
        if not isinstance(closed, bool):
            raise ProgramError('INVALID_CURVE', 'closed is True or False', component=name)
        if bend_radius is not None:
            if closed:
                raise ProgramError('INVALID_CURVE', f"curve '{name}': runs with bends are open", component=name)
            return self._add(name, 'curve', points=self._point_list(points, 3, f"curve '{name}'"),
                             bend_radius=scalar(bend_radius))
        return self._add(name, 'curve', points=self._point_list(points, 3, f"curve '{name}'", 3 if closed else 2),
                         **({'closed': True} if closed else {}))

    def surface_curve(self, name, host, points, *, direction=None, max_jump_mm=1.0):
        """A 3D curve on the live surface of host: the spline through points, projected onto the host at every
        build (points about 2 mm apart), along direction or to the closest point without one.

        CURVE_OFF_SURFACE names the points where a projection misses the host or jumps more than max_jump_mm
        against its neighbour (it landed on another face). For grooves and parting lines on a real surface.
        """
        identifier(name)
        geometry = {'seeds': [self._host(host)],
                    'points': self._point_list(points, 3, f"surface_curve '{name}'"),
                    'max_jump_mm': scalar(max_jump_mm)}
        if direction is not None:
            geometry['direction'] = vector(direction)
        return self._add(name, 'surface_curve', **geometry)

    def face(self, host, *, origin=None, direction):
        """A face of host for an extrude end: the first positive hit of the ray from origin along direction,
        cast again at every build (the face follows the host). origin=None: the ray starts inside the profile of
        the extrude that ends at it (the face follows the outline too). Not a component."""
        return FaceRef(self._host(host), None if origin is None else vector(origin), vector(direction))

    def extrude(self, name, profile, *, operation='new', direction=None, depth=None, until=None, draft=None,
                scope=None, expected_bodies=None, along=None, keep_radius=False):
        """Extrude an outline: a new body, a cut of the scope bodies or a boss joined to one body.

        operation 'new' (no scope), 'cut' (scope: the bodies it may cut) or 'join' (scope: the one body it
        merges with; a touching neighbour stays separate). The extrude runs along the normal of the outline
        plane; direction (a model vector) only picks the side; along=(dx, dy, dz) slants it: it runs that way and depth
        is measured that way (blind, mid_plane and through_all, no draft). until: None with depth (blind), 'mid_plane'
        with depth, 'through_all' (cut), 'up_to_next', ('up_to_body', component), ('up_to_face',
        model.face(...)), ('offset_from_face', model.face(...), distance[, translate]) - stops distance mm
        before the face, a negative distance runs past it (a recess under it); translate=True (default)
        keeps the end the shape of the face moved along the extrude. draft: (angle_deg, 'outward' |
        'inward'): outward grows the profile away from the outline plane; keep_radius=True keeps the radius of its
        rounded corners all the way (a pocket one cutter makes; blind, one loop of straight sides and arcs; natively a
        loft to <name>_EndOutline, and a combine for a cut or a join). Consumes the outline (another extrude may use it
        again: it gets a copy, <name>_Outline) and, for a cut or join, the scope; the result body takes the extrude's name. expected_bodies (cut only): how many
        bodies the cut leaves when it is meant to split one; without it that is refused.
        """
        identifier(name)
        if operation not in OPERATIONS:
            raise ProgramError('INVALID_EXTRUDE', "operation is 'new', 'cut' or 'join'", component=name)
        if expected_bodies is not None:
            if operation != 'cut':
                raise ProgramError('INVALID_BODY_COUNT', 'expected_bodies is for a cut: a new extrude makes a body per '
                                   'outer loop, a join leaves one', component=name)
            if isinstance(expected_bodies, bool) or not isinstance(expected_bodies, int) or \
                    not 1 <= expected_bodies <= 32:
                raise ProgramError('INVALID_BODY_COUNT', 'Expected result count must be 1-32', component=name)
        if keep_radius:
            if until is not None or along is not None or keep_radius is not True:
                raise ProgramError('INVALID_EXTRUDE', f"extrude '{name}': keep_radius=True goes with draft= and a depth (no until, "
                                   'no along)', component=name)
            if not (isinstance(draft, (list, tuple)) and len(draft) == 2 and draft[1] in DRAFT_SIDES):
                raise ProgramError('INVALID_DRAFT', "draft is (angle_deg, 'outward' | 'inward')", component=name)
            from .shape_lofts import tapered
            return tapered(self, name, profile, operation=operation, direction=direction, depth=depth, draft=draft,
                           scope=scope, expected_bodies=expected_bodies)
        seeds = [self._own_outline(profile, name, 'profile')]
        roles = {'profile': 0}

        def index_of(key):
            if key not in seeds:
                seeds.append(key)
            return seeds.index(key)
        if operation == 'new':
            if scope is not None:
                raise ProgramError('INVALID_SCOPE', "a new extrude takes no scope; operation='cut' cuts the scope "
                                   "bodies and operation='join' merges into one", component=name)
        else:
            items = [scope] if isinstance(scope, (str, Component)) else scope
            if not items:
                raise ProgramError('INVALID_SCOPE', f"operation '{operation}' needs scope=[components]: the bodies "
                                   'it may ' + ('cut' if operation == 'cut' else 'merge with (one)'), component=name)
            scope_seeds = self._seeds(items, argument='scope')
            if operation == 'join' and len(scope_seeds) != 1:
                raise ProgramError('INVALID_SCOPE', 'a join merges into exactly one component: scope=[body]',
                                   component=name, scope=scope_seeds)
            roles['scope'] = [index_of(key) for key in scope_seeds]
        usage = ("until is None (blind, with depth), 'mid_plane', 'through_all', 'up_to_next', ('up_to_body', "
                 "component), ('up_to_face', model.face(...)) or ('offset_from_face', model.face(...), distance"
                 "[, translate])")
        if until is None or (isinstance(until, str) and until in ('blind', 'mid_plane', 'through_all', 'up_to_next')):
            end = {'type': until or 'blind'}
            if until == 'up_to_next':
                # SolidWorks stops at whatever body comes next, in scope or not (measured on SW2026 SP2.1): every
                # solid that exists at this point of the program is an input, so a change of one rebuilds this.
                live = [node['id'] for node in self.nodes if self._outputs[node['id']] == 'solid'
                        and node['id'] not in self._consumed]
                if not live:
                    raise ProgramError('INVALID_END', f"extrude '{name}': up_to_next stops at the next body along "
                                       'the extrude, and no body exists before it in the program', component=name)
                roles['next'] = [index_of(key) for key in live]
        elif isinstance(until, (list, tuple)) and len(until) == 2 and until[0] == 'up_to_body':
            end = {'type': 'up_to_body'}
            roles['body'] = index_of(self._host(until[1], 'until'))
        elif (isinstance(until, (list, tuple)) and until and until[0] in ('up_to_face', 'offset_from_face')
              and len(until) >= 2 and isinstance(until[1], FaceRef)):
            ref = until[1]
            end = {'type': until[0], 'face_origin': ref.origin, 'face_direction': ref.direction}
            roles['face_host'] = index_of(self._host(ref.host, 'until'))
            if until[0] == 'up_to_face' and len(until) != 2:
                raise ProgramError('INVALID_END', usage, component=name)
            if until[0] == 'offset_from_face':
                if len(until) not in (3, 4) or (len(until) == 4 and not isinstance(until[3], bool)):
                    raise ProgramError('INVALID_END', usage, component=name)
                end.update(distance=scalar(until[2]), translate=until[3] if len(until) == 4 else True)
        else:
            raise ProgramError('INVALID_END', usage + '; model.face(host, origin=..., direction=...) names the face',
                               component=name)
        geometry = {'seeds': seeds, 'roles': roles, 'operation': operation, 'until': end}
        if (depth is None) != (end['type'] not in ('blind', 'mid_plane')):
            raise ProgramError('INVALID_EXTRUDE', f"extrude '{name}': depth is for a blind or mid_plane extrude "
                               '(and needed there)', component=name)
        if depth is not None:
            geometry['depth'] = scalar(depth)
        if along is not None:
            if direction is not None or draft is not None or end['type'] not in ('blind', 'mid_plane', 'through_all'):
                raise ProgramError('INVALID_EXTRUDE', f"extrude '{name}': along= is the way the extrude runs, side "
                                   'included; it takes a depth, mid_plane or through_all and no direction or draft',
                                   component=name)
            geometry['along'] = vector(along)
        if direction is not None:
            geometry['direction'] = vector(direction)
        if draft is not None:
            if not (isinstance(draft, (list, tuple)) and len(draft) == 2 and draft[1] in DRAFT_SIDES):
                raise ProgramError('INVALID_DRAFT', "draft is (angle_deg, 'outward' | 'inward')", component=name)
            geometry['draft'] = [scalar(draft[0]), draft[1]]
        if expected_bodies is not None:
            geometry['expected_bodies'] = expected_bodies
        result = self._add(name, 'extrude', **geometry)
        self._consumed[seeds[0]] = name
        if operation != 'new':
            self._consumed.update(dict.fromkeys((seeds[i] for i in roles['scope']), name))
        return result

    # -----------------------------------------------------------------------------------------
    # Surfaces
    # -----------------------------------------------------------------------------------------

    def _curve_list(self, curves, argument, low, allow_empty=False):
        items = [curves] if isinstance(curves, (str, Component)) else list(curves or [])
        if not items and allow_empty:
            return []
        if len(items) < low:
            raise ProgramError('INVALID_SURFACE', f'{argument} needs at least {low} curves', argument=argument)
        keys = self._seeds(items, output=('curve', 'outline'), argument=argument)
        bent = [node['id'] for node in self.nodes if node['id'] in keys and node['geometry'].get('bend_radius') is not None]
        if bent:
            raise ProgramError('INVALID_SURFACE', f'{argument}: {bent[0]} has straight runs and bends; a surface takes curves '
                               'through points (model.curve without bend_radius) or outlines', component=bent[0],
                               argument=argument)
        return keys

    def _through_curves(self, kind, name, rows, crosses, row_role, cross_role, match=None):
        identifier(name)
        if match not in (None, 'corners', 'auto'):
            raise ProgramError('INVALID_SURFACE', f"{kind} '{name}': match is 'corners' (strips along the corners of "
                               "closed sections) or 'auto' (SolidWorks joins them)", component=name, value=match)
        row_keys = self._curve_list(rows, row_role, 2)
        cross_keys = self._curve_list(crosses, cross_role, 0, allow_empty=True)
        shared = sorted(set(row_keys) & set(cross_keys))
        if shared:
            raise ProgramError('INVALID_SURFACE', f"{kind} '{name}': {shared[0]} is both a {row_role} and a "
                               f'{cross_role} curve', component=name)
        seeds = row_keys + cross_keys
        roles = {row_role: list(range(len(row_keys))), cross_role: list(range(len(row_keys), len(seeds)))}
        return self._add(name, kind, seeds=seeds, roles=roles, **({'match': match} if match else {}))

    def boundary_surface(self, name, dir1, dir2=(), *, match=None):
        """A surface through curves (natively a boundary surface): dir1 curves side by side, optional dir2 curves
        across them that run through their ends (or cross them in between).

        Curves are model.curve, model.surface_curve or one-loop outlines, used as they are (not consumed: two
        patches share the curve between them, and knit joins them there). Neighbouring curves run the same way.
        dir1 alone gives the cleanest skin (car body); dir2 across more than two dir1 curves warns
        BOUNDARY_DIR2_RIPPLE_RISK. BOUNDARY_ENDS_OFF_CURVE: the outer dir2 curves miss the ends of a dir1 curve
        (SolidWorks makes no surface). A sheet: no solid body until knit or thicken.

        Closed outlines of straight sides with the same number of corners are joined corner k to corner k by strips:
        a curve along every corner (<name>_Rail1..), a surface between neighbouring ones (<name>_Side1..), one knit.
        SolidWorks left to itself can go one corner off between two sections. match='auto' leaves it to SolidWorks;
        its edges are checked then, as they are for curved sides (SECTION_MATCH_SHIFTED); match='corners' refuses
        sections that cannot be joined by strips.
        """
        return self._through_curves('boundary_surface', name, dir1, dir2, 'dir1', 'dir2', match)

    def loft_surface(self, name, curves, *, guides=(), match=None):
        """A lofted surface through profile curves, optionally pulled onto guide curves (natively a surface
        loft); the same skin as boundary_surface through the same curves, and the same match. A sheet."""
        return self._through_curves('loft_surface', name, curves, guides, 'profiles', 'guides', match)

    def planar_surface(self, name, boundary, *, at=None):
        """A flat surface: inside an outline (consumed; holes stay open), or closing the open edge loop of a sheet
        nearest to at=(x, y, z) (a cap on the end of a tube; the loop must be planar). A sheet."""
        identifier(name)
        if at is None:
            seeds = [self._own_outline(boundary, name, 'boundary')]
            result = self._add(name, 'planar_surface', seeds=seeds, roles={'outline': 0})
            self._consumed[seeds[0]] = name
            return result
        seeds = self._seeds([boundary], output='sheet', argument='boundary')
        return self._add(name, 'planar_surface', seeds=seeds, roles={'sheet': 0}, at=vector(at))

    def offset_surface(self, name, source, distance, *, toward=None):
        """A copy of a sheet moved distance mm along its normals to the side of toward=(x, y, z) (0: an exact
        copy). A sheet; the source stays."""
        identifier(name)
        seeds = self._seeds([source], output='sheet', argument='source')
        geometry = {'seeds': seeds, 'roles': {'source': 0}, 'distance': scalar(distance)}
        if toward is not None:
            geometry['toward'] = vector(toward)
        return self._add(name, 'offset_surface', **geometry)

    def knit(self, name, sheets, *, solid=True, tolerance_mm=0.05):
        """Knit sheets into one: a closed solid (solid=True; SolidWorks forms it only when the sheets close up)
        or one sheet. Consumes the sheets. Edges further apart than tolerance_mm stay open; KNIT_T_JUNCTION warns
        where a corner of one sheet lies inside the edge of another (the knit tears there)."""
        identifier(name)
        if not isinstance(solid, bool):
            raise ProgramError('INVALID_SURFACE', 'solid is True or False', component=name)
        items = [sheets] if isinstance(sheets, (str, Component)) else list(sheets or [])
        if len(items) < 1:
            raise ProgramError('INVALID_SURFACE', f"knit '{name}' needs sheets", component=name)
        seeds = self._seeds(items, output='sheet', argument='sheets')
        result = self._add(name, 'knit', seeds=seeds, solid=solid, tolerance_mm=scalar(tolerance_mm))
        self._consumed.update(dict.fromkeys(seeds, name))
        return result

    def thicken(self, name, sheet, thickness, *, toward=None, both=False):
        """A solid of a sheet: thickness mm to the side of toward=(x, y, z), or thickness mm to each side with
        both=True. Consumes the sheet."""
        identifier(name)
        seeds = self._seeds([sheet], output='sheet', argument='sheet')
        geometry = {'seeds': seeds, 'roles': {'sheet': 0}, 'thickness': scalar(thickness)}
        if toward is not None:
            geometry['toward'] = vector(toward)
        if both:
            geometry['both'] = True
        result = self._add(name, 'thicken', **geometry)
        self._consumed[seeds[0]] = name
        return result

    def cut_with_surface(self, name, target, sheet, *, keep, keep_sheet=False):
        """Cut a solid with a sheet and keep the side with the point keep=(x, y, z) (natively a surface cut with
        the target as its scope). Consumes the target. The sheet may cut more: the last cut that uses it takes it out
        of the part (natively Delete Body, <name>_SheetRemoved); keep_sheet=True, or a model.appearance of its own,
        leaves it in the part, hidden."""
        identifier(name)
        target_key = self._seeds([target], argument='target')[0]
        sheet_key = self._seeds([sheet], output='sheet', argument='sheet')[0]
        geometry = {'seeds': [target_key, sheet_key], 'roles': {'target': 0, 'sheet': 1}, 'keep': vector(keep)}
        recipe = self._recipe(name, 'surface_cut_', 'surface_cut_v2')
        if recipe != 'surface_cut_v1':
            # A part saved before 6.46.0rc68 keeps its cutting sheets: its cuts carry no recipe.
            geometry['recipe'] = recipe
            if keep_sheet:
                geometry['keep_sheet'] = True
        result = self._add(name, 'cut_with_surface', **geometry)
        self._consumed[target_key] = name
        return result

    def _spent_sheets(self):
        """Mark the last cut that uses a sheet nothing else needs afterwards: it takes the sheet out of the part."""
        users = {}
        for node in self.nodes:
            node['geometry'].pop('removes_sheet', None)
            for key in dict.fromkeys(node['geometry'].get('seeds') or []):
                users.setdefault(key, []).append(node)
        coloured = {rule['component'] for rule in self.appearances}
        for key, nodes in users.items():
            geometry = nodes[-1]['geometry']
            if nodes[-1]['kind'] == 'cut_with_surface' and geometry.get('recipe') and key not in coloured and \
                    geometry['seeds'][geometry['roles']['sheet']] == key and \
                    not any(node['geometry'].get('keep_sheet') for node in nodes):
                geometry['removes_sheet'] = True

    # -----------------------------------------------------------------------------------------
    # Zones and trimmed sheets
    # -----------------------------------------------------------------------------------------

    def split_region(self, name, host, outline, *, direction=None):
        """A zone of the faces of a body (natively a projected split line): the outline (consumed), projected along
        direction onto the host, splits its faces there; model.appearance(region, rgb) colours the faces inside it
        after every build, also once a Boolean took the host. The host keeps its body and its name and stays usable.
        direction runs from the outline to the faces (default: the side of the outline plane where the host lies).
        A helper: no body."""
        identifier(name)
        host_key = self._host(host)
        outline_key = self._own_outline(outline, name, 'outline')
        geometry = {'seeds': [host_key, outline_key], 'roles': {'host': 0, 'outline': 1}}
        if direction is not None:
            geometry['direction'] = vector(direction)
        result = self._add(name, 'split_region', **geometry)
        self._consumed[outline_key] = name
        return result

    def trim_sheet(self, name, sheet, outline, *, keep, direction=None):
        """Trim a sheet by an outline projected along direction (natively a split line and Delete Face): the pieces
        on the side of the point keep=(x, y, z) stay; the outline sees the inside of the outline. Consumes the sheet
        and the outline. A sheet."""
        identifier(name)
        sheet_key = self._seeds([sheet], output='sheet', argument='sheet')[0]
        outline_key = self._own_outline(outline, name, 'outline')
        geometry = {'seeds': [sheet_key, outline_key], 'roles': {'sheet': 0, 'outline': 1}, 'keep': vector(keep)}
        if direction is not None:
            geometry['direction'] = vector(direction)
        result = self._add(name, 'trim_sheet', **geometry)
        self._consumed.update({sheet_key: name, outline_key: name})
        return result

    # -----------------------------------------------------------------------------------------
    # Recipes: a few nodes of S1-S6 each, named after the recipe
    # -----------------------------------------------------------------------------------------

    def _recipe_side(self, kind, name, outline, direction):
        """(outline key, plane frame of the outline in numbers, into): into is the unit normal of the outline plane
        on the side of direction (from the outline into the host), else against the plane normal (the normal points
        out of the host, as a face normal does)."""
        identifier(name)
        key = self._seeds([outline], output='outline', argument='outline')[0]
        g = next(n for n in self.nodes if n['id'] == key)['geometry']
        if g.get('plane') in STANDARD_PLANES:
            frame = STANDARD_PLANES[g['plane']]
        else:
            plane_key = g['seeds'][0]
            plane_node = next(n for n in self.nodes if n['id'] == plane_key)
            frame = plane_frame(resolve(plane_node['geometry'], self.values), plane_key)
        normal = tuple(float(v) for v in frame['normal'])
        if direction is None:
            return key, frame, tuple(-v for v in normal)
        d = [float(v) for v in resolve(vector(direction), self.values)]
        length = math.sqrt(sum(v * v for v in d))
        cosine = sum(a * b for a, b in zip(d, normal)) / length if length > 1e-12 else 0.
        if abs(cosine) < DIRECTION_COS:
            raise ProgramError('INVALID_DIRECTION', f"{kind} '{name}': direction runs from the outline {key} into the "
                               'host and must cross its plane', component=name)
        return key, frame, (normal if cosine > 0 else tuple(-v for v in normal))

    def _copy_outline(self, key, new_name, plane=None, move=None):
        """Another outline with the segments of key (an outline is consumed by one extrude): on the same plane, or
        on plane (a plane component) with model points moved by move."""
        geometry = copy_module.deepcopy(next(n for n in self.nodes if n['id'] == key)['geometry'])
        if plane is not None:
            geometry.pop('plane', None)
            geometry['seeds'] = [plane]
            if geometry.get('coords') == 'model':
                def moved(p):
                    return tuple(scalar(p[i]) + move[i] for i in range(3))
                for segment in geometry['segments']:
                    if 'center' in segment:
                        segment['center'] = moved(segment['center'])
                    if 'points' in segment:
                        segment['points'] = [moved(p) for p in segment['points']]
        self._add(new_name, 'outline', **geometry)
        return new_name

    def _own_outline(self, profile, name, argument):
        """The outline a feature takes: the given one, or a copy of it (<name>_Outline) when an earlier feature took
        it already, so one outline serves as many features as the program likes."""
        key = profile.name if isinstance(profile, Component) else profile
        if isinstance(key, str) and self._outputs.get(key) == 'outline' and key in self._consumed:
            return self._copy_outline(key, name + '_Outline')
        return self._seeds([profile], output='outline', argument=argument)[0]

    def _number(self, value):
        return float(scalar(value).evaluate(self.values))

    def _positive(self, kind, name, label, value, allow_zero=False):
        number = float(scalar(value).evaluate(self.values))
        if not (number >= 0 if allow_zero else number > 0):
            wanted = '0 or more' if allow_zero else 'positive'
            raise ProgramError('INVALID_RECIPE', f"{kind} '{name}': {label} must be {wanted} (got {number:g})",
                               component=name, value=number)
        return number

    def _record_recipe(self, kind, name, host, outline, result, start, **facts):
        self.recipes.append({'name': name, 'kind': kind, 'host': host, 'outline': outline, 'result': result,
                             'nodes': [node['id'] for node in self.nodes[start:]], **facts})

    def recess(self, name, host, outline, *, depth, draft=0, floor='plane', direction=None):
        """A recess (niche) in host shaped by outline, depth mm deep along direction (from the outline into the host;
        default against the normal of the outline plane).

        floor='plane': a flat floor depth mm under the outline plane (put the plane on the surface, e.g. fitted to
        points of it), the outline being the floor; walls open toward the surface at draft degrees (natively the
        outline moved onto the floor plane and cut outward through all with an outward draft: the lamp niche of the
        car body). floor='offset': the floor follows the host face depth mm under it (natively a cut to an offset of the
        face hit from inside the outline), straight walls. Consumes host and outline; returns the recessed body.
        Internal nodes: <name>_Floor and <name>_FloorOutline (floor='plane').
        """
        key, frame, into = self._recipe_side('recess', name, outline, direction)
        host_key = self._host(host)
        start = len(self.nodes)
        self._positive('recess', name, 'depth', depth)
        angle = float(scalar(draft).evaluate(self.values))
        if not 0 <= angle < 90:
            raise ProgramError('INVALID_RECIPE', f"recess '{name}': draft is 0 to below 90 degrees", component=name)
        outward = tuple(-v for v in into)
        if floor == 'plane':
            move = tuple(scalar(v) * scalar(depth) for v in into)
            floor_plane = self.plane(name + '_Floor', origin=tuple(scalar(o) + m for o, m in zip(frame['origin'], move)),
                                     normal=tuple(float(v) for v in frame['normal']),
                                     x_dir=tuple(float(v) for v in frame['x_axis']))
            floor_outline = self._copy_outline(key, name + '_FloorOutline', plane=floor_plane.name, move=move)
            self._consumed[key] = name
            result = self.extrude(name, floor_outline, operation='cut', direction=outward, until='through_all',
                                  draft=(draft, 'outward') if angle > 0 else None, scope=[host_key])
        elif floor == 'offset':
            if angle > 0:
                raise ProgramError('INVALID_RECIPE', f"recess '{name}': a floor that follows the face has straight "
                                   "walls; a drafted recess has a flat floor: floor='plane'", component=name)
            result = self.extrude(name, key, operation='cut', direction=into,
                                  until=('offset_from_face', FaceRef(host_key, None, into), -scalar(depth)),
                                  scope=[host_key])
        else:
            raise ProgramError('INVALID_RECIPE', f"recess '{name}': floor is 'plane' or 'offset'", component=name)
        self._record_recipe('recess', name, host_key, key, name, start, into=list(into), floor=floor)
        return result

    def inlay(self, name, host, outline, *, inset=0.3, thickness=0.8, proud=None, direction=None):
        """A separate body set into a pocket of host: glass, a lens, an emblem plate. Returns (host with the pocket,
        the inlay).

        The pocket follows the host face (thickness + inset under it along direction, from the outline into the
        host); the inlay fills it from the floor, thickness thick, its top inset under the face, or proud mm above
        it with proud= (the outline plane must then lie farther out). Same outline for both: they touch at the
        walls. Natively a cut to an offset of the face, a boss up to the pocket floor and a cut of the boss to an
        offset of the floor. Consumes host and outline; internal nodes <name>_Pocket, <name>_Blank and two outline
        copies.
        """
        key, frame, into = self._recipe_side('inlay', name, outline, direction)
        host_key = self._host(host)
        start = len(self.nodes)
        thick = self._positive('inlay', name, 'thickness', thickness)
        if proud is None:
            self._positive('inlay', name, 'inset', inset, allow_zero=True)
            pocket_depth = scalar(thickness) + scalar(inset)
        else:
            if not self._positive('inlay', name, 'proud', proud) < thick:
                raise ProgramError('INVALID_RECIPE', f"inlay '{name}': proud must be less than the thickness (the "
                                   'inlay stands in a pocket of the rest)', component=name)
            pocket_depth = scalar(thickness) - scalar(proud)
        blank_outline = self._copy_outline(key, name + '_BlankOutline')
        top_outline = self._copy_outline(key, name + '_TopOutline')
        pocket = self.extrude(name + '_Pocket', key, operation='cut', direction=into,
                              until=('offset_from_face', FaceRef(host_key, None, into), -pocket_depth),
                              scope=[host_key])
        blank = self.extrude(name + '_Blank', blank_outline, direction=into,
                             until=('up_to_face', FaceRef(pocket.name, None, into)))
        piece = self.extrude(name, top_outline, operation='cut', direction=into,
                             until=('offset_from_face', FaceRef(pocket.name, None, into), scalar(thickness)),
                             scope=[blank.name])
        self._record_recipe('inlay', name, host_key, key, name, start, into=list(into), pocket=pocket.name)
        return pocket, piece

    def raised_strip(self, name, host, outline, height, *, direction=None):
        """A strip standing height mm proud of the host face inside outline, as a body of its own (a window frame, a
        trim strip): its underside follows the face. Natively a boss from the outline up to the host body and a cut
        of the boss to an offset of the host face. The host stays as it is; returns the strip. Internal nodes
        <name>_Blank and <name>_TopOutline.
        """
        key, frame, into = self._recipe_side('raised_strip', name, outline, direction)
        host_key = self._host(host)
        start = len(self.nodes)
        self._positive('raised_strip', name, 'height', height)
        top_outline = self._copy_outline(key, name + '_TopOutline')
        blank = self.extrude(name + '_Blank', key, direction=into, until=('up_to_body', host_key))
        strip = self.extrude(name, top_outline, operation='cut', direction=into,
                             until=('offset_from_face', FaceRef(host_key, None, into), scalar(height)),
                             scope=[blank.name])
        self._record_recipe('raised_strip', name, host_key, key, name, start, into=list(into))
        return strip

    def facet(self, name, host, outline, *, direction=None):
        """A flat face cut into host: everything of host on the outer side of the outline plane inside the outline
        goes (natively a cut through all from the plane outward, no draft); the plane becomes a face of host there.
        direction runs from the outline into the host (default against the plane normal). Consumes host and
        outline; returns the cut body.
        """
        key, frame, into = self._recipe_side('facet', name, outline, direction)
        host_key = self._host(host)
        start = len(self.nodes)
        result = self.extrude(name, key, operation='cut', direction=tuple(-v for v in into), until='through_all',
                              scope=[host_key])
        self._record_recipe('facet', name, host_key, key, name, start, into=list(into))
        return result

    def groove(self, name, host, points, *, width=0.3, depth=None, direction=None, max_piece_mm=15, profile='round',
               angle=None):
        """A groove width mm wide along a line on host (a panel gap, a parting line). The spline through points is
        projected onto the live host at every build (along direction, or to the closest point), split where the
        points turn more than 30 degrees and into pieces of at most max_piece_mm, and a tube of diameter width is cut
        along each piece (natively a sweep cut with a circular profile), its centre on the surface: depth width/2; a
        depth other than that moves the centre along direction. profile='v' cuts a V instead, width mm wide at the
        surface: angle is the full angle between its walls (default 90) or depth its depth, one of the two;
        profile='rect' a slot width mm wide with a flat floor depth mm (default half the width) under the surface.
        Consumes host; returns the grooved body."""
        identifier(name)
        host_key = self._host(host)
        if profile not in ('round', 'v', 'rect'):
            raise ProgramError('INVALID_RECIPE', f"groove '{name}': profile is 'round' (a tube), 'v' or 'rect'",
                               component=name, value=profile)
        if angle is not None and (profile != 'v' or depth is not None):
            raise ProgramError('INVALID_RECIPE', f"groove '{name}': angle is the angle between the walls of "
                               "profile='v'; give it or depth, the other follows from the width", component=name)
        geometry = {'seeds': [host_key], 'points': self._point_list(points, 3, f"groove '{name}'"),
                    'width': scalar(width), 'max_piece_mm': scalar(max_piece_mm),
                    **({'profile': profile} if profile != 'round' else {})}
        if angle is not None:
            geometry['angle'] = scalar(angle)
        if depth is not None:
            geometry['depth'] = scalar(depth)
        if direction is not None:
            geometry['direction'] = vector(direction)
        start = len(self.nodes)
        result = self._add(name, 'groove', **geometry)
        self._consumed[host_key] = name
        self._record_recipe('groove', name, host_key, None, name, start)
        return result

    def groove_run(self, name, host, rails, *, tolerance_mm=0.004):
        """A groove whose section changes along its run and may run out to a point or a line (a seam that closes, a
        wedge slit). rails: the lines of the corners of the cutter, 3 to 24 lists of model points, point k of every
        list in station k, neighbouring corners in neighbouring lists. The cutter is closed by a ruled face between
        neighbouring rails and by a flat face at each end where the rails stay apart (their ends then lie in one
        plane); run an open end past the host. Consumes host; returns the grooved body. Internal nodes: <name>_Rail1..,
        <name>_Side1.., <name>_Skin, <name>_End1, <name>_End2 and <name>_Cutter.
        """
        identifier(name)
        host_key = self._host(host)
        count = len(rails) if isinstance(rails, (list, tuple)) else 0
        if not 3 <= count <= 24:
            raise ProgramError('INVALID_RECIPE', f"groove_run '{name}': rails is a list of 3 to 24 lines along the "
                               'corners of the cutter, each a list of model points', component=name)
        lines = [self._point_list(rail, 3, f"groove_run '{name}', rail {number}", 2)
                 for number, rail in enumerate(rails, start=1)]
        stations = {len(line) for line in lines}
        if len(stations) != 1:
            raise ProgramError('INVALID_RECIPE', f"groove_run '{name}': every rail has one point per station; the "
                               'rails have ' + ', '.join(str(len(line)) for line in lines) + ' points', component=name)
        values = [[tuple(float(v) for v in resolve(p, self.values)) for p in line] for line in lines]
        from .shape_recipes import run_end
        ends = [run_end(name, index, [line[index] for line in values]) for index in (0, -1)]
        start = len(self.nodes)
        curves = [self.curve(f'{name}_Rail{number}', line) for number, line in enumerate(lines, start=1)]
        sides = [self.boundary_surface(f'{name}_Side{number + 1}', [curves[number], curves[(number + 1) % count]])
                 for number in range(count)]
        skin = self.knit(name + '_Skin', sides, solid=not any(ends), tolerance_mm=tolerance_mm)
        cutter = skin
        if any(ends):
            caps = [self.planar_surface(f'{name}_End{number}', skin, at=at)
                    for number, at in enumerate(ends, start=1) if at]
            cutter = self.knit(name + '_Cutter', [skin] + caps, tolerance_mm=tolerance_mm)
        result = self.combine(name, [host_key, cutter], operation='difference')
        self._record_recipe('groove_run', name, host_key, None, name, start)
        return result

    def _drafted_surface(self, host):
        """The facets of a component as the program stands now, from its draft."""
        from .shape_draft import draft_components
        from .surface_points import facets_of
        # compile() sizes the half spaces so far to the targets they have so far; the last compile does it again.
        slabs = {cut['slab']: dict(node['geometry']) for cut in self._half_spaces.values() for node in self.nodes
                 if node['id'] == cut['slab']}
        program = self.compile()
        for node in self.nodes:
            if node['id'] in slabs:
                node['geometry'].clear()
                node['geometry'].update(slabs[node['id']])
        key = (program['program_hash'], host)
        if self._surface is None or self._surface[0] != key:
            facets = facets_of(draft_components(program).get(host))
            if facets is None:
                raise ProgramError('SURFACE_UNKNOWN', f'the draft has no surface of {host}: it is an estimate only (a '
                                   'surface_patch, an anchored extrude or a cut the draft could not make)', component=host)
            self._surface = (key, facets)
        return self._surface[1]

    def on_surface(self, host, near, direction=None):
        """The point of a body or a sheet nearest to near, or where the ray from near along direction first meets it:
        (origin, normal, x_dir), read as point.origin, point.normal and point.x_dir, for model.plane, a port or the
        start of a tube. The normal points out of the body (0.1 degrees); x_dir lies on the surface as model.plane
        chooses it. Numbers of the draft at the values the parameters have now: an edit computes them again. A place
        on an edge between two faces is refused (SURFACE_POINT_ON_EDGE): give direction. Makes no component."""
        key = self._seeds([host], output=('solid', 'sheet'), argument='host')[0]
        from .surface_points import surface_point
        place = [float(scalar(v).evaluate(self.values)) for v in vector(near)]
        way = None if direction is None else [float(scalar(v).evaluate(self.values)) for v in vector(direction)]
        return surface_point(self._drafted_surface(key), place, way, key)

    def surface_holes(self, name, host, points, diameter, depth, *, direction=None, above=None):
        """Round holes square to the surface of a body: one at the surface point nearest to every point of points (or
        under it along direction), diameter wide and depth deep from the surface. The cutters start above mm outside
        (default half the diameter, at least 0.5). Consumes host; returns the drilled body. The cutters are
        <name>_Hole1, <name>_Hole2 ... Points nearer to each other than the holes are wide are refused."""
        identifier(name)
        host_key = self._host(host)
        if not isinstance(points, (list, tuple)) or not 1 <= len(points) <= 64:
            raise ProgramError('INVALID_RECIPE', f"surface_holes '{name}': points is a list of 1 to 64 places near the "
                               'surface', component=name)
        wide, deep = scalar(diameter), scalar(depth)
        size = float(wide.evaluate(self.values))
        if not size > 0 or not float(deep.evaluate(self.values)) > 0:
            raise ProgramError('INVALID_NUMBER', f"surface_holes '{name}': diameter and depth are above 0", component=name)
        out = scalar(max(.5, size / 2.) if above is None else above)
        found = [self.on_surface(host_key, point, direction) for point in points]
        close = [(i + 1, j + 1) for j in range(len(found)) for i in range(j)
                 if math.dist(found[i].origin, found[j].origin) < size - 1e-6]
        if close:
            raise ProgramError('HOLES_OVERLAP', f"surface_holes '{name}': the holes {close[0][0]} and {close[0][1]} are "
                               f'nearer to each other than their diameter {size:g} mm', component=name, pairs=close[:8])
        start = len(self.nodes)
        cutters = [self.tube(f'{name}_Hole{number}', [tuple(p + n * out for p, n in zip(at.origin, at.normal)),
                                                      tuple(p - n * deep for p, n in zip(at.origin, at.normal))], wide / 2)
                   for number, at in enumerate(found, start=1)]
        result = self.combine(name, [host_key, *cutters], operation='difference')
        self._record_recipe('surface_holes', name, host_key, None, name, start)
        return result

    def channel(self, name, host, points, width, depth, *, direction=None, bend_radius=None, ends='round', min_wall=0.8):
        """A channel (for a wire, a cord, a seal strip) along points on a flat face of host: width wide, depth deep from
        the points into the body, its corners rounded by bends of bend_radius on the middle line (default the width,
        less where the runs are short; at least half the width), its ends 'round' or 'flat'. One extruded cut of lines
        and arcs: planes and cylinders, a light part (a tube through points as cutter leaves heavy spline faces).
        points: 2 to 64 corners (x, y, z) in one plane; run an end past the edge of host to open it there. direction
        (the way into the body) is found from the face the points lie on. min_wall: analyze and create name the place
        where less material is left beside or under the channel (WALL_TOO_THIN; 0: no check). Consumes host; returns
        the body with the channel. Internal nodes: <name>_Plane and <name>_Outline."""
        identifier(name)
        host_key = self._host(host)
        if not isinstance(points, (list, tuple)) or not 2 <= len(points) <= MAX_STATIONS:
            raise ProgramError('INVALID_PATH', f"channel '{name}': points is a list of 2 to {MAX_STATIONS} corners (x, y, z) on a face "
                               'of the host', component=name)
        from .channels import make
        way = None if direction is None else [float(scalar(v).evaluate(self.values)) for v in vector(direction)]
        start = len(self.nodes)
        result, facts = make(self, name, host_key, points, width, depth, way, bend_radius, ends, min_wall)
        self._record_recipe('channel', name, host_key, name + '_Outline', name, start, **facts)
        return result

    def _cone(self, component):
        """The component and everything it consumed, transitively, in program order."""
        cone, pending = {component}, [component]
        while pending:
            owner = pending.pop()
            for item, consumer in self._consumed.items():
                if consumer == owner and item not in cone:
                    cone.add(item)
                    pending.append(item)
        return [node for node in self.nodes if node['id'] in cone]

    def copy(self, name, component):
        """A second, independent copy of a component: its recipe and everything it was built from.

        The component stays usable; the copy has the same shape in the same place. Natively the
        copied components are built again under new names (<name>_<original>), so a copy costs
        what the original cost. Use it to cut a detachable part out of a body and keep the body.
        """
        source = self._seeds([component])[0]
        cone = self._cone(source)
        names = {node['id'] for node in cone}
        rename = {}
        for node in cone:
            if node['id'] == source:
                new = identifier(name)
            else:
                base = f'{name}_{node["id"]}'[:48]
                new, index = base, 2
                while new in self._names or new in rename.values():
                    suffix = f'_{index}'
                    new = base[:48 - len(suffix)] + suffix
                    index += 1
            rename[node['id']] = new
        if name in self._names:
            raise ProgramError('DUPLICATE_COMPONENT', name)
        # Components the cone only refers to (a mirror seed, a patch host) must still exist as bodies.
        for node in cone:
            for ref in self._references(node['geometry']):
                if ref not in names and ref in self._consumed and self._consumed[ref] not in names:
                    raise ProgramError('COPY_DEPENDENCY_CONSUMED',
                                       f'{node["id"]} refers to {ref}, which {self._consumed[ref]} consumed since; '
                                       'copy before that, or copy the component that holds it',
                                       component=node['id'], dependency=ref)
        for node in cone:
            geometry = self._renamed(copy_module.deepcopy(node['geometry']), rename)
            self._add(rename[node['id']], node['kind'], **geometry)
            self._outputs[rename[node['id']]] = self._outputs[node['id']]
        for item, consumer in list(self._consumed.items()):
            if item in rename and consumer in rename:
                self._consumed[rename[item]] = rename[consumer]
        return Component(name)

    @staticmethod
    def _references(geometry):
        refs = list(geometry.get('seeds') or [])
        edges = geometry.get('edges') or {}
        if isinstance(edges, dict):
            refs += list(edges.get('between') or []) + list(edges.get('faces_between') or [])
        return refs

    @staticmethod
    def _renamed(geometry, rename):
        if 'seeds' in geometry:
            geometry['seeds'] = [rename.get(s, s) for s in geometry['seeds']]
        edges = geometry.get('edges')
        if isinstance(edges, dict):
            for key in ('between', 'faces_between'):
                if key in edges:
                    edges[key] = [rename.get(s, s) for s in edges[key]]
        return geometry

    def grow(self, name, component, by):
        """A second body like component with every face moved out by `by` mm, in with a negative one: the other side of
        a joint without writing it twice. Corners stay sharp, radii change by the same amount. component stays as it is
        and may be consumed already. Works on prism, rounded_prism, a straight tube, revolve, an extrude of lines, arcs
        and circles to a depth, and combine, place, mirror and pattern of them.
        """
        from .shape_clearance import grow
        return grow(self, name, component, by)

    def piece(self, name, cutter, *, clearance=0.2):
        """The removable piece a cutter took out of a body, as the only body of this part: the body before the cut inside
        the cutter, clearance mm smaller on every side of the joint. cutter: a tool of combine(operation='difference') or
        an extrude(operation='cut'). Everything the piece does not need is dropped (model.only). Beside the part it was
        cut from: a program of its own with model.include of that part, or asm.part_from_program(from_part=, keep=).
        """
        from .shape_clearance import piece
        return piece(self, name, cutter, clearance)

    def split(self, name_in, name_out, component, cutter, *, outer_cutter=None):
        """Cut a detachable part out of a component: (inside part, rest).

        name_in = component intersected with cutter; name_out = component minus outer_cutter (or
        cutter). For a fit with clearance pass outer_cutter: the same cutter built one clearance
        larger, e.g. model.grow('Outer', cutter, Clr). Consumes component, cutter and
        outer_cutter; the component itself is copied for the inside part.
        """
        base = self._seeds([component])[0]
        cut = self._seeds([cutter])[0]
        outer = self._seeds([outer_cutter])[0] if outer_cutter is not None else None
        if outer is not None and outer in {base, cut}:
            raise ProgramError('INVALID_SEEDS', 'outer_cutter must be its own component')
        base_copy = self.copy(identifier(name_in) + '_Base', base)
        cut_copy = self.copy(name_in + '_Cutter', cut) if outer is None else None
        inside = self.combine(name_in, [base_copy, cut], operation='intersection')
        rest = self.combine(name_out, [base, outer if outer is not None else cut_copy], operation='difference')
        return inside, rest

    def combine(self, name, components, *, operation='union', expected_bodies=1, targets=1):
        """Consume explicit bodies; difference uses the first component as target, or the first targets components,
        each cut by all the others and left a body of its own."""
        if operation not in {'union', 'difference', 'intersection'}:
            raise ProgramError('INVALID_BOOLEAN', 'Use union, difference or intersection')
        seeds = self._seeds(components)
        if len(seeds) < 2:
            raise ProgramError('INVALID_SEEDS', 'Boolean operations need at least two components')
        if isinstance(expected_bodies, bool) or not isinstance(expected_bodies, int) or not 1 <= expected_bodies <= 32:
            raise ProgramError('INVALID_BODY_COUNT', 'Expected result count must be 1-32')
        if isinstance(targets, bool) or not isinstance(targets, int) or not 1 <= targets < len(seeds) or \
                (targets > 1 and operation != 'difference'):
            raise ProgramError('INVALID_TARGETS', 'targets is for operation="difference": how many of the first '
                               'components are cut by the others, at least one of which must follow', component=name)
        if targets > 1 and expected_bodies == 1:
            expected_bodies = targets                # every target leaves a body of its own
        result = self._add(name, 'combine', seeds=seeds, operation=operation,
                           expected_bodies=expected_bodies, **({'targets': targets} if targets > 1 else {}))
        self._consumed.update(dict.fromkeys(seeds, name))
        return result

    def surface_point(self, host, *, fraction=.5, angle=0):
        """Symbolic analytic surface point; fraction is height and angle 0 is +Z."""
        key=self._seeds([host])[0]
        return self._surface_point(key, scalar(fraction), scalar(angle))

    def _surface_point(self, key, t, a):
        node=next(n for n in self.nodes if n['id']==key);g=node['geometry']
        if not 0<=t.evaluate(self.values)<=1:
            raise ProgramError('INVALID_SURFACE_ANCHOR','fraction must be between 0 and 1')
        if node['kind']=='place' and len(g['seeds'])==1:
            return Frame(g['origin'],g['rotation']).point(self._surface_point(g['seeds'][0],t,a))
        sine,cosine=trig_pair(a)
        if node['kind']=='ellipsoid':
            if g.get('approximate'):
                raise ProgramError('APPROXIMATE_SURFACE_ANCHOR',
                    'A guided ellipsoid has no exact analytic surface anchor; use native surface_patch for a fitted detail')
            rx,ry,rz=g['radii'];cx,cy,cz=g['center'];v=2*t-1
            radial=self.sqrt(1-v*v)
            return (cx+rx*radial*sine,cy+ry*v,cz+rz*radial*cosine)
        if g.get('axis') or g.get('origin') is not None:
            raise ProgramError('UNSUPPORTED_SURFACE_ANCHOR',
                'surface_point supports the default Y axis; use surface_patch or explicit coordinates')
        if node['kind']=='dome':
            r,h=g['radius'],g['height'];cx,base,cz=g['center']
            R=(r*r+h*h)/(2*h);dy=h*(t-1)
            radial=self.sqrt(-dy*(2*R+dy))
            return (cx+radial*sine,base+h*t,cz+radial*cosine)
        if node['kind']=='sectioned_solid' and len(g['sections'])==2:
            if any(len(s)==5 for s in g['sections']):
                raise ProgramError('UNSUPPORTED_SURFACE_ANCHOR',
                    'surface_point does not follow sections with centre offsets; use explicit coordinates')
            (y0,rx0,rz0),(y1,rx1,rz1)=g['sections']
        elif node['kind']=='revolve' and len(g['profile'])==2:
            (y0,rx0),(y1,rx1)=g['profile'];rz0,rz1=rx0,rx1
        else:
            raise ProgramError('UNSUPPORTED_SURFACE_ANCHOR',
                'Use a two-station sectioned_solid/revolve, dome, ellipsoid, or their single-seed placement')
        cx,cz=g['center_xz'];rx=rx0+(rx1-rx0)*t;rz=rz0+(rz1-rz0)*t
        return (cx+rx*sine,y0+(y1-y0)*t,cz+rz*cosine)

    def path_point(self, host, *, segment=0, fraction=.5):
        """Point on the actual declared Hermite centerline, not its polygon."""
        return self._path_anchor(self._seeds([host])[0], segment, scalar(fraction), False)

    def path_tangent(self, host, *, segment=0, fraction=.5):
        """Unit tangent of the declared Hermite centerline."""
        return self._path_anchor(self._seeds([host])[0], segment, scalar(fraction), True)

    def _path_anchor(self, key, segment, t, tangent):
        node=next(n for n in self.nodes if n['id']==key);g=node['geometry']
        if node['kind']=='place' and len(g['seeds'])==1:
            f=Frame(g['origin'],g['rotation'])
            p=self._path_anchor(g['seeds'][0],segment,t,tangent)
            return f.direction(p) if tangent else f.point(p)
        if node['kind'] not in {'tube','variable_tube'}:
            raise ProgramError('UNSUPPORTED_PATH_ANCHOR','Use tube, variable_tube or their single-seed placement')
        p=g['points']
        if g.get('bend_radius') is not None:
            # R-08: a pipe; segment is the straight run, fraction along the whole pipe from its start to the run end.
            from .shape_pipe import along, pipe_segments
            fraction=float(t.evaluate(self.values))
            if isinstance(segment,bool) or not isinstance(segment,int) or not 0<=segment<len(p)-1 or not 0<=fraction<=1:
                raise ProgramError('INVALID_PATH_ANCHOR','Use an existing integer segment and fraction in [0,1]')
            numeric=[[float(scalar(v).evaluate(self.values)) for v in q] for q in p]
            parts=pipe_segments(numeric,float(g['bend_radius'].evaluate(self.values)))
            runs=[s for s in parts if s[0]=='line']
            if segment<len(runs):
                a,b=runs[segment][1],runs[segment][2]
                point=[x+(y-x)*fraction for x,y in zip(a,b)]
                direction=[y-x for x,y in zip(a,b)]
                size=math.sqrt(sum(v*v for v in direction)) or 1.
                return tuple(scalar(v/size) for v in direction) if tangent else tuple(scalar(v) for v in point)
            point,direction=along(parts,fraction)
            return tuple(scalar(v) for v in (direction if tangent else point))
        if isinstance(segment,bool) or not isinstance(segment,int) or not 0<=segment<len(p)-1 or not 0<=t.evaluate(self.values)<=1:
            raise ProgramError('INVALID_PATH_ANCHOR','Use an existing integer segment and fraction in [0,1]')
        i=segment;a,b=p[i],p[i+1]
        u=tuple(y-x for x,y in zip(p[0],p[1])) if i==0 else tuple((y-x)/2 for x,y in zip(p[i-1],p[i+1]))
        v=tuple(y-x for x,y in zip(p[-2],p[-1])) if i==len(p)-2 else tuple((y-x)/2 for x,y in zip(p[i],p[i+2]))
        if tangent:
            result=tuple(x*(6*t*t-6*t)+y*(-6*t*t+6*t)+du*(3*t*t-4*t+1)+dv*(3*t*t-2*t) for x,y,du,dv in zip(a,b,u,v))
            length=self.sqrt(sum(x*x for x in result))
            if length.evaluate(self.values)<1e-10:
                raise ProgramError('DEGENERATE_PATH_ANCHOR','The requested path tangent is zero')
            return tuple(x/length for x in result)
        return tuple(x*(2*t*t*t-3*t*t+1)+y*(-2*t*t*t+3*t*t)+du*(t*t*t-2*t*t+t)+dv*(t*t*t-t*t) for x,y,du,dv in zip(a,b,u,v))

    def surface_patch(self, name, host, mask, thickness, *, offset=0, inward=False):
        """Offset native curved host faces, thicken, and clip to a solid mask."""
        seeds=self._seeds([host,mask])
        host_node=next(n for n in self.nodes if n['id']==seeds[0])
        if host_node['kind'] not in {'sectioned_solid','revolve','dome','ellipsoid'}:
            raise ProgramError('UNSUPPORTED_SURFACE_HOST',
                'Use a sectioned_solid, revolve, dome or ellipsoid host before Boolean consumption')
        if not isinstance(inward,bool):
            raise ProgramError('INVALID_DIRECTION','inward must be a boolean')
        result=self._add(name,'surface_patch',seeds=seeds,thickness=scalar(thickness),
                         offset=scalar(offset),inward=inward)
        self._consumed[seeds[1]] = name
        return result

    def revolve(self, name, profile, *, center_xz=(0, 0), axis='Y', origin=None, closed=False, angle=360):
        """Revolve a sparse (height, radius) profile, or an outline, about an axis through origin.

        Heights run along the axis from origin. The default is the model Y axis at center_xz.
        closed=True treats the profile as a closed outline that need not touch the axis:
        a ring, a bushing, a torus-like band. angle: degrees of the turn, right-hand about the axis (negative: the
        other way); stations start on the side of +X (axis Y or Z) or +Y (axis X).
        profile may be a model.outline with arcs and splines, whose plane holds the axis: axis is 'X', 'Y', 'Z'
        through origin or ((x, y, z), (dx, dy, dz)); the turn starts at the outline, which it consumes.
        """
        if isinstance(profile, (str, Component)):
            from .shape_constructors import revolve_outline
            if closed or any(scalar(v).op != 'literal' or scalar(v).args[0] != 0 for v in center_xz):
                raise ProgramError('INVALID_PROFILE', f"revolve '{name}': an outline is closed by itself and turns about "
                                   'axis through origin; closed and center_xz are for stations', component=name)
            return revolve_outline(self, name, profile, axis, origin, angle)
        if not 2 <= len(profile) <= 32 or any(len(p) != 2 for p in profile):
            raise ProgramError("INVALID_PROFILE", "Use 2-32 (height, radius) stations")
        if len(center_xz) != 2:
            raise ProgramError("INVALID_POINT", "center_xz must contain two numbers")
        if not isinstance(closed, bool):
            raise ProgramError('INVALID_PROFILE', 'closed must be a boolean')
        if closed and len(profile) < 3:
            raise ProgramError('INVALID_PROFILE', 'A closed profile needs at least three points')
        if scalar(angle).op != 'literal' or scalar(angle).args[0] != 360:
            from .shape_constructors import turned_stations
            return turned_stations(self, name, profile, axis, origin, center_xz, closed, angle)
        return self._add(name, "revolve",
                         profile=[tuple(scalar(v) for v in p) for p in profile],
                         center_xz=tuple(scalar(v) for v in center_xz),
                         **self._axis_options(axis, origin, center_xz),
                         **({'closed': True} if closed else {}))

    def sweep(self, name, path, outline, *, bend_radius=None):
        """A body of an outline carried along a path: a bead, a rail, a seal, a frame of any section. path: a model.curve
        or model.surface_curve, or a list of points: a spline, or straight runs with their corners rounded by bend_radius
        (<name>_Path). The outline (holes allowed) lies on a plane through the start of the path, best square to it:
        model.plane(name, curve=path); it is consumed, the path stays. For a cut or a join combine the body. Exact in the
        draft for a path in one plane and for runs with bends; along a curve in space the section may stand a little
        turned in SolidWorks (listed in estimated)."""
        from .shape_constructors import sweep
        return sweep(self, name, path, outline, bend_radius)

    def torus(self, name, radius, tube_radius, *, center=(0, 0, 0), axis='Y', angle=360):
        """A ring of round section tube_radius whose middle line has radius about axis through center; angle: a part
        of it, starting on the side of +X (axis Y or Z) or +Y (axis X). Internal nodes: <name>_Circle, <name>_Plane."""
        from .shape_constructors import torus
        return torus(self, name, radius, tube_radius, center, axis, angle)

    def surface_panel(self, name, *, radius, angles, heights, depth, host='cylinder', axis='Y',
                      origin=(0, 0, 0), mode='cut', outline='rect', line_width=None, corner_radius=0,
                      reach=None):
        """A panel, recess or panel outline on a cylinder or sphere about axis: one line, one component.

        angles=(a0, a1) in degrees about the axis (Y: 0 = +Z toward +X; X: 0 = +Y toward +Z;
        Z: 0 = +X toward +Y); heights=(h0, h1) along the axis from origin (the sphere centre for
        host='sphere'). outline='rect' is the whole panel, 'frame' a groove line_width wide centred
        on its four edges. mode='cut' gives a cutter from depth below the surface to reach above it
        (combine it as a difference), mode='raise' a panel depth high that sinks into the host
        (combine it as a union). Natively the panel is one sweep of its section along an arc about
        the axis; a frame is the swept outline minus the swept opening, inside the same component.
        """
        identifier(name)
        if host not in {'cylinder', 'sphere'}:
            raise ProgramError('INVALID_PANEL', "host is 'cylinder' or 'sphere'", component=name)
        if axis not in AXES:
            raise ProgramError('INVALID_AXIS', 'axis is X, Y or Z', component=name)
        if mode not in {'cut', 'raise'} or outline not in {'rect', 'frame'}:
            raise ProgramError('INVALID_PANEL', "mode is 'cut' or 'raise'; outline is 'rect' or 'frame'",
                               component=name)
        if not isinstance(angles, (list, tuple)) or len(angles) != 2 or not isinstance(heights, (list, tuple)) \
                or len(heights) != 2:
            raise ProgramError('INVALID_PANEL', 'angles and heights are (start, end) pairs', component=name)
        values = self.values
        a0, a1 = (scalar(v) for v in angles)
        h0, h1 = (scalar(v) for v in heights)
        r, d = scalar(radius), scalar(depth)
        if not (scalar(corner_radius).op == 'literal' and scalar(corner_radius).args[0] == 0):
            raise ProgramError('UNSUPPORTED_PANEL', 'corner_radius on a curved panel is not supported yet; use 0 '
                               '(a rounded recess can be cut with a rounded_prism along the panel normal)',
                               component=name)
        span = a1.evaluate(values) - a0.evaluate(values)
        if not 0 < span < 360 or h1.evaluate(values) <= h0.evaluate(values):
            raise ProgramError('INVALID_PANEL', 'angles must increase by less than 360 degrees and heights must '
                               'increase', component=name, angles=[a0.evaluate(values), a1.evaluate(values)],
                               heights=[h0.evaluate(values), h1.evaluate(values)])
        if r.evaluate(values) <= 0 or d.evaluate(values) <= 0 or d.evaluate(values) >= r.evaluate(values):
            raise ProgramError('INVALID_PANEL', 'radius and depth must be positive, depth below the radius',
                               component=name)
        reach = scalar(reach) if reach is not None else scalar(max(1., 2 * d.evaluate(values)))
        if mode == 'cut':
            inner, outer = r - d, r + reach
        else:
            # A raised panel sinks half its height into the host, so the union shares volume, not faces.
            inner, outer = r - d * .5, r + d
        if outline == 'rect':
            sectors = [panel_sector(inner, outer, h0, h1, a0, a1)]
        else:
            if line_width is None:
                raise ProgramError('INVALID_PANEL', "outline='frame' needs line_width", component=name)
            w = scalar(line_width)
            if not 0 < w.evaluate(values) < min(h1.evaluate(values) - h0.evaluate(values),
                                                math.radians(span) * r.evaluate(values)) / 2:
                raise ProgramError('INVALID_PANEL', 'line_width must be positive and under half the panel',
                                   component=name)
            half = w / 2
            delta = half / r * (180 / math.pi)          # Half the line width as an angle at the radius.
            # The opening reaches past the outline on both radial sides: no coincident faces.
            margin = min(.5, inner.evaluate(values) / 4)
            sectors = [panel_sector(inner, outer, h0 - half, h1 + half, a0 - delta, a1 + delta),
                       panel_sector(inner - margin, outer + margin, h0 + half, h1 - half, a0 + delta, a1 - delta)]
        options = {} if axis == 'Y' else {'axis': axis}
        origin = vector(origin)
        if any(v.op != 'literal' or v.args[0] != 0 for v in origin):
            options['origin'] = origin
        return self._add(name, 'surface_panel', host=host, outline=outline, sectors=sectors, **options)

    def mirror(self, name, components, *, plane="Right"):
        """The image of components in a plane: 'Front', 'Top', 'Right' or a model.plane. The components stay, the
        result holds the images."""
        from .shape_constructors import mirror_geometry
        seeds = self._seeds(components, output=('solid', 'sheet'))
        outputs = {self._outputs[seed] for seed in seeds}
        if len(outputs) > 1:
            raise ProgramError('INVALID_COMPONENT_TYPE', f"mirror '{name}': mirror solids and surfaces separately",
                               component=name, seeds=seeds)
        result = self._add(name, "mirror", seeds=seeds, **mirror_geometry(self, name, plane))
        self._outputs[name] = outputs.pop()
        return result

    def pattern(self, name, components, *, count, step=None, axis=None, center=(0, 0, 0), angle=None, along=None,
                spacing=None, follow=True):
        """One native body pattern; like mirror it copies its input, so the component holds the copies.

        step=(dx, dy, dz): a row. axis='X'|'Y'|'Z' (through center) or ((x, y, z), (dx, dy, dz)): a circle, full or
        with angle degrees between neighbours (right-hand about the axis, negative the other way). along=<curve>:
        copies along a model.curve or surface_curve, the components standing at its start: evenly over all of it or
        spacing mm apart (along the curve), turned with it or, follow=False, only shifted (natively a Move/Copy each).
        """
        from .shape_constructors import pattern_geometry
        seeds = self._seeds(components)
        return self._add(name, 'pattern', seeds=seeds, **pattern_geometry(self, name, count, step, axis, center, angle,
                                                                          along, spacing, follow))

    def scale(self, name, component, factors, *, about=(0, 0, 0)):
        """Stretch a component by one factor or by three (along X, Y and Z) about a point that stays where it is.
        Consumes the component."""
        from .shape_constructors import scale_node
        return scale_node(self, name, component, factors, about)

    def compile(self):
        unknown = sorted(set(self.overrides) - set(self.parameters))
        if unknown:
            raise ProgramError("UNKNOWN_PARAMETER", "Unknown parameter overrides", names=unknown)
        if not self.nodes:
            raise ProgramError("EMPTY_PROGRAM", "The program creates no shapes")
        self._spent_sheets()
        resolved = []
        body_counts = {}
        self._freeform_plans = {}
        for node in self.nodes:
            try:
                resolved.append(self._compile_node(node, body_counts))
            except ProgramError as exc:
                self._locate(exc, node)
                raise
        plane_cuts = self._size_half_spaces(resolved, body_counts) if self._half_spaces else []
        from .shape_folders import plan_folders
        folders = plan_folders(self.nodes, self.folder_placed, self.folder_lists, self.folder_lines)
        source_graph = encode({"parameters": self.parameters, "nodes": self.nodes})
        digest = hashlib.sha256(json.dumps(
            source_graph, sort_keys=True, allow_nan=False).encode()).hexdigest()
        return {"schema_version": 1, "unit": "mm", "up_axis": "Y",
                "parameters": self.parameters, "nodes": resolved,
                "source_graph": source_graph, "program_hash": digest,
                "native_parameter_bindings": False,
                "evaluated_parameters":sorted(self.evaluated_parameters),
                # Program line of each component, for warnings; not part of the hash. A component made
                # inside a helper also has the top-level line that called the helper.
                "component_lines": {name: lines[0] for name, lines in self.lines.items() if lines[0]},
                "component_call_lines": {name: lines[1] for name, lines in self.lines.items()
                                         if lines[1] and lines[1] != lines[0]},
                **({"parameter_lines": {name: line for name, line in self.parameter_lines.items() if line}}
                   if any(self.parameter_lines.values()) else {}),
                **({"accepted_warnings": list(self.accepted_warnings)} if self.accepted_warnings else {}),
                **({"appearances": self._checked_appearances()} if self.appearances else {}),
                **({"part_color": dict(self.part_colour)} if self.part_colour else {}),
                # R-03: how export_model prints the bodies; not part of the hash.
                **({"print": self._checked_print()} if any(self.print_rules.values()) else {}),
                # R-09/R-11: warnings of the pattern helpers; H-21: branches chosen at the parameter values.
                **({"pattern_warnings": list(self.pattern_warnings) + [
                    {'code': 'BRANCH_FIXED_AT_BUILD', 'line': item['line'], 'parameters': sorted(item['parameters']),
                     'action': 'this comparison is decided when the program runs: an edit with other parameters '
                               'runs it again, a native parameter changed in SolidWorks does not switch it'}
                    for item in self.branches.values()]} if self.pattern_warnings or self.branches else {}),
                **({"footprints": list(self.footprint_sources)} if self.footprint_sources else {}),
                **({"branches": [{'line': item['line'], 'parameters': sorted(item['parameters']),
                                  'results': item['results']} for item in self.branches.values()]}
                   if self.branches else {}),
                # The recipes (S7) and the nodes each one made, for the draft checks; not part of the hash.
                **({"recipes": [dict(item) for item in self.recipes]} if self.recipes else {}),
                # R-01: every half space with its plane, size and targets, for PLANE_CUT_PARTIAL; not part of the hash
                # (the sizes are in the slab nodes).
                **({"plane_cuts": plane_cuts} if plane_cuts else {}),
                # Feature tree folders (model.folder, 6.46.0rc66); not part of the hash.
                **({"folders": folders} if folders else {})}

    def _size_half_spaces(self, resolved, body_counts):
        """The slabs of half spaces without size cover their targets.

        The targets: the component of plane_cut, else the other inputs of every combine that takes the half space, and
        every body the half space reaches through unions, placements, mirrors and patterns, else every body of the
        program. Their box comes from the convex pieces of the draft (an upper bound of the built extents) or from its
        exact solid; the slab side is 2 x the distance from point to the farthest corner + 10 mm, rounded up to whole
        mm, and goes into the slab node itself (source and compiled), so the native prism is the same. A target without
        a box is an error: the slab would cut a part of it. Answers the plane cuts for the draft check
        PLANE_CUT_PARTIAL.
        """
        from .plane_reach import farthest, plane_reach, target_box
        from .shape_draft import _bounds, draft_components
        index = {node['id']: position for position, node in enumerate(resolved)}
        drafted = None
        cuts = []
        for name, cut in self._half_spaces.items():
            if name not in index or cut['slab'] not in index:
                continue
            point = [float(v.evaluate(self.values)) for v in cut['point']]
            targets = [cut['target']] if cut['target'] else [
                seed for node in resolved if node['kind'] == 'combine' and name in node['geometry']['seeds']
                for seed in node['geometry']['seeds'] if seed != name]
            size = cut['size'].evaluate(self.values) if cut['size'] is not None else None
            cuts_of, keeps_of = plane_reach(resolved, name, point, cut['normal'])
            reached = [(entry['target'], entry['planes']) for entry in cuts_of] + \
                      [(target, entry['planes']) for entry in keeps_of for target in entry['targets']]
            targets += [key for key in dict.fromkeys(key for key, _ in reached) if key not in targets]
            if size is None:
                if drafted is None:
                    drafted = draft_components({'nodes': resolved}, solids=False)
                bodies = targets or [key for key, item in drafted.items()
                                     if not item.get('helper') and key not in (name, cut['slab'])]
                boxes = {}
                for key in bodies:
                    if key in drafted:
                        # Without a target the half space cuts nothing: what the pieces show is enough for it.
                        boxes[key] = target_box(key, resolved, drafted) if targets else _bounds(drafted[key]['pieces'])
                unknown = [key for key in targets if not boxes.get(key)]
                if unknown:
                    raise ProgramError('HALF_SPACE_SIZE_UNKNOWN', f"half_space '{name}': the draft has no extents of "
                                       f"{', '.join(unknown)}, so its slab cannot be sized to it; give size= (mm)",
                                       component=name, targets=unknown)
                boxes = {key: box for key, box in boxes.items() if box}
                if boxes:
                    low = [min(float(box[0][axis]) for box in boxes.values()) for axis in range(3)]
                    high = [max(float(box[1][axis]) for box in boxes.values()) for axis in range(3)]
                    reach = farthest([point], (low, high))
                    # A copy of the half space covers its target with the same slab.
                    for key, planes in reached:
                        if key in boxes:
                            reach = max(reach, farthest([place for place, _ in planes], boxes[key]))
                    size = float(math.ceil(2 * reach + AUTO_SLAB_MARGIN_MM))
                    if any(not _bounds(drafted[key]['pieces']) for key in boxes):
                        # Those targets had the provisional slab before: where it was enough, a saved part keeps it.
                        size = max(size, AUTO_SLAB_MM)
                    slab = self.nodes[index[cut['slab']]]
                    half = scalar(size / 2)
                    slab['geometry'].update(points=[(-half, -half), (half, -half), (half, half), (-half, half)],
                                            depth=scalar(size), center=(scalar(0), scalar(0), half))
                    resolved[index[cut['slab']]] = self._compile_node(slab, body_counts)
                else:
                    size = AUTO_SLAB_MM
            cuts.append({'name': name, 'point': point, 'normal': list(cut['normal']), 'size': size,
                         'auto': cut['size'] is None, **({'targets': targets} if targets else {})})
        return cuts

    def _checked_print(self):
        known = {node['id'] for node in self.nodes}
        named = set(self.print_rules['settings'])
        for item in self.print_rules['groups'] + self.print_rules['options']:
            # replaces is left out: the replaced bodies of an assembly's option may be in another part (the AMS
            # variants of a game model replace a door of the building and an arm of the crane).
            named.update(item['components'])
        unknown = sorted(named - known)
        if unknown:
            raise ProgramError('UNKNOWN_COMPONENT', 'model.print_* names no component: ' + ', '.join(unknown),
                               components=unknown)
        return {key: (dict(value) if isinstance(value, dict) else [dict(item) for item in value])
                for key, value in self.print_rules.items() if value}

    def _checked_appearances(self):
        known = {node['id'] for node in self.nodes}
        unknown = sorted({rule['component'] for rule in self.appearances} - known)
        if unknown:
            raise ProgramError('UNKNOWN_COMPONENT', 'model.appearance names no component: ' + ', '.join(unknown),
                               components=unknown)
        return [dict(rule) for rule in self.appearances]

    def _locate(self, exc, node):
        """Name the component, its kind and its program line in an error about one node."""
        exc.details.setdefault('component', node['id'])
        exc.details.setdefault('kind', node['kind'])
        line, top = self.lines.get(node['id'], (None, None))
        if line is not None:
            exc.details.setdefault('line', line)
            if top is not None and top != line:
                exc.details.setdefault('call_line', top)

    def _compile_node(self, node, body_counts):
        """Resolve and validate one node; ProgramError details name the place that is wrong."""
        g = resolve(node["geometry"], self.values)
        kind, name = node["kind"], node["id"]
        count = 1
        if kind in {'mirror','place','scale'}: count = sum(body_counts[s] for s in g['seeds'])
        elif kind == 'pattern':
            count = sum(body_counts[s] for s in g['seeds']) * (g['count'] - 1)
            if 'step' in g and sum(v*v for v in g['step']) < 1e-12:
                raise ProgramError('INVALID_PATTERN', f"pattern '{name}': the step has no length")
        elif kind in {'fillet','chamfer'}:
            # A component of several bodies gets a feature per body.
            count = body_counts[g['seeds'][0]]
            if not 1 <= count <= 64:
                raise ProgramError('INVALID_EDGE_SCOPE', f"{kind} '{name}' needs a component with 1 to 64 bodies "
                                   f"({g['seeds'][0]} has {count})", bodies=count)
            from .shape_edges import check_sizes
            check_sizes(kind, name, g)
            if count > 1:
                g = {**g, 'pieces': count}
        elif kind == 'combine':
            if g['operation']=='difference':
                # Several targets (targets=, or one component of several bodies) are cut one by one; each
                # keeps a body, so fewer than that cannot be meant.
                chosen=g['seeds'][:int(g.get('targets') or 1)]
                bodies=sum(body_counts[s] for s in chosen)
                if bodies!=1 and g['expected_bodies']<bodies:
                    raise ProgramError('INVALID_BOOLEAN_TARGET',
                                       f"combine '{name}': {', '.join(chosen)} {'has' if len(chosen)==1 else 'have'} "
                                       f"{bodies} bodies and every one is cut: set expected_bodies to {bodies} (more "
                                       'when the cut splits one)', target=chosen[0], target_bodies=bodies)
            count=g['expected_bodies']
        elif kind=='surface_patch':
            if any(body_counts[s]!=1 for s in g['seeds']):
                raise ProgramError('INVALID_SURFACE_SCOPE',
                                   f"surface_patch '{name}': host and mask must each have one body")
            if g['thickness']<=0:
                raise ProgramError('INVALID_THICKNESS', f"surface_patch '{name}': thickness must be positive",
                                   value=g['thickness'])
        elif kind in FREEFORM_KINDS:
            count = self._freeform_node(kind, name, g, body_counts)
        elif kind == 'anchored_extrude':
            if body_counts[g['seeds'][0]] != 1:
                raise ProgramError('ANCHOR_BODY_SCOPE', 'An anchor host must own exactly one body')
            if min(g['profile_values']) <= 0 or abs(g['depth']) < 1e-5:
                raise ProgramError('INVALID_ANCHOR_PROFILE', 'Profile sizes must be positive and depth must be nonzero')
            if g['profile_kind'] == 'rounded_rectangle' and g['profile_values'][2] >= min(g['profile_values'][:2])/2:
                raise ProgramError('INVALID_ANCHOR_PROFILE',
                    'Corner radius must be less than half the smaller size; for a full-round end use a circle '
                    'profile or a rounded_prism slot')
        body_counts[name]=count
        if kind == "sectioned_solid":
            for index, section in enumerate(g["sections"]):
                rx, rz = section[1], section[2]
                if rx <= 0 or rz <= 0:
                    raise ProgramError("INVALID_RADIUS", f"sectioned_solid '{name}', section {index+1}: "
                                       f"radii ({rx:g}, {rz:g}) must be positive", station=index+1, index=index)
            self._ordered([s[0] for s in g["sections"]], name, kind)
        elif kind == "revolve":
            profile = g["profile"]
            for index, (_, r) in enumerate(profile):
                if r < 0:
                    raise ProgramError("INVALID_RADIUS", f"revolve '{name}', station {index+1}: radius {r:g} "
                                       "is negative", station=index+1, index=index, value=r)
            if not any(r > 0 for _, r in profile):
                raise ProgramError("INVALID_RADIUS", f"revolve '{name}': every radius is zero")
            if g.get('closed'):
                simple_outline([(r, h) for h, r in profile], name, labels=('radius', 'height'),
                               what=f"revolve '{name}'")
            else:
                # A vertical step is two stations at one height: a flat ring face.
                self._ordered([s[0] for s in profile], name, kind, strict=False)
                self._steps(profile, name)
        elif kind == 'prism':
            if g['depth'] <= 0:
                raise ProgramError('INVALID_PROFILE', f"prism '{name}': depth {g['depth']:g} must be positive",
                                   value=g['depth'])
            labels = PRISM_PLANE_AXES[g.get('axis', 'Z')]
            center = dict(zip('xyz', g['center']))
            simple_outline(g['points'], name, labels=labels, what=f"prism '{name}'",
                           offset=(center[labels[0]], center[labels[1]]))
        elif kind in {'tube', 'variable_tube'}:
            radii = [g['radius']] if kind == 'tube' else g['radii']
            for index, r in enumerate(radii):
                if r <= 0:
                    raise ProgramError("INVALID_RADIUS", f"{kind} '{name}': radius {r:g} must be positive",
                                       value=r, **({'station': index+1} if kind == 'variable_tube' else {}))
            for index, (a, b) in enumerate(zip(g["points"], g["points"][1:])):
                if math.dist(a, b) < 1e-5:
                    raise ProgramError("DEGENERATE_PATH", f"{kind} '{name}': points {index+1} and {index+2} coincide",
                                       point=index+1, at=[round(v, 4) for v in a])
            for index, (a, b, c) in enumerate(zip(g['points'], g['points'][1:], g['points'][2:])):
                if math.dist(a, c) < 1e-5:
                    raise ProgramError('DEGENERATE_PATH', f"{kind} '{name}': the path doubles back at point "
                                       f"{index+2} with a zero tangent", point=index+2,
                                       at=[round(v, 4) for v in b])
        elif kind == 'ellipsoid':
            if any(r <= 0 for r in g['radii']):
                raise ProgramError('INVALID_RADIUS', f"ellipsoid '{name}': radii {[round(r, 4) for r in g['radii']]} "
                                   "must be positive")
        elif kind == 'rounded_prism':
            limit = min(g['width'],g['height'])/2
            # Equality is the slot (stadium) profile; allow for float noise in the expressions.
            if min(g['width'],g['height'],g['depth']) <= 0 or not 0 <= g['corner_radius'] <= limit*(1+1e-9):
                raise ProgramError('INVALID_ROUNDED_PRISM',
                    f"rounded_prism '{name}': sizes must be positive and 0 <= corner_radius "
                    f"({g['corner_radius']:g}) <= min(width, height)/2 ({limit:g})")
        elif kind == 'surface_panel':
            self._panel_sectors(g, name)
        elif kind == 'loft':
            self._ordered([s[0] for s in g['sections']], name, kind)
            labels = {'Z': ('x', 'y'), 'Y': ('x', 'z'), 'X': ('y', 'z')}[g.get('axis', 'Z')]
            for index, (_, points) in enumerate(g['sections']):
                simple_outline(points, name, labels=labels, what=f"loft '{name}', section {index+1}")
        elif kind == "dome":
            if not (0 < g["height"] <= g["radius"]):
                raise ProgramError("INVALID_DOME", f"dome '{name}': a spherical cap needs 0 < height "
                                   f"({g['height']:g}) <= radius ({g['radius']:g})")
        numbers = []
        def collect(v):
            if isinstance(v, (int, float)):
                numbers.append(abs(v))
            elif isinstance(v, (list, tuple)):
                for item in v:
                    collect(item)
        collect(list(g.values()))
        if numbers and max(numbers) > 1e6:
            raise ProgramError("MODEL_SIZE_LIMIT", "Model coordinates exceed 1 km")
        return {**node, "geometry": g}

    def _freeform_node(self, kind, name, g, body_counts):
        """Check a plane, outline, curve, extrude or surface with its native plan; the number of solid bodies it
        makes."""
        plan = plan_freeform(kind, name, g, self._freeform_plans)
        self._freeform_plans[name] = plan
        if kind in SWEPT_KINDS:
            from .shape_sweeps import bodies
            return bodies(kind, plan, body_counts)
        if kind in SHEET_KINDS:
            if kind == 'cut_with_surface':
                if body_counts[plan['target']] != 1:
                    raise ProgramError('SURFACE_BODY_SCOPE', f"cut_with_surface '{name}': the target {plan['target']} "
                                       f"has {body_counts[plan['target']]} bodies; it must have one",
                                       target=plan['target'])
                return 1
            return 1 if self._outputs[name] == 'solid' else 0
        if kind == 'groove':
            if body_counts[plan['host']] != 1:
                raise ProgramError('GROOVE_BODY_SCOPE', f"groove '{name}': the host {plan['host']} has "
                                   f"{body_counts[plan['host']]} bodies; it must have one", host=plan['host'])
            return 1
        if kind == 'split_region':
            if body_counts[plan['host']] != 1:
                raise ProgramError('SPLIT_BODY_SCOPE', f"split_region '{name}': the host {plan['host']} has "
                                   f"{body_counts[plan['host']]} bodies; it must have one", host=plan['host'])
            return 0
        if kind == 'cosmetic_thread':
            if body_counts[plan['host']] != 1:
                raise ProgramError('THREAD_BODY_SCOPE', f"thread '{name}': the host {plan['host']} has "
                                   f"{body_counts[plan['host']]} bodies; it must have one", host=plan['host'])
            return 0
        if kind in HELPER_KINDS:
            if kind == 'surface_curve' and body_counts[g['seeds'][0]] != 1:
                raise ProgramError('INVALID_SURFACE_SCOPE', f"surface_curve '{name}': the host "
                                   f"{g['seeds'][0]} must have one body", host=g['seeds'][0])
            return 0
        seeds, roles = g['seeds'], g['roles']
        for role, what in (('body', 'the end body'), ('face_host', 'the host of the end face')):
            if role in roles and body_counts[seeds[roles[role]]] != 1:
                raise ProgramError('EXTRUDE_BODY_SCOPE', f"extrude '{name}': {what} {seeds[roles[role]]} has "
                                   f"{body_counts[seeds[roles[role]]]} bodies; it must have one",
                                   target=seeds[roles[role]])
        if plan['operation'] == 'new':
            return plan['outer_loops']
        if plan['operation'] == 'join':
            if body_counts[plan['scope'][0]] != 1:
                raise ProgramError('EXTRUDE_BODY_SCOPE', f"extrude '{name}': a join merges into one body; "
                                   f"{plan['scope'][0]} has {body_counts[plan['scope'][0]]}", target=plan['scope'][0])
            return 1
        return plan.get('expected_bodies') or sum(body_counts[key] for key in plan['scope'])

    @staticmethod
    def _panel_sectors(g, name):
        """Each swept sector of a panel: positive span up to 180 degrees, rising heights, a real band."""
        parts = ['panel'] if len(g['sectors']) == 1 else ['outline', 'opening']
        for part, sector in zip(parts, g['sectors']):
            (h0, h1), (a0, a1) = sector['heights'], sector['angles']
            inner, outer = sector['inner'], sector['outer']
            if not 0 < a1 - a0 <= 180 + 1e-9:
                raise ProgramError('INVALID_PANEL', f"surface_panel '{name}': the {part} spans {a1 - a0:g} degrees "
                                   f"({a0:g} to {a1:g}); one panel spans at most 180, split a wider one",
                                   part=part, angles=[a0, a1])
            if h1 <= h0:
                raise ProgramError('INVALID_PANEL', f"surface_panel '{name}': the {part} heights {h0:g} to {h1:g} "
                                   "must increase", part=part, heights=[h0, h1])
            if not 0 < inner < outer:
                raise ProgramError('INVALID_PANEL', f"surface_panel '{name}': the {part} needs 0 < inner radius "
                                   f"({inner:g}) < outer radius ({outer:g})", part=part)
            if g['host'] == 'sphere' and max(abs(h0), abs(h1)) >= inner:
                raise ProgramError('INVALID_PANEL', f"surface_panel '{name}': the {part} heights {h0:g} to {h1:g} "
                                   f"leave the sphere band (inner radius {inner:g}); keep them between "
                                   f"{-inner:g} and {inner:g} from the centre", part=part, heights=[h0, h1])

    @staticmethod
    def _ordered(values, name=None, kind='sectioned_solid', strict=True):
        """Heights along the axis: strictly increasing, or non-decreasing for an open revolve."""
        for index, (a, b) in enumerate(zip(values, values[1:]), start=1):
            if b < a or (strict and b <= a):
                what = 'section' if kind == 'sectioned_solid' else 'station'
                relation = 'is not above' if strict else 'is below'
                raise ProgramError(
                    "SECTION_ORDER",
                    f"{kind} '{name}', {what} {index+1}: height {b:g} {relation} {what} {index} ({a:g})",
                    station=index+1, index=index, value=b, previous=a, strict=strict)

    @staticmethod
    def _steps(profile, name):
        """Open revolve: a step is exactly two stations at one height with different radii."""
        for index, ((h0, r0), (h1, r1)) in enumerate(zip(profile, profile[1:]), start=1):
            if abs(h1 - h0) <= 1e-9 and abs(r1 - r0) <= 1e-9:
                raise ProgramError('INVALID_PROFILE', f"revolve '{name}', station {index+1} repeats station {index} "
                                   f"({h1:g}, {r1:g})", station=index+1, index=index)
        for index, (a, b, c) in enumerate(zip(profile, profile[1:], profile[2:]), start=1):
            if abs(a[0] - b[0]) <= 1e-9 and abs(b[0] - c[0]) <= 1e-9:
                raise ProgramError('INVALID_PROFILE', f"revolve '{name}', stations {index}-{index+2} share the "
                                   f"height {b[0]:g}: a step has exactly two stations at one height",
                                   station=index+2, index=index+1)


def apply_patch(source, patch):
    """Apply ordered {old, new} replacements; every old must match exactly once."""
    if not isinstance(source, str):
        raise ProgramError('INVALID_PATCH', 'There is no embedded program text to patch')
    if not isinstance(patch, (list, tuple)) or not 1 <= len(patch) <= 64:
        raise ProgramError('INVALID_PATCH', 'patch must be a list of 1-64 {old, new} replacements')
    for index, item in enumerate(patch):
        if (not isinstance(item, dict) or set(item) != {'old', 'new'} or
                not isinstance(item['old'], str) or not isinstance(item['new'], str) or not item['old']):
            raise ProgramError('INVALID_PATCH', 'Each replacement needs a non-empty string old and a string new',
                               index=index)
        found = source.count(item['old'])
        if found == 0:
            raise ProgramError('PATCH_NOT_FOUND', 'old text does not occur in the program at this step',
                               index=index, old=item['old'][:200])
        if found > 1:
            raise ProgramError('PATCH_NOT_UNIQUE', 'old text occurs more than once; add surrounding context',
                               index=index, old=item['old'][:200], matches=found)
        source = source.replace(item['old'], item['new'], 1)
    return source


def changed_line_count(before, after):
    """Lines of the new text that differ from the old one, deletions included."""
    import difflib
    matcher = difflib.SequenceMatcher(None, before.splitlines(), after.splitlines(), autojunk=False)
    return sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in matcher.get_opcodes() if tag != 'equal')


def simple_outline(points, name, labels=('a', 'b'), what=None, offset=(0., 0.)):
    """Reject a closed outline with repeated points, crossing edges or no area; before any CAD call.

    Segment k runs from point k to point k+1 (1-based; the last one closes back to point 1).
    Errors name the points or segments and the place in the outline plane; labels name its
    two coordinates (for a prism the model axes, for a closed revolve radius and height) and
    offset moves the reported place into model coordinates (the centre of a prism).
    """
    what = what or f"outline '{name}'"
    count = len(points)
    edges = [(points[i], points[(i+1) % count]) for i in range(count)]
    for index, (a, b) in enumerate(edges):
        if math.dist(a, b) < 1e-6:
            at = [round(a[0] + offset[0], 4), round(a[1] + offset[1], 4)]
            raise ProgramError('INVALID_PROFILE',
                               f'{what}: points {index+1} and {(index+1) % count + 1} coincide at '
                               f'({labels[0]} {at[0]:g}, {labels[1]} {at[1]:g})', component=name, point=index+1,
                               at=at, plane_axes=list(labels))
    area = sum(a[0]*b[1] - b[0]*a[1] for a, b in edges) / 2
    if abs(area) < 1e-9:
        raise ProgramError('INVALID_PROFILE', f'{what}: the outline encloses no area', component=name)

    def side(p, q, r):
        return (q[0]-p[0])*(r[1]-p[1]) - (q[1]-p[1])*(r[0]-p[0])
    for i in range(count):
        for j in range(i+1, count):
            if j == i or (j+1) % count == i or (i+1) % count == j:
                continue        # Neighbouring edges share a vertex by construction.
            (a, b), (c, d) = edges[i], edges[j]
            if side(a, b, c)*side(a, b, d) < 0 and side(c, d, a)*side(c, d, b) < 0:
                # Where the two segments meet, in the coordinates of the outline plane.
                t = side(c, d, a) / (side(c, d, a) - side(c, d, b))
                at = [round(a[0] + t*(b[0]-a[0]) + offset[0], 4), round(a[1] + t*(b[1]-a[1]) + offset[1], 4)]
                raise ProgramError('INVALID_PROFILE',
                                   f'{what}: segments {i+1} and {j+1} cross at '
                                   f'({labels[0]} {at[0]:g}, {labels[1]} {at[1]:g})',
                                   component=name, segments=[i+1, j+1], at=at, plane_axes=list(labels),
                                   segment_points=[[i+1, (i+1) % count + 1], [j+1, (j+1) % count + 1]])


def _number(value, name):
    """A plain number from a number or a constant expression; parameters cannot go through name()."""
    if isinstance(value, Expr):
        if value.op == 'literal':
            return value.args[0]
        if not _parameters_in(value):
            return value.evaluate({})
        raise ProgramError('SYMBOLIC_FUNCTION',
                           f'{name}() of a parameter expression has no native equation: only +, -, *, /, sin, cos, '
                           f'sqrt (and tan, hypot, radians, degrees built from them) follow a parameter. Use '
                           f'model.value(...) to fix the value at build time, or compute the angle from sin/cos')
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProgramError('INVALID_NUMBER', f'{name}() expects a number')
    return float(value)


def _parameters_in(expr):
    if not isinstance(expr, Expr):
        return False
    if expr.op == 'parameter':
        return True
    return any(_parameters_in(arg) for arg in expr.args)


def math_functions(model):
    """Math of shape programs. sin, cos, sqrt, tan, hypot, radians and degrees follow a parameter into native
    equations (an argument with a parameter gives an expression) and give plain numbers otherwise, so a helper can
    compare, take abs() or raise to a power what they return; the rest take numbers only.

    Until 6.44 sin, cos and sqrt gave an expression for numbers too (found writing car-body-lite: sin(0.5) > 0 and
    abs(sqrt(4)) raised TypeError while tan and hypot gave numbers). The evaluated geometry is the same to the bit, so
    a part saved before keeps every component on its next edit; program_hash (taken from the expression graph)
    differs, and an equation curve that multiplies a parameter by such a constant is written once more with its
    factors in the other order (the same value).
    """
    def symbolic(value):
        return isinstance(value, Expr) and _parameters_in(value)

    def sin(x):
        return model.sin(x) if symbolic(x) else math.sin(_number(x, 'sin'))

    def cos(x):
        return model.cos(x) if symbolic(x) else math.cos(_number(x, 'cos'))

    def sqrt(x):
        return model.sqrt(x) if symbolic(x) else math.sqrt(_number(x, 'sqrt'))

    def tan(x):
        return model.sin(x) / model.cos(x) if symbolic(x) else math.tan(_number(x, 'tan'))

    def hypot(*values):
        if any(symbolic(v) for v in values):
            return model.sqrt(sum(scalar(v) * scalar(v) for v in values))
        return math.hypot(*(_number(v, 'hypot') for v in values))

    def radians(x):
        return scalar(x) * (math.pi / 180) if symbolic(x) else math.radians(_number(x, 'radians'))

    def degrees(x):
        return scalar(x) * (180 / math.pi) if symbolic(x) else math.degrees(_number(x, 'degrees'))

    def numeric(name, function):
        return lambda *args: function(*(_number(v, name) for v in args))

    functions = {'sin': sin, 'cos': cos, 'sqrt': sqrt, 'tan': tan, 'hypot': hypot, 'radians': radians,
                 'degrees': degrees}
    for name in ('atan', 'asin', 'acos', 'atan2', 'floor', 'ceil', 'exp', 'log', 'fabs', 'copysign'):
        functions[name] = numeric(name, getattr(math, name))
    functions['e'] = math.e
    return functions


def bounded_range(*args):
    result = range(*args)
    if len(result) > 10000:
        raise ProgramError("PROGRAM_LIMIT", "range() is limited to 10000 entries")
    return result


def run_program(code, parameters=None, *, recipe_versions=None):
    """Run trusted local modeling code with accidental-I/O and loop guards.

    This is not an adversarial security sandbox. No COM object is exposed.
    Compilation and all validation finish before any CAD mutation begins.
    """
    if not isinstance(code, str) or len(code) > 150000:
        raise ProgramError("PROGRAM_LIMIT", "Code must be a string below 150000 characters")
    try:
        return _run_program(code, parameters, recipe_versions)
    except ProgramError as exc:
        # Every error raised here is fixed by changing the program, not by repeating the call.
        exc.fix = 'code'
        line = exc.details.get('line')
        if isinstance(line, int) and 'source_line' not in exc.details:
            lines = code.splitlines()
            if 1 <= line <= len(lines):
                exc.details['source_line'] = lines[line - 1].strip()[:200]
        raise


def _include_line(traceback):
    """{'include', 'include_line'}: the line of an included file an exception came from."""
    found = {}
    while traceback is not None:
        name = traceback.tb_frame.f_code.co_filename
        if name.startswith(PROGRAM_FILE + ' '):
            found = {'include': name[len(PROGRAM_FILE) + 1:], 'include_line': traceback.tb_lineno}
        elif name == PROGRAM_FILE:
            found = {}
        traceback = traceback.tb_next
    return found


def _traceback_lines(traceback):
    """(innermost, outermost) shape program lines of a traceback."""
    lines = []
    while traceback is not None:
        if traceback.tb_frame.f_code.co_filename == PROGRAM_FILE:
            lines.append(traceback.tb_lineno)
        traceback = traceback.tb_next
    return (lines[-1], lines[0]) if lines else (None, None)


LOOP_STEP_NAME = '__loop_step__'
MAX_LOOP_STEPS = 50000


class _LoopSteps(ast.NodeTransformer):
    """Start every while body with a counting call.

    The line-step trace alone misses a one-line loop such as "while True: pass", which emits no
    line events, so such a loop would never end.
    """

    def visit_While(self, node):
        self.generic_visit(node)
        call = ast.Call(func=ast.Name(id=LOOP_STEP_NAME, ctx=ast.Load()), args=[], keywords=[])
        node.body.insert(0, ast.copy_location(ast.Expr(value=call), node.body[0]))
        return node


def _checked_tree(code, filename):
    """The syntax tree of a program or an included file with its loops counted; refuses what programs may not use."""
    try:
        tree = ast.parse(code, filename=filename)
    except SyntaxError as exc:
        raise ProgramError("PROGRAM_SYNTAX", f"Python syntax error at line {exc.lineno}: {exc.msg}",
                           line=exc.lineno, column=exc.offset) from None
    # while loops are allowed: each iteration counts against MAX_LOOP_STEPS (see _LoopSteps).
    forbidden = (ast.Import, ast.ImportFrom, ast.ClassDef,
                 ast.Global, ast.Nonlocal, ast.With, ast.AsyncFunctionDef)
    for node in ast.walk(tree):
        if isinstance(node, forbidden):
            raise ProgramError("PROGRAM_SYNTAX", f"{type(node).__name__} is not supported", line=node.lineno)
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise ProgramError("PROGRAM_SYNTAX", 'Private attributes are not accessible (names starting with "_" '
                               'are reserved)', line=node.lineno)
        if isinstance(node, ast.Name) and node.id.startswith("_"):
            raise ProgramError("PROGRAM_SYNTAX", 'Private names are not accessible (names starting with "_" are '
                               'reserved; rename it, e.g. tmp instead of _tmp)', line=node.lineno)
    from .program_include import include_calls
    for node, path in include_calls(tree):
        if path is None:
            raise ProgramError("PROGRAM_SYNTAX", "model.include takes its path as plain text: the server reads from it which "
                               "files a part depends on", line=node.lineno)
    # Added after the private-name check, so the program itself cannot reach the counter.
    return ast.fix_missing_locations(_LoopSteps().visit(tree))


def _checked_include(text, filename):
    """_checked_tree of an included file: a refusal names the line of that file."""
    try:
        return _checked_tree(text, filename)
    except ProgramError as exc:
        line = exc.details.pop('line', None)
        exc.details.update(include=filename[len(PROGRAM_FILE) + 1:], include_line=line)
        raise


def _run_program(code, parameters, recipe_versions):
    tree = _checked_tree(code, PROGRAM_FILE)
    loop_steps = 0
    def loop_step():
        nonlocal loop_steps
        loop_steps += 1
        if loop_steps > MAX_LOOP_STEPS:
            raise ProgramError("PROGRAM_LIMIT", f"while loops exceeded {MAX_LOOP_STEPS} iterations: does the condition "
                               "of this loop ever become false?")
    model = ShapeProgram(parameters, recipe_versions)
    stream = io.StringIO()
    def program_print(*args, **kwargs):
        if "file" in kwargs:
            raise ProgramError("PROGRAM_SYNTAX", "print cannot write to files")
        # Do not redirect process-wide stdout: it carries the MCP transport
        # and may also be used by another worker thread.
        if stream.tell() < 8000:
            print(*args, file=stream, **kwargs)
    safe = dict(range=bounded_range, len=len, min=min, max=max, abs=abs,
                round=round, enumerate=enumerate, zip=zip, sum=sum,
                float=float, int=int, bool=bool, str=str, list=list,
                tuple=tuple, dict=dict, print=program_print,
                reversed=reversed, sorted=sorted, any=any, all=all, set=set, frozenset=frozenset,
                isinstance=isinstance, map=map, filter=filter, divmod=divmod, ValueError=ValueError)
    def names(seen):
        return {"__builtins__": safe, "model": seen, "pi": math.pi, LOOP_STEP_NAME: loop_step, **math_functions(model)}
    namespace = names(model)
    from types import SimpleNamespace
    model._run = SimpleNamespace(code=code, file=PROGRAM_FILE, check=_checked_include, namespace=names, stack=[], included=[])
    from .program_limits import LineSteps
    steps = LineSteps(PROGRAM_FILE, 50000)
    previous = sys.gettrace()
    active = _ACTIVE_PROGRAM.set(model)
    try:
        sys.settrace(steps.trace)
        exec(compile(tree, PROGRAM_FILE, "exec"), namespace)
    except ProgramError as exc:
        line, top = _traceback_lines(exc.__traceback__)
        if line is not None:
            exc.details.setdefault('line', line)
            if top != line:
                exc.details.setdefault('call_line', top)
        for key, value in _include_line(exc.__traceback__).items():
            exc.details.setdefault(key, value)
        raise
    except Exception as exc:
        # A Python error in the program itself (a misspelt name, a wrong argument): name its line.
        line, top = _traceback_lines(exc.__traceback__)
        inner = _include_line(exc.__traceback__)
        from .program_hints import hint
        said, more = hint(exc, namespace)
        raise ProgramError('PROGRAM_EXCEPTION', f'{type(exc).__name__}: {exc}' +
                           (f" ({inner['include']} line {inner['include_line']})" if inner else
                            f' (line {line})' if line else '') + said, exception=type(exc).__name__, **inner, **more,
                           **({'line': line} if line else {}),
                           **({'call_line': top} if top and top != line else {})) from None
    finally:
        sys.settrace(previous)
        _ACTIVE_PROGRAM.reset(active)
    result = model.compile()
    if model._run.included:
        # The shared files with their texts, so the part stays editable without them; not part of the hash.
        result["includes"] = list(model._run.included)
    result["stdout"] = stream.getvalue()[:8000]
    return result
