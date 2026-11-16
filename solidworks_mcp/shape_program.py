"""Composable symbolic shape programs independent of COM and image tracing."""

from __future__ import annotations

import ast
import copy as copy_module
import hashlib
import io
import json
import math
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass


class ProgramError(ValueError):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code, self.details = code, details
        # 'code' when the shape program must change; set by run_program for its own errors.
        self.fix = None


PROGRAM_FILE = "<shape_program>"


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


@dataclass(frozen=True)
class Expr:
    op: str
    args: tuple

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
    MAX_COMPONENTS = 512

    def __init__(self, overrides=None, recipe_versions=None):
        self.parameters = {}
        self.overrides = dict(overrides or {})
        self.nodes = []
        self._names = set()
        self._consumed = {}  # consumed component -> the component that consumed it
        self.evaluated_parameters = set()
        self._recipe_versions = dict(recipe_versions or {})
        # Program line of every component: (innermost, top-level). Kept out of the nodes, so a
        # line moved by an edit does not change the program hash or what is rebuilt.
        self.lines = {}
        # Warnings the program declares harmless (model.accept_warning); not part of the hash.
        self.accepted_warnings = []
        # Face colours applied after every build (model.appearance); not part of the hash either.
        self.appearances = []

    def appearance(self, target, rgb, *, surface_kind=None, bbox=None, transparency=None):
        """Colour the faces a component made (and the components it consumed) after every build.

        model.appearance(torso, (40, 42, 46)); model.appearance('ShoulderActL', '#aab0b6',
        surface_kind='cylinder'). Later calls win on the faces they share; bodies made by a mirror
        take the colour of the mirror-image face unless a call names them. Changing colours
        rebuilds nothing.
        """
        name = target.name if isinstance(target, Component) else identifier(target)
        if isinstance(rgb, str):
            if not re.fullmatch(r'#?[0-9a-fA-F]{6}', rgb.strip()):
                raise ProgramError('INVALID_COLOR', 'A colour is (r, g, b) 0-255 or "#rrggbb"')
            text = rgb.strip().lstrip('#')
            values = [int(text[i:i + 2], 16) for i in (0, 2, 4)]
        else:
            try:
                values = [float(scalar(v).evaluate(self.values)) for v in rgb]
            except Exception as exc:
                raise ProgramError('INVALID_COLOR', 'A colour is (r, g, b) 0-255 or "#rrggbb"') from exc
            if len(values) != 3 or any(not 0 <= v <= 255 for v in values):
                raise ProgramError('INVALID_COLOR', 'A colour is (r, g, b) with channels 0-255')
            if max(values) <= 1 and any(v % 1 for v in values):
                values = [v * 255 for v in values]
            values = [int(round(v)) for v in values]
        rule = {'component': name, 'rgb': values}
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
            value = float(scalar(transparency).evaluate(self.values))
            if not 0 <= value <= 1:
                raise ProgramError('INVALID_COLOR', 'transparency is 0 (opaque) to 1')
            rule['transparency'] = value
        if len(self.appearances) >= 512:
            raise ProgramError('INVALID_COLOR', 'At most 512 appearance rules')
        self.appearances.append(rule)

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
        original = scalar(value).evaluate({})
        actual = scalar(self.overrides.get(name, original)).evaluate({})
        self.parameters[name] = {"value": actual, "default": original, "unit": unit}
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
        self.nodes.append({"id": name, "kind": kind, "geometry": geometry})
        self.lines[name] = program_lines()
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
        if not 2 <= len(sections) <= 24 or any(len(s) not in (3, 5) for s in sections):
            raise ProgramError("INVALID_SECTIONS", "Use 2-24 (height, radius, radius) sections, optionally "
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
        """Loft through polygon sections with the same number of vertices; vertex k joins vertex k.

        sections: [{'at': height, 'points': [(a, b), ...]}, ...], 2-24 sections of 3-64 points each,
        heights along axis from origin strictly increasing; (a, b) are the two cross directions of
        the axis in alphabetical order (Z: X, Y; Y: X, Z; X: Y, Z), relative to origin. spans='linear'
        joins neighbouring sections with ruled faces (a tapering duct, a quad vent); 'smooth' makes
        one smooth loft through all of them.
        """
        identifier(name)
        if not isinstance(sections, (list, tuple)) or not 2 <= len(sections) <= 24:
            raise ProgramError('INVALID_SECTIONS', 'loft needs 2-24 sections', component=name)
        if spans not in {'linear', 'smooth'}:
            raise ProgramError('INVALID_SPANS', "spans must be 'linear' or 'smooth'", component=name)
        build_axis(axis)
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

    def half_space(self, name, point, normal, *, size=60):
        """A solid slab filling the side of the plane through point that normal points to.

        A size x size square on the plane, size deep along normal; combine it as a difference to cut
        a body by the plane (model.plane_cut does both). normal is a constant direction; point may use
        parameters. Natively one prism and one placement, no helper geometry.
        """
        identifier(name)
        if len(name) > 42:
            raise ProgramError('INVALID_NAME', 'half_space names use at most 42 characters', component=name)
        direction = vector(normal)
        if any(v.op != 'literal' for v in direction):
            raise ProgramError('INVALID_DIRECTION', 'half_space normal must be a constant vector', component=name)
        nx, ny, nz = (v.args[0] for v in direction)
        length = math.sqrt(nx * nx + ny * ny + nz * nz)
        if length < 1e-12:
            raise ProgramError('INVALID_DIRECTION', 'half_space normal must be nonzero', component=name)
        nx, ny, nz = nx / length, ny / length, nz / length
        side = scalar(size)
        half = side / 2
        slab = self.prism(name + '_Slab', [(-half, -half), (half, -half), (half, half), (-half, half)], side,
                          center=(0, 0, half), axis='Z')
        # Extrinsic X then Y rotation that turns local +Z onto the normal.
        rx = -math.asin(max(-1., min(1., ny)))
        ry = math.atan2(nx, nz) if math.hypot(nx, nz) > 1e-12 else 0.
        rotation = tuple(0. if abs(v) < 1e-12 else v for v in (rx, ry, 0.))
        point = vector(point)
        if all(v == 0. for v in rotation) and all(p.op == 'literal' and p.args[0] == 0 for p in point):
            raise ProgramError('INVALID_DIRECTION', 'half_space through the origin along +Z: use a nonzero point '
                               'or build the prism directly', component=name)
        return self.place(name, [slab], frame=self.frame(origin=point, rotation=rotation))

    def plane_cut(self, name, component, point, normal, *, size=60):
        """Cut away the side of the plane through point that normal points to: a difference with a half_space."""
        cutter = self.half_space(name + '_Cut', point, normal, size=size)
        return self.combine(name, [component, cutter], operation='difference')

    def tube(self, name, points, radius):
        """Create a circular native sweep along a spatial interpolating path."""
        if not 2 <= len(points) <= 24:
            raise ProgramError("INVALID_PATH", "Use 2-24 spatial path points")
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

    def _path_recipe(self, name):
        """New interpolated paths draw each segment in the direction SolidWorks solves without a warning."""
        recipe = self._recipe(name, 'path_', 'path_chord_v2')
        return {} if recipe == 'path_v1' else {'recipe': recipe}

    def dome(self, name, radius, height, *, center=(0, 0, 0), axis='Y'):
        """Create a spherical cap; center is the center of its flat base, axis points to its apex."""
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
            raise ProgramError('INVALID_PROFILE', 'Use 3-64 (a, b) outline points')
        options = {'axis': axis} if build_axis(axis) != 'Z' else {}
        options.update(self._prism_recipe(name))
        return self._add(name, 'prism', points=[tuple(scalar(v) for v in q) for q in points],
                         depth=scalar(depth), center=vector(center), **options)

    def _edge_selector(self, edges):
        """Edge sets that do not depend on native face numbering."""
        if edges == 'all':
            return {'all': True}
        if isinstance(edges, dict) and set(edges) == {'planar_loop'}:
            loop = edges['planar_loop']
            if (not isinstance(loop, dict) or set(loop) != {'axis', 'side'} or
                    loop['axis'] not in AXES or loop['side'] not in {'min', 'max'}):
                raise ProgramError('INVALID_EDGES', "planar_loop is {'axis': 'X'|'Y'|'Z', 'side': 'min'|'max'}")
            return {'planar_loop': {'axis': loop['axis'], 'side': loop['side']}}
        if isinstance(edges, dict) and len(edges) == 1 and next(iter(edges)) in {'between', 'faces_between'}:
            key = next(iter(edges))
            pair = edges[key]
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ProgramError('INVALID_EDGES', f'{key} names two components')
            names = [c.name if isinstance(c, Component) else c for c in pair]
            if names[0] == names[1] or any(n not in self._names for n in names):
                raise ProgramError('INVALID_EDGES', f'{key} needs two distinct existing components')
            return {key: names}
        raise ProgramError('INVALID_EDGES',
            "edges is 'all', {'planar_loop': {'axis', 'side'}}, {'between': [A, B]} or (fillet) "
            "{'faces_between': [A, B]}")

    def _edge_feature(self, kind, name, component, size, edges):
        seeds = self._seeds([component])
        selector = self._edge_selector(edges)
        if 'faces_between' in selector and kind != 'fillet':
            raise ProgramError('INVALID_EDGES', 'faces_between makes a face fillet; a chamfer uses edges')
        for owner in selector.get('between', []) + selector.get('faces_between', []):
            # The joined faces must have reached this body through its dependencies.
            if owner != seeds[0] and not self._descends(seeds[0], owner):
                raise ProgramError('INVALID_EDGES', f'{owner} is not part of {seeds[0]}')
        result = self._add(name, kind, seeds=seeds, size=scalar(size), edges=selector)
        self._consumed[seeds[0]] = name
        return result

    def _descends(self, component, ancestor):
        node = next(n for n in self.nodes if n['id'] == component)
        seeds = node['geometry'].get('seeds') or []
        return ancestor in seeds or any(self._descends(seed, ancestor) for seed in seeds)

    def fillet(self, name, component, radius, *, edges='all'):
        """Round selected edges with a native constant-radius Fillet; consumes the component."""
        return self._edge_feature('fillet', name, component, radius, edges)

    def chamfer(self, name, component, distance, *, edges='all'):
        """Bevel selected edges with a native equal-distance Chamfer; consumes the component."""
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
        if not 2 <= len(points) <= 24 or len(points) != len(radii):
            raise ProgramError('INVALID_SECTIONS', 'Use 2-24 points with one radius per point')
        points = tuple(vector(p) for p in points)
        self._add(name, 'variable_tube', points=points, radii=[scalar(r) for r in radii],
                  **(self._path_recipe(name) if len(points) > 2 else {}))
        return Component(name, points[0], points[-1])

    def frame(self, *, origin=(0, 0, 0), rotation=(0, 0, 0)):
        """Map local points/directions or place bodies; angles are radians."""
        return Frame(vector(origin), vector(rotation))

    def place(self, name, components, *, frame):
        """Consume explicit components with native rotation and translation."""
        if not isinstance(frame, Frame):
            raise ProgramError('INVALID_FRAME', 'Use model.frame()')
        items = [components] if isinstance(components, (str, Component)) else components
        seeds = self._seeds(items)
        self._add(name, 'place', seeds=seeds, origin=frame.origin, rotation=frame.rotation)
        self._consumed.update(dict.fromkeys(seeds, name))
        if len(items) == 1 and isinstance(items[0], Component) and items[0].start is not None:
            return Component(name, frame.point(items[0].start), frame.point(items[0].end))
        return Component(name)

    def _seeds(self, components):
        if not isinstance(components, Sequence) or isinstance(components, (str, bytes)):
            raise ProgramError('INVALID_SEEDS',
                'components must be a sequence of components or names; use [seed] for one component',
                argument='components')
        for index, component in enumerate(components):
            if not isinstance(component, (Component, str)):
                raise ProgramError('INVALID_SEEDS',
                    f'components[{index}] must be a component or its name; for example [seed, "Other"]',
                    argument='components', index=index)
        seeds = [c.name if isinstance(c, Component) else c for c in components]
        if not seeds or len(seeds) != len(set(seeds)):
            raise ProgramError('INVALID_SEEDS', 'Specify distinct existing components')
        if any(s not in self._names for s in seeds):
            raise ProgramError('UNKNOWN_COMPONENT', 'Dependencies must already exist')
        for seed in seeds:
            if seed in self._consumed:
                raise ProgramError('COMPONENT_CONSUMED',
                    f'{seed} is consumed by {self._consumed[seed]}; use that resulting component',
                    component=seed, consumed_by=self._consumed[seed])
        return seeds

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

    def split(self, name_in, name_out, component, cutter, *, outer_cutter=None):
        """Cut a detachable part out of a component: (inside part, rest).

        name_in = component intersected with cutter; name_out = component minus outer_cutter (or
        cutter). For a fit with clearance pass outer_cutter: the same cutter built one clearance
        larger, e.g. from the same helper function with size + Clr. Consumes component, cutter and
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

    def combine(self, name, components, *, operation='union', expected_bodies=1):
        """Consume explicit bodies; difference uses the first component as target."""
        if operation not in {'union', 'difference', 'intersection'}:
            raise ProgramError('INVALID_BOOLEAN', 'Use union, difference or intersection')
        seeds = self._seeds(components)
        if len(seeds) < 2:
            raise ProgramError('INVALID_SEEDS', 'Boolean operations need at least two components')
        if isinstance(expected_bodies, bool) or not isinstance(expected_bodies, int) or not 1 <= expected_bodies <= 32:
            raise ProgramError('INVALID_BODY_COUNT', 'Expected result count must be 1-32')
        result = self._add(name, 'combine', seeds=seeds, operation=operation,
                           expected_bodies=expected_bodies)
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

    def revolve(self, name, profile, *, center_xz=(0, 0), axis='Y', origin=None, closed=False):
        """Revolve a sparse (height, radius) profile about an axis through origin.

        Heights run along the axis from origin. The default is the model Y axis at center_xz.
        closed=True treats the profile as a closed outline that need not touch the axis:
        a ring, a bushing, a torus-like band.
        """
        if not 2 <= len(profile) <= 32 or any(len(p) != 2 for p in profile):
            raise ProgramError("INVALID_PROFILE", "Use 2-32 (height, radius) stations")
        if len(center_xz) != 2:
            raise ProgramError("INVALID_POINT", "center_xz must contain two numbers")
        if not isinstance(closed, bool):
            raise ProgramError('INVALID_PROFILE', 'closed must be a boolean')
        if closed and len(profile) < 3:
            raise ProgramError('INVALID_PROFILE', 'A closed profile needs at least three points')
        return self._add(name, "revolve",
                         profile=[tuple(scalar(v) for v in p) for p in profile],
                         center_xz=tuple(scalar(v) for v in center_xz),
                         **self._axis_options(axis, origin, center_xz),
                         **({'closed': True} if closed else {}))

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
        if plane not in {"Front", "Top", "Right"}:
            raise ProgramError("INVALID_PLANE", "Mirror uses Front, Top or Right")
        seeds = self._seeds(components)
        return self._add(name, "mirror", seeds=seeds, plane=plane)

    def pattern(self, name, components, *, count, step=None, axis=None, center=(0, 0, 0)):
        """One native body pattern; like mirror it copies its input, so the component holds the copies."""
        if isinstance(count, bool) or not isinstance(count, int) or not 2 <= count <= 100:
            raise ProgramError('INVALID_PATTERN', 'count is a constant integer from 2 to 100, the seed included')
        if (step is None) == (axis is None):
            raise ProgramError('INVALID_PATTERN',
                               'Give step=(dx, dy, dz) for a row or axis= (with center=) for a full circle')
        seeds = self._seeds(components)
        if step is not None:
            return self._add(name, 'pattern', seeds=seeds, count=count, step=vector(step))
        if axis not in AXES:
            raise ProgramError('INVALID_PATTERN', 'axis is X, Y or Z')
        return self._add(name, 'pattern', seeds=seeds, count=count, axis=axis, center=vector(center))

    def compile(self):
        unknown = sorted(set(self.overrides) - set(self.parameters))
        if unknown:
            raise ProgramError("UNKNOWN_PARAMETER", "Unknown parameter overrides", names=unknown)
        if not self.nodes:
            raise ProgramError("EMPTY_PROGRAM", "The program creates no shapes")
        resolved = []
        body_counts = {}
        for node in self.nodes:
            try:
                resolved.append(self._compile_node(node, body_counts))
            except ProgramError as exc:
                self._locate(exc, node)
                raise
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
                **({"accepted_warnings": list(self.accepted_warnings)} if self.accepted_warnings else {}),
                **({"appearances": self._checked_appearances()} if self.appearances else {})}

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
        if kind in {'mirror','place'}: count = sum(body_counts[s] for s in g['seeds'])
        elif kind == 'pattern':
            count = sum(body_counts[s] for s in g['seeds']) * (g['count'] - 1)
            if 'step' in g and sum(v*v for v in g['step']) < 1e-12:
                raise ProgramError('INVALID_PATTERN', f"pattern '{name}': the step has no length")
        elif kind in {'fillet','chamfer'}:
            if body_counts[g['seeds'][0]] != 1:
                raise ProgramError('INVALID_EDGE_SCOPE', f"{kind} '{name}' needs a component with one body")
            if g['size'] <= 0:
                raise ProgramError('INVALID_RADIUS', f"{kind} '{name}': size {g['size']:g} must be positive",
                                   value=g['size'])
        elif kind == 'combine':
            if g['operation']=='difference' and body_counts[g['seeds'][0]]!=1:
                raise ProgramError('INVALID_BOOLEAN_TARGET',
                                   f"combine '{name}': a difference needs one target body, "
                                   f"{g['seeds'][0]} has {body_counts[g['seeds'][0]]}", target=g['seeds'][0])
            count=g['expected_bodies']
        elif kind=='surface_patch':
            if any(body_counts[s]!=1 for s in g['seeds']):
                raise ProgramError('INVALID_SURFACE_SCOPE',
                                   f"surface_patch '{name}': host and mask must each have one body")
            if g['thickness']<=0:
                raise ProgramError('INVALID_THICKNESS', f"surface_patch '{name}': thickness must be positive",
                                   value=g['thickness'])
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
    """Math beyond sin, cos and sqrt: the symbolic ones follow parameters, the rest take numbers."""
    def symbolic(value):
        return isinstance(value, Expr) and _parameters_in(value)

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

    functions = {'tan': tan, 'hypot': hypot, 'radians': radians, 'degrees': degrees}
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


def _run_program(code, parameters, recipe_versions):
    try:
        tree = ast.parse(code, filename=PROGRAM_FILE)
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
    # Added after the private-name check, so the program itself cannot reach the counter.
    tree = ast.fix_missing_locations(_LoopSteps().visit(tree))
    loop_steps = 0
    def loop_step():
        nonlocal loop_steps
        loop_steps += 1
        if loop_steps > MAX_LOOP_STEPS:
            raise ProgramError("PROGRAM_LIMIT", f"while loops exceeded {MAX_LOOP_STEPS} iterations")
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
    namespace = {"__builtins__": safe, "model": model, "pi": math.pi, LOOP_STEP_NAME: loop_step,
                 "sin": model.sin, "cos": model.cos, "sqrt": model.sqrt, **math_functions(model)}
    remaining = 50000
    def trace(frame, event, arg):
        nonlocal remaining
        if frame.f_code.co_filename == "<shape_program>" and event == "line":
            remaining -= 1
            if remaining <= 0:
                raise ProgramError("PROGRAM_LIMIT", "Program exceeded 50000 line steps")
        return trace
    previous = sys.gettrace()
    try:
        sys.settrace(trace)
        exec(compile(tree, PROGRAM_FILE, "exec"), namespace)
    except ProgramError as exc:
        line, top = _traceback_lines(exc.__traceback__)
        if line is not None:
            exc.details.setdefault('line', line)
            if top != line:
                exc.details.setdefault('call_line', top)
        raise
    except Exception as exc:
        # A Python error in the program itself (a misspelt name, a wrong argument): name its line.
        line, top = _traceback_lines(exc.__traceback__)
        raise ProgramError('PROGRAM_EXCEPTION', f'{type(exc).__name__}: {exc}' +
                           (f' (line {line})' if line else ''), exception=type(exc).__name__,
                           **({'line': line} if line else {}),
                           **({'call_line': top} if top and top != line else {})) from None
    finally:
        sys.settrace(previous)
    result = model.compile()
    result["stdout"] = stream.getvalue()[:8000]
    return result
