"""Assembly programs: a short Python program describes the components of an
assembly and their placement; execute_model_code checks it without SolidWorks (mode="analyze"), builds it (create),
changes it with the fewest native actions (edit) and puts the last state back (revert).

    asm = assembly('C4')
    block = asm.part('block', 'parts/block.SLDPRT')                     # at the origin, fixed
    lid = asm.part('lid', 'parts/lid.SLDPRT', at=(0, 20, 0))
    pin = asm.define('pin', 'parts/pin.SLDPRT')                         # a file for several instances
    asm.place(pin, 'pin_a', at=(0, 5, 0), rotate=('y', 30), fixed=False)
    asm.check.no_interference(ignore=[('lid', 'pin_a')])
    asm.check.clearance('pin_a', 'block', min=0.08, max=0.15)
    asm.check.mass(max_kg=0.2)
    asm.mate.coincident(lid.plane('Top'), block.plane('top'), align='aligned')     # AS4: named entities
    asm.mate.concentric(wheel.port('bore'), axle.port('shaft'))

Paths are taken from the folder of the assembly. Components are placed by matrices (build_assembly.add_components,
probed on SW2026). Mates (AS4) address named reference geometry of the parts: plane(name) ('Front', 'Top', 'Right'
or a model.plane), axis(name) and port(name) (model.port, add_port); assembly_mates makes them one by one, each
checked and rolled back when it fails. A component without mates is fixed by default; one in a mate is free (its at
is where the solver starts), except the first declared of each group of mated components when none of the group is
fixed. The draft takes the box of every part from its own shape program
(.shape.json beside it: shape_draft.draft_extents), so analyze predicts the box of every component and the pairs
whose boxes overlap; the native checks measure copies of the bodies. The record of the program is the sidecar
<assembly>.shape.json with the map of program names to the SolidWorks components (a component keeps the name
SolidWorks gives it: block-1).

AS6 (top down): asm.parameter(name, value) declares a parameter of the assembly program (the parameters of the call
override it; edit with parameters= changes it) and asm.part_from_program(name, code_path | code, output_path,
parameters={part parameter: value}) places a part that the shape program builds: its parameters, usually values of
the assembly parameters, go to the model.parameter declarations of the part program. create builds the parts first;
an edit rebuilds only the parts whose program or parameters changed and measures the checks again, and the answer
names what changed against the checks of the last run (baseline). The draft of a program part comes from its program.

    d = asm.parameter('axle_d', 4.0)
    axle = asm.part_from_program('axle', 'axle.py', 'axle.SLDPRT', parameters={'d': d})
    wheel = asm.part_from_program('wheel', 'wheel.py', 'wheel.SLDPRT', parameters={'bore': d + 0.3}, at=(0, 5, 0))
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from ..shape_program import ProgramError
from .assembly_transforms import PlacementError, matrix16, placement
from .mate_rules import MAX_MATES, MateError, check_align, check_limits, check_value, roles, width_roles
from .motion_rules import check_answer

SCHEMA = 'solidworks-mcp/assembly-program/v1'
MAX_COMPONENTS = 400
MAX_LINES = 50000
HISTORY_DEPTH = 3


class Ref:
    """A component (or a definition) of the program, by its program name; plane(name), axis(name) and port(name)
    address its named reference geometry for a mate."""

    def __init__(self, name, path, placed):
        self.name, self.path, self.placed = name, path, placed

    def __repr__(self):
        return f'Ref({self.name!r})'

    def entity(self, kind, name):
        if not self.placed:
            raise ProgramError('INVALID_MATE', f'{self.name} is a definition: a mate addresses a placed component',
                               component=self.name)
        if not isinstance(name, str) or not name.strip() or len(name) > 80 or any(c in name for c in '@/\\"'):
            raise ProgramError('INVALID_MATE', f'{kind}(name) takes the name of a {kind} of the part (1-80 '
                               'characters without @ / \\ ")', component=self.name)
        return Entity(self.name, kind, name)

    def plane(self, name):
        """A plane of the part: 'Front', 'Top', 'Right' or a named plane (model.plane, a hand-made plane)."""
        return self.entity('plane', name)

    def axis(self, name):
        """A reference axis of the part (a port's is <port>_Axis)."""
        return self.entity('axis', name)

    def port(self, name):
        """A port of the part (model.port, add_port): its coordinate system, Z axis and plane."""
        return self.entity('port', name)

    def point(self, name):
        """A reference point of the part (add_point; 6.46.0rc48): coincident with a plane, an axis or a point, or at a
        distance from a plane."""
        return self.entity('point', name)


class Entity:
    """Named reference geometry of a placed component."""

    def __init__(self, component, kind, name):
        self.component, self.kind, self.name = component, kind, name

    def __repr__(self):
        return f'{self.component}.{self.kind}({self.name!r})'

    def record(self):
        return {'component': self.component, 'entity': self.kind, 'name': self.name}


class Mates:
    """asm.mate.coincident / concentric / parallel / perpendicular / distance / angle / lock: one SolidWorks mate
    each (see mate_rules.roles for what a port gives each kind)."""

    def __init__(self, program):
        self._program = program

    def coincident(self, a, b, align=None, name=None):
        return self._program.add_mate('coincident', a, b, None, align, name)

    def concentric(self, a, b, align=None, name=None):
        return self._program.add_mate('concentric', a, b, None, align, name)

    def parallel(self, a, b, align=None, name=None):
        return self._program.add_mate('parallel', a, b, None, align, name)

    def perpendicular(self, a, b, name=None):
        return self._program.add_mate('perpendicular', a, b, None, None, name)

    def distance(self, a, b, value, align=None, name=None, min=None, max=None):
        """min and max (mm) make it a limit mate, solved at value (6.46.0rc48)."""
        return self._program.add_mate('distance', a, b, value, align, name, limits=(min, max))

    def angle(self, a, b, value, align=None, name=None, min=None, max=None):
        """min and max (degrees) make it a limit mate, solved at value (6.46.0rc48)."""
        return self._program.add_mate('angle', a, b, value, align, name, limits=(min, max))

    def lock(self, a, b, name=None):
        return self._program.add_mate('lock', a, b, None, None, name)

    def hinge_angle(self, a, b, value, min, max, about, name=None):
        """A signed hinge angle: the turn of b's plane from a's plane about
        the axis about (an axis or port of a or b), value in min..max degrees, a range that may pass 0 or 180 (a
        stop at 95 degrees of 'flipper to top = 90 - flip'). The server picks a plane of b that keeps the whole range
        inside one side of an angle mate and makes that limit mate (hinge in the answer names the plane)."""
        return self._program.add_hinge(a, b, value, min, max, about, name)

    def width(self, walls, tab, name=None):
        """A tab centred between two walls (6.46.0rc48): walls = (c.plane(..), c.plane(..)) of one component, tab =
        (d.plane(..), d.plane(..)) of another; ports give their planes."""
        return self._program.add_mate('width', walls, tab, None, None, name)


class Checks:
    def __init__(self, program):
        self._program = program

    def _name(self, ref):
        name = ref.name if isinstance(ref, Ref) else ref
        if name not in self._program.components:
            raise ProgramError('UNKNOWN_COMPONENT', f'No placed component named {name!r}', component=name)
        return name

    def _excluded(self, exclude):
        """Components a check leaves out on purpose (a mesh no check can
        measure yet); the answer names them. A component the check cannot measure and does not exclude fails it."""
        if isinstance(exclude, (str, Ref)):
            exclude = [exclude]
        if not isinstance(exclude, (list, tuple)):
            raise ProgramError('INVALID_CHECK', 'exclude is a list of components')
        return sorted({self._name(item) for item in exclude})

    def no_interference(self, ignore=(), min_clearance=0., exclude=(), internal=False):
        """internal=True also checks the pairs of bodies inside each
        multibody component."""
        if not isinstance(internal, bool):
            raise ProgramError('INVALID_CHECK', 'internal is True or False')
        pairs = []
        for pair in ignore:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ProgramError('INVALID_CHECK', 'ignore is a list of (component, component) pairs')
            pairs.append(sorted(self._name(item) for item in pair))
        excluded = self._excluded(exclude)
        self._program.checks.append({'kind': 'no_interference', 'ignore': pairs,
                                     'min_clearance_mm': _number(min_clearance, 'min_clearance'),
                                     **({'exclude': excluded} if excluded else {}),
                                     **({'internal': True} if internal else {})})

    def clearance(self, a, b, min=None, max=None):
        a, b = self._name(a), self._name(b)
        if a == b:
            raise ProgramError('INVALID_CHECK', 'clearance takes two different components')
        check = {'kind': 'clearance', 'a': a, 'b': b}
        if min is not None:
            check['min_mm'] = _number(min, 'min')
        if max is not None:
            check['max_mm'] = _number(max, 'max')
        self._program.checks.append(check)

    def mass(self, max_kg=None):
        self._program.checks.append({'kind': 'mass', **({'max_kg': _number(max_kg, 'max_kg')}
                                                         if max_kg is not None else {})})

    def motion(self, joint, angles=None, travel=None, min_clearance=0., ignore=(), exclude=()):
        """AS5: the moving components of a joint measured at every position (angles in degrees for a turn,
        travel in mm for a slide) against the other components; the first position that touches is narrowed down."""
        from .motion_rules import MotionError, positions_of
        name = joint.name if isinstance(joint, Joint) else joint
        if name not in self._program.joints:
            raise ProgramError('UNKNOWN_JOINT', f'No joint named {name!r}: asm.joint(name, moving, axis=...) first',
                               joint=name)
        try:
            kind, positions = positions_of(angles, travel)
        except MotionError as exc:
            raise ProgramError(exc.code, f'motion: {exc}') from None
        if kind != self._program.joints[name]['kind']:
            raise ProgramError('INVALID_CHECK', f"motion: {name} is a {self._program.joints[name]['kind']} joint: "
                               + ('angles' if self._program.joints[name]['kind'] == 'turn' else 'travel'))
        pairs = []
        for pair in ignore:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ProgramError('INVALID_CHECK', 'ignore is a list of (component, component) pairs')
            pairs.append(sorted(self._name(item) for item in pair))
        excluded = self._excluded(exclude)
        if set(excluded) & set(self._program.joints[name]['moving']):
            raise ProgramError('INVALID_CHECK', 'motion: exclude names static components, not the moving ones')
        self._program.checks.append({'kind': 'motion', 'joint': name, 'motion': kind, 'positions': positions,
                                     'min_clearance_mm': _number(min_clearance, 'min_clearance'), 'ignore': pairs,
                                     **({'exclude': excluded} if excluded else {})})


class MasterRef(Ref):
    """The master part of the program (asm.master): a placed component at the origin whose shape program
    holds the skeleton. parameter(name) answers the value of one of its parameters, point(name) the origin of one of
    its ports (or a point of one of its planes) in assembly mm; plane, axis and port address its geometry for mates."""

    def __init__(self, name, path, parameters, entities):
        super().__init__(name, path, True)
        self._parameters, self._entities = parameters, entities

    def parameter(self, name):
        if name not in self._parameters:
            raise ProgramError('UNKNOWN_PARAMETER', f'the master {self.name} declares no parameter {name!r}',
                               declared=sorted(self._parameters)[:64])
        return self._parameters[name]['value']

    def point(self, name):
        found = self._entities.get(('port', name))
        if found is not None:
            return tuple(round(float(v), 9) for v in found['origin'])
        found = self._entities.get(('plane', name))
        if found is not None:
            return tuple(round(float(v), 9) for v in found['point'])
        raise ProgramError('UNKNOWN_ENTITY', f'the master {self.name} has no port or plane {name!r}',
                           known=sorted(entity for kind, entity in self._entities if kind in ('port', 'plane'))[:64])


class Joint:
    """A joint of the program (asm.joint), by name."""

    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return f'Joint({self.name!r})'


PLANES = {'Front': ((0., 0., 0.), (0., 0., 1.)), 'Top': ((0., 0., 0.), (0., 1., 0.)),
          'Right': ((0., 0., 0.), (1., 0., 0.))}


def _vector3(value, what):
    if not isinstance(value, (list, tuple)) or len(value) != 3 or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value):
        raise ProgramError('INVALID_PLACEMENT', f'{what} is (x, y, z)')
    return [float(v) for v in value]


def _plane(value, what):
    """(point, unit normal) of 'Front', 'Top', 'Right' or ((x, y, z), (nx, ny, nz))."""
    if isinstance(value, str) and value in PLANES:
        point, normal = PLANES[value]
        return list(point), list(normal)
    if isinstance(value, (list, tuple)) and len(value) == 2:
        point, normal = _vector3(value[0], f'{what} point'), _vector3(value[1], f'{what} normal')
        length = math.sqrt(sum(v * v for v in normal))
        if length < 1e-12:
            raise ProgramError('INVALID_PLACEMENT', f'{what}: the normal is zero')
        return point, [v / length for v in normal]
    raise ProgramError('INVALID_PLACEMENT', f"{what} is 'Front', 'Top', 'Right' or ((x, y, z), (nx, ny, nz))")


def _rotation_rows(array):
    return [list(array[0:3]), list(array[3:6]), list(array[6:9])]


def mirrored(array, plane, part_plane):
    """ArrayData of the mirror image of a component placed by array through plane (assembly mm), for a part that is
    symmetric about part_plane (part mm): the rotation S M S_p is proper again (two reflections)."""
    rows = _rotation_rows(array)
    m = [[rows[j][i] for j in range(3)] for i in range(3)]          # column convention
    t = [v * 1000. for v in array[9:12]]
    (q, n), (qp, np_) = plane, part_plane
    reflect = lambda normal: [[(1. if i == j else 0.) - 2. * normal[i] * normal[j] for j in range(3)] for i in range(3)]
    s, sp = reflect(n), reflect(np_)
    mul = lambda a, b: [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
    vec = lambda a, v: [sum(a[i][k] * v[k] for k in range(3)) for i in range(3)]
    rotation = mul(mul(s, m), sp)
    cp = [a - b for a, b in zip(qp, vec(sp, qp))]
    ca = [a - b for a, b in zip(q, vec(s, q))]
    offset = [a + b + c for a, b, c in zip(vec(mul(s, m), cp), vec(s, t), ca)]
    new_rows = [[rotation[j][i] for j in range(3)] for i in range(3)]
    return [v for row in new_rows for v in row] + [v / 1000. for v in offset] + [1., 0., 0., 0.]


def _number(value, what):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ProgramError('INVALID_CHECK', f'{what} is a finite number of 0 or more')
    return float(value)


PARAMETER_NAME = r'[A-Za-z][A-Za-z0-9_]{0,47}'
MAX_PARAMETERS = 256
MAX_PART_PROGRAMS = 64
MAX_PART_CODE = 150000
POCKET_UP = {'X': (1., 0., 0.), 'Y': (0., 1., 0.), 'Z': (0., 0., 1.), '-X': (-1., 0., 0.), '-Y': (0., -1., 0.),
             '-Z': (0., 0., -1.)}
POCKET_THROUGH_MM = 1.         # the cut of a pocket runs this far past depth, through the face of host


def _finite(value, what, code='INVALID_PARAMETER'):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ProgramError(code, f'{what} is a finite number')
    return float(value)


def check_overrides(parameters, code='INVALID_PARAMETER'):
    """{name: float} of a parameters argument: names of parameters and finite numbers."""
    if parameters is None:
        return {}
    if not isinstance(parameters, dict):
        raise ProgramError(code, 'parameters is {name: number}')
    found = {}
    for name, value in parameters.items():
        if not isinstance(name, str) or not re.fullmatch(PARAMETER_NAME, name):
            raise ProgramError(code, f'{name!r} is no parameter name (1-48 letters, digits or _, starting with a '
                               'letter)')
        found[name] = _finite(value, f'parameter {name}', code)
    return found


class AssemblyProgram:
    def __init__(self, name, overrides=None, folder=None):
        if not isinstance(name, str) or not name.strip():
            raise ProgramError('INVALID_PROGRAM', 'assembly(name) takes a name')
        self.name, self.components, self.definitions, self.checks, self.mates = name, {}, {}, [], []
        self.ports, self.joints = {}, {}
        self.parameters, self.parts, self.overrides = {}, {}, dict(overrides or {})
        self.folder, self.master_part = folder, None
        self.pockets = []
        self.check = Checks(self)
        self.mate = Mates(self)

    def parameter(self, name, value):
        """AS6: a parameter of the assembly program; answers its value (a number), the default unless the
        parameters of the call (create, analyze, edit) give another. Use it in placements, checks and the
        parameters of part programs: an edit that changes it rebuilds the parts whose parameters change."""
        if not isinstance(name, str) or not re.fullmatch(PARAMETER_NAME, name):
            raise ProgramError('INVALID_PARAMETER', 'a parameter name is 1-48 letters, digits or _, starting with a '
                               'letter')
        if name in self.parameters or (self.master_part and name in self.master_part['parameters']):
            raise ProgramError('DUPLICATE_PARAMETER', f'{name!r} is declared twice', parameter=name)
        if len(self.parameters) >= MAX_PARAMETERS:
            raise ProgramError('PROGRAM_LIMIT', f'at most {MAX_PARAMETERS} parameters')
        default = _finite(value, f'parameter {name}')
        actual = self.overrides.get(name, default)
        self.parameters[name] = {'value': actual, 'default': default}
        return actual

    def part_from_program(self, name, code_path=None, output_path=None, code=None, parameters=None,
                          at=(0., 0., 0.), rotate=None, fixed=None):
        """AS6: a part built by a shape program (code_path: its file, relative to the folder of the assembly, or
        code: its text) into output_path (.SLDPRT) and placed like asm.part. parameters {name: value} override the
        model.parameter declarations of the part program (the shared parameters of the assembly). create builds the
        part (or keeps an existing file built by the same program and values); an edit rebuilds it when its
        program or parameters change. asm.place(answer, name, at=) places more instances of the same file."""
        if (code_path is None) == (code is None):
            raise ProgramError('INVALID_PART_PROGRAM', f'{name}: part_from_program takes code_path (the file of a '
                               'shape program) or code (its text)', component=name)
        if code_path is not None and (not isinstance(code_path, str) or not code_path.strip()):
            raise ProgramError('INVALID_PART_PROGRAM', f'{name}: code_path is the path of a shape program file',
                               component=name)
        if code is not None and (not isinstance(code, str) or not code.strip() or len(code) > MAX_PART_CODE):
            raise ProgramError('INVALID_PART_PROGRAM', f'{name}: code is the text of a shape program (at most '
                               f'{MAX_PART_CODE} characters)', component=name)
        if not isinstance(output_path, str) or Path(output_path).suffix.lower() != '.sldprt':
            raise ProgramError('INVALID_PART_PROGRAM', f'{name}: output_path is the .SLDPRT file the program builds',
                               component=name)
        values = check_overrides(parameters, 'INVALID_PART_PROGRAM')
        key = os.path.normcase(os.path.normpath(output_path))
        if any(os.path.normcase(os.path.normpath(part['file'])) == key for part in self.parts.values()):
            raise ProgramError('DUPLICATE_PART_FILE', f'{output_path} is built by two part programs: asm.place(part, '
                               'name, at=) places another instance of one file', component=name)
        if len(self.parts) >= MAX_PART_PROGRAMS:
            raise ProgramError('PROGRAM_LIMIT', f'at most {MAX_PART_PROGRAMS} part programs')
        ref = self._place(name, output_path, at, rotate, fixed)
        self.parts[name] = {'component': name, 'file': output_path,
                            **({'code_path': code_path} if code_path is not None else {'code': code}),
                            'parameters': values}
        return ref

    def master(self, name, code_path=None, output_path=None, code=None):
        """The master part of the assembly, built by a shape program that holds the skeleton (model.parameter,
        model.plane, model.port, curves and sheets; no solid) and placed fixed at the origin. Its parameters are the
        shared parameters of the assembly: m.parameter(name) answers a value for the part programs and placements,
        the parameters of the call (create, analyze, edit) set them; m.point(name) is a port origin or a plane point in
        assembly mm, m.plane/axis/port(name) mate other components to the skeleton. An edit that changes a master
        parameter rebuilds the master part, the parts whose parameters follow and moves what is placed at its points."""
        if self.master_part is not None:
            raise ProgramError('DUPLICATE_MASTER', 'An assembly program has one asm.master', component=name)
        if (code_path is None) == (code is None):
            raise ProgramError('INVALID_PART_PROGRAM', f'{name}: asm.master takes code_path (the file of its shape '
                               'program) or code (its text)', component=name)
        if code_path is not None:
            if not isinstance(code_path, str) or not code_path.strip():
                raise ProgramError('INVALID_PART_PROGRAM', f'{name}: code_path is the path of a shape program file',
                                   component=name)
            source = _absolute(code_path, self.folder, name)
            try:
                text = Path(source).read_text(encoding='utf-8')
            except (OSError, UnicodeDecodeError) as exc:
                raise ProgramError('CODE_FILE_NOT_FOUND', f'{name}: the shape program {source} cannot be read '
                                   f'({type(exc).__name__})', component=name, path=source) from None
        else:
            text = code if isinstance(code, str) else ''
        if not text.strip() or len(text) > MAX_PART_CODE:
            raise ProgramError('INVALID_PART_PROGRAM', f'{name}: the master holds no shape program of at most '
                               f'{MAX_PART_CODE} characters', component=name)
        part = {'component': name, 'text': text}
        try:
            declared = _compiled(text, {})['parameters']
        except ProgramError as exc:
            raise _part_error(part, exc) from None
        clash = sorted(set(declared) & set(self.parameters))
        if clash:
            raise ProgramError('DUPLICATE_PARAMETER', 'asm.parameter and the master declare ' + ', '.join(clash),
                               parameters=clash)
        values = {key: value for key, value in self.overrides.items() if key in declared}
        try:
            compiled = _compiled(text, values)
            drafted = _drafted(text, values)
        except ProgramError as exc:
            raise _part_error(part, exc) from None
        if drafted.get('solids'):
            raise ProgramError('MASTER_HAS_SOLIDS', f'{name}: a master part holds the skeleton (parameters, planes, '
                               'ports, curves and sheets); build solids in part programs', component=name)
        ref = self.part_from_program(name, code_path, output_path, code, values, at=(0., 0., 0.), fixed=True)
        self.parts[name]['master'] = True
        self.master_part = {'component': name, 'parameters': {
            key: {'value': item['value'], 'default': item['default']} for key, item in compiled['parameters'].items()}}
        return MasterRef(name, ref.path, self.master_part['parameters'], drafted['entities'])

    def _new_name(self, name):
        if not isinstance(name, str) or not name or name.startswith('_') or len(name) > 80:
            raise ProgramError('INVALID_COMPONENT', f'{name!r} is no component name')
        if name in self.components or name in self.definitions:
            raise ProgramError('DUPLICATE_COMPONENT', f'{name!r} is used twice', component=name)
        if len(self.components) >= MAX_COMPONENTS:
            raise ProgramError('PROGRAM_LIMIT', f'at most {MAX_COMPONENTS} components')

    @staticmethod
    def _path(path):
        if not isinstance(path, str) or Path(path).suffix.lower() not in ('.sldprt', '.sldasm'):
            raise ProgramError('INVALID_COMPONENT', f'{path!r} is no .SLDPRT or .SLDASM path')
        return path

    def define(self, name, path):
        self._new_name(name)
        ref = Ref(name, self._path(path), False)
        self.definitions[name] = ref
        return ref

    def part(self, name, path, at=(0., 0., 0.), rotate=None, fixed=None, mesh=None):
        """mesh: an STL, 3MF, OBJ or PLY file in the coordinates of the part
        (mm) that the checks measure the component by when its part holds no solid body (a bought part imported as
        graphics). import_file keeps one beside the part it saves (<part>.mesh.stl), which is used without this."""
        ref = self._place(name, self._path(path), at, rotate, fixed)
        if mesh is not None:
            from .mesh_import import MESH_FORMATS
            if not isinstance(mesh, str) or Path(mesh).suffix.lower() not in MESH_FORMATS:
                raise ProgramError('INVALID_COMPONENT', f'{name}: mesh is the path of an .stl, .3mf, .obj or .ply file',
                                   component=name)
            self.components[name]['mesh'] = mesh
        return ref

    subassembly = part

    def place(self, definition, name, at=(0., 0., 0.), rotate=None, fixed=None):
        if not isinstance(definition, Ref):
            raise ProgramError('INVALID_COMPONENT', 'place takes what define or part answered')
        return self._place(name, definition.path, at, rotate, fixed)

    def _place(self, name, path, at, rotate, fixed):
        self._new_name(name)
        try:
            array = matrix16(at, rotate)
        except PlacementError as exc:
            raise ProgramError('INVALID_PLACEMENT', f'{name}: {exc}', component=name) from None
        if fixed is not None and not isinstance(fixed, bool):
            raise ProgramError('INVALID_COMPONENT', 'fixed is True, False or None (fixed unless it is mated)')
        place = placement(array)
        self.components[name] = {'name': name, 'file': path, 'at': place['at'], 'rotate': place['rotate'],
                                 'fixed': fixed, 'matrix': array}
        return Ref(name, path, True)

    def _instance(self, name, seed, array):
        """A new component placed by array, of the file of seed, fixed as seed was asked to be."""
        self._new_name(name)
        place = placement(array)
        origin = self.components[seed]
        self.components[name] = {'name': name, 'file': origin['file'], 'at': place['at'], 'rotate': place['rotate'],
                                 'fixed': origin['fixed'], 'matrix': [float(v) for v in array]}
        return Ref(name, origin['file'], True)

    def _seeds(self, seeds, what):
        items = [seeds] if isinstance(seeds, Ref) else list(seeds) if isinstance(seeds, (list, tuple)) else None
        if not items or any(not isinstance(item, Ref) or not item.placed or item.name not in self.components
                            for item in items):
            raise ProgramError('INVALID_COMPONENT', f'{what} takes a placed component or a list of them')
        return [item.name for item in items]

    def pattern(self, seeds, count, step=None, axis=None, angle=None, name='{seed}_{i}'):
        """Instances of placed components: count in all (the seeds are the first), each step (x, y, z) mm further
        (a row), or angle degrees further about axis ((point), (direction)) mm (a circle). Every instance is a
        component of its own placed by its matrix (its own mates and joints are the program's): a native component
        pattern moves its instances with the seed (no joint of their own). name formats {seed} and {i} (2, 3, ...).
        Answers the new components in order (instance 2 of every seed, then 3, ...)."""
        from .motion_rules import compose, motion_array
        seeds = self._seeds(seeds, 'pattern')
        if isinstance(count, bool) or not isinstance(count, int) or not 2 <= count <= 100:
            raise ProgramError('INVALID_PATTERN', 'count is 2 to 100 (the seeds included)')
        if (step is None) == (axis is None):
            raise ProgramError('INVALID_PATTERN', 'pattern takes step=(x, y, z) (a row) or axis=((point), '
                               '(direction)) with angle= (a circle)')
        if step is not None:
            step = _vector3(step, 'step')
            moves = [[1., 0., 0., 0., 1., 0., 0., 0., 1.] + [v * i / 1000. for v in step] + [1., 0., 0., 0.]
                     for i in range(1, count)]
        else:
            if not isinstance(axis, (list, tuple)) or len(axis) != 2:
                raise ProgramError('INVALID_PATTERN', 'axis is ((x, y, z), (dx, dy, dz)) in mm')
            point, direction = _vector3(axis[0], 'axis point'), _vector3(axis[1], 'axis direction')
            if isinstance(angle, bool) or not isinstance(angle, (int, float)) or not math.isfinite(angle) or \
                    not 0 < abs(angle) < 360:
                raise ProgramError('INVALID_PATTERN', 'angle is the turn between instances in degrees')
            try:
                moves = [motion_array('turn', point, direction, angle * i) for i in range(1, count)]
            except ValueError:
                raise ProgramError('INVALID_PATTERN', 'the pattern axis has no direction') from None
        made = []
        for index, move in enumerate(moves, start=2):
            for seed in seeds:
                try:
                    label = name.format(seed=seed, i=index)
                except (KeyError, IndexError, ValueError, AttributeError):
                    raise ProgramError('INVALID_PATTERN', "name is a format of {seed} and {i}, e.g. '{seed}_{i}'")
                made.append(self._instance(label, seed, compose(move, self.components[seed]['matrix'])))
        return made

    def mirror(self, seeds, plane='Right', part_plane=None, name='{seed}_mirror'):
        """Mirror images of placed components through plane ('Front', 'Top', 'Right' of the assembly or ((point),
        (normal)) mm). A placement cannot mirror: the part must be symmetric about part_plane ('Front', 'Top',
        'Right' or ((point), (normal)) in part mm), and the image is that part turned and placed (an asymmetric part
        needs an opposite-hand part file, which this does not make). name formats {seed}."""
        seeds = self._seeds(seeds, 'mirror')
        if part_plane is None:
            raise ProgramError('INVALID_MIRROR', 'mirror takes part_plane: the plane of the part it is symmetric '
                               "about ('Front', 'Top', 'Right' or ((point), (normal)) in part mm)")
        try:
            plane, part_plane = _plane(plane, 'plane'), _plane(part_plane, 'part_plane')
        except ProgramError as exc:
            raise ProgramError('INVALID_MIRROR', str(exc)) from None
        made = []
        for seed in seeds:
            try:
                label = name.format(seed=seed)
            except (KeyError, IndexError, ValueError, AttributeError):
                raise ProgramError('INVALID_MIRROR', "name is a format of {seed}, e.g. '{seed}_mirror'")
            made.append(self._instance(label, seed, mirrored(self.components[seed]['matrix'], plane, part_plane)))
        return made

    def port(self, name, origin, axis, x_axis=None):
        """A port of the assembly itself (its coordinate system, Z axis and plane in the assembly document), so an
        assembly that is a subassembly elsewhere can be mated by it there: sub.port(name)."""
        from ..shape_freeform import port_frame
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,47}', name):
            raise ProgramError('INVALID_PORT', 'a port name is 1-48 letters, digits or _, starting with a letter')
        if name in self.ports or name in self.components:
            raise ProgramError('DUPLICATE_PORT', f'{name!r} is used twice', port=name)
        geometry = {'origin': _vector3(origin, 'origin'), 'axis': _vector3(axis, 'axis')}
        if x_axis is not None:
            geometry['x_axis'] = _vector3(x_axis, 'x_axis')
        frame = port_frame(geometry, name)
        self.ports[name] = {'name': name, **geometry,
                            'frame': {key: [float(v) for v in frame[key]] for key in ('origin', 'x_axis', 'y_axis',
                                                                                       'z_axis')}}
        return name

    def pocket(self, host, tool, depth, clearance=.25, up='Y', name=None):
        """R-10: a pocket in host for tool, top down. host is a part this assembly builds by its program
        (asm.part_from_program); tool any placed component with a draft (a part program, or a part with a mesh). The
        pocket is the footprint of tool seen along up (assembly axes), grown by clearance a side, cut into the bodies
        of host it meets from the lowest point of tool up depth mm (and 1 mm on, through the face of host): place
        tool where it sits, depth into host. The outline and the cut go into the program of host, so an edit that
        changes tool or its place cuts the pocket again; POCKET_NO_EFFECT when tool does not reach into host."""
        host_name = host.name if isinstance(host, Ref) else host
        tool_name = tool.name if isinstance(tool, Ref) else tool
        for label, value in (('host', host_name), ('tool', tool_name)):
            if value not in self.components:
                raise ProgramError('UNKNOWN_COMPONENT', f'pocket: {label} {value!r} is no placed component',
                                   component=value)
        if host_name == tool_name:
            raise ProgramError('INVALID_POCKET', 'pocket: host and tool are two different components')
        if host_name not in self.parts:
            raise ProgramError('POCKET_HOST', f'pocket: {host_name} is not built by its program here: the pocket goes '
                               'into the program of host (asm.part_from_program)', component=host_name)
        depth = _finite(depth, 'pocket depth')
        clearance = _finite(clearance, 'pocket clearance')
        if depth <= 0 or clearance < 0:
            raise ProgramError('INVALID_POCKET', 'pocket: depth is above 0 mm, clearance 0 mm or more')
        if up not in POCKET_UP:
            raise ProgramError('INVALID_POCKET', 'pocket: up is X, Y, Z, -X, -Y or -Z (assembly axes)')
        label = name if name is not None else f'Pocket_{tool_name}'
        if not isinstance(label, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,47}', label) or \
                any(item['name'] == label for item in self.pockets):
            raise ProgramError('INVALID_POCKET', f'pocket: name {label!r} is 1-48 letters, digits or _ from a letter, '
                               'once per assembly (default Pocket_<tool>)')
        self.pockets.append({'name': label, 'host': host_name, 'tool': tool_name, 'depth': depth,
                             'clearance': clearance, 'up': up})

    def joint(self, name, moving, axis, kind='turn'):
        """A joint: the moving components (a placed component or a list) turn about axis (kind='turn') or slide
        along it ('slide'). axis is c.axis(name) or c.port(name) of a placed component (its Z axis, where the
        component stands after the build) or ((point), (direction)) in assembly mm. asm.check.motion measures it."""
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_\-]{0,79}', name):
            raise ProgramError('INVALID_JOINT', 'a joint name is 1-80 letters, digits, _ or -, starting with a letter')
        if name in self.joints:
            raise ProgramError('DUPLICATE_JOINT', f'{name!r} is used twice', joint=name)
        if kind not in ('turn', 'slide'):
            raise ProgramError('INVALID_JOINT', "kind is 'turn' or 'slide'")
        moving = self._seeds(moving, 'joint')
        if isinstance(axis, Entity):
            if axis.kind not in ('axis', 'port') or axis.component not in self.components:
                raise ProgramError('INVALID_JOINT', 'axis is c.axis(name), c.port(name) or ((point), (direction))')
            line = {'entity': axis.record()}
        elif isinstance(axis, (list, tuple)) and len(axis) == 2:
            point, direction = _vector3(axis[0], 'axis point'), _vector3(axis[1], 'axis direction')
            if math.sqrt(sum(v * v for v in direction)) < 1e-12:
                raise ProgramError('INVALID_JOINT', 'the joint axis has no direction')
            line = {'point': point, 'direction': direction}
        else:
            raise ProgramError('INVALID_JOINT', 'axis is c.axis(name), c.port(name) or ((point), (direction))')
        self.joints[name] = {'name': name, 'moving': moving, 'kind': kind, **line}
        return Joint(name)

    def add_mate(self, kind, a, b, value, align, name, limits=(None, None)):
        if len(self.mates) >= MAX_MATES:
            raise ProgramError('PROGRAM_LIMIT', f'at most {MAX_MATES} mates')
        if kind == 'width':
            return self._add_width(a, b, name)
        sides = []
        for label, item in (('a', a), ('b', b)):
            if kind == 'lock':
                if isinstance(item, Entity):
                    item = Ref(item.component, None, True)
                if not isinstance(item, Ref) or not item.placed or item.name not in self.components:
                    raise ProgramError('INVALID_MATE', f'lock: {label} is a placed component (what part or place '
                                       'answered)')
                sides.append({'component': item.name, 'entity': 'component', 'name': None})
                continue
            if not isinstance(item, Entity) or item.component not in self.components:
                raise ProgramError('INVALID_MATE', f'{kind}: {label} is component.plane(name), .axis(name) or '
                                   '.port(name) of a placed component')
            sides.append(item.record())
        if sides[0]['component'] == sides[1]['component']:
            raise ProgramError('INVALID_MATE', f'{kind}: a mate ties two different components',
                               component=sides[0]['component'])
        try:
            found = roles(kind, sides[0]['entity'], sides[1]['entity'])
            value = check_value(kind, value, found)
            limits = check_limits(kind, value, *limits)
            align = check_align(kind, align)
        except MateError as exc:
            raise ProgramError(exc.code, f'{kind}: {exc}', **exc.details) from None
        name = self._mate_name(kind, sides[0]['component'], sides[1]['component'], name)
        mate = {'name': name, 'kind': kind, 'a': sides[0], 'b': sides[1]}
        if value is not None:
            mate['value'] = value
        if limits:
            mate['min'], mate['max'] = limits
        if align is not None:
            mate['align'] = align
        self.mates.append(mate)
        return name

    def add_hinge(self, a, b, value, low, high, about, name):
        for label, item in (('a', a), ('b', b)):
            if not isinstance(item, Entity) or item.component not in self.components or \
                    item.kind not in ('plane', 'port'):
                raise ProgramError('INVALID_MATE', f'hinge_angle: {label} is a plane or port of a placed component')
        if not isinstance(about, Entity) or about.kind not in ('axis', 'port') or \
                about.component not in (a.component, b.component):
            raise ProgramError('INVALID_MATE', 'hinge_angle: about is an axis or port of a or b')
        if a.component == b.component:
            raise ProgramError('INVALID_MATE', 'hinge_angle: a mate ties two different components')
        numbers = []
        for label, item in (('value', value), ('min', low), ('max', high)):
            if isinstance(item, bool) or not isinstance(item, (int, float)) or not -360 < item < 360:
                raise ProgramError('INVALID_MATE', f'hinge_angle: {label} is a signed angle in degrees')
            numbers.append(float(item))
        value, low, high = numbers
        if not low <= value <= high or high - low >= 178.:
            raise ProgramError('INVALID_MATE', 'hinge_angle: min <= value <= max, a range under 178 degrees')
        name = self._mate_name('hinge', a.component, b.component, name)
        self.mates.append({'name': name, 'kind': 'angle', 'a': a.record(), 'b': b.record(),
                           'hinge': {'value': value, 'min': low, 'max': high, 'about': about.record(),
                                     'b': b.record()}})
        return name

    def _mate_name(self, kind, first, second, name):
        taken = {mate['name'] for mate in self.mates}
        if name is None:
            base = f'{kind}_{first}_{second}'[:76]
            name, number = base, 2
            while name in taken:
                name, number = f'{base}_{number}', number + 1
        elif not isinstance(name, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_\-]{0,79}', name):
            raise ProgramError('INVALID_MATE', 'a mate name is 1-80 letters, digits, _ or -, starting with a letter')
        elif name in taken or name in self.components:
            raise ProgramError('DUPLICATE_MATE', f'{name!r} is used twice', mate=name)
        return name

    def _add_width(self, walls, tab, name):
        """asm.mate.width((c.plane, c.plane), (d.plane, d.plane)): {kind: width, a, a2 (the walls), b, b2 (the tab)}."""
        pairs = []
        for label, pair in (('walls', walls), ('tab', tab)):
            if not isinstance(pair, (list, tuple)) or len(pair) != 2 or not all(
                    isinstance(item, Entity) and item.component in self.components for item in pair):
                raise ProgramError('INVALID_MATE', f'width: {label} is (c.plane(name), c.plane(name)) of a placed '
                                   'component')
            if pair[0].component != pair[1].component:
                raise ProgramError('INVALID_MATE', f'width: the two planes of {label} belong to one component')
            pairs.append([item.record() for item in pair])
        if pairs[0][0]['component'] == pairs[1][0]['component']:
            raise ProgramError('INVALID_MATE', 'width: a mate ties two different components',
                               component=pairs[0][0]['component'])
        try:
            width_roles([item['entity'] for pair in pairs for item in pair])
        except MateError as exc:
            raise ProgramError(exc.code, f'width: {exc}', **exc.details) from None
        name = self._mate_name('width', pairs[0][0]['component'], pairs[1][0]['component'], name)
        self.mates.append({'name': name, 'kind': 'width', 'a': pairs[0][0], 'a2': pairs[0][1], 'b': pairs[1][0],
                           'b2': pairs[1][1]})
        return name

    def _resolve_fixed(self):
        """fixed=None: a component without mates is fixed; one in a mate is free, except the first declared of each
        group of components tied by mates when none of the group is fixed."""
        mated = {}
        for mate in self.mates:
            a, b = mate['a']['component'], mate['b']['component']
            mated.setdefault(a, set()).add(b)
            mated.setdefault(b, set()).add(a)
        for name, component in self.components.items():
            if component['fixed'] is None:
                component['fixed'] = name not in mated
                component['fixed_default'] = True
        seen = set()
        for name in self.components:
            if name not in mated or name in seen:
                continue
            group, pending = [], [name]
            while pending:
                item = pending.pop()
                if item in seen:
                    continue
                seen.add(item)
                group.append(item)
                pending.extend(mated[item] - seen)
            ordered = [item for item in self.components if item in group]
            if not any(self.components[item]['fixed'] for item in ordered):
                first = next((item for item in ordered if self.components[item].get('fixed_default')), None)
                if first is not None:
                    self.components[first]['fixed'] = True
        for component in self.components.values():
            component.pop('fixed_default', None)

    def compile(self):
        self._resolve_fixed()
        return {'schema': SCHEMA, 'name': self.name, 'components': list(self.components.values()),
                'checks': self.checks, **({'mates': self.mates} if self.mates else {}),
                **({'ports': list(self.ports.values())} if self.ports else {}),
                **({'joints': list(self.joints.values())} if self.joints else {}),
                **({'parameters': {**self.parameters, **{key: {**item, 'master': True} for key, item in
                                                          (self.master_part or {}).get('parameters', {}).items()}}}
                   if self.parameters or self.master_part else {}),
                **({'master': self.master_part['component']} if self.master_part else {}),
                **({'parts': list(self.parts.values())} if self.parts else {}),
                **({'pockets': self.pockets} if self.pockets else {})}


def run_assembly_program(code, parameters=None, folder=None):
    """The compiled program of an assembly program (no SolidWorks): the same sandbox rules as a shape program.
    parameters overrides the values of asm.parameter declarations and of the parameters of the master part
    (UNKNOWN_PARAMETER for a name never declared); folder is the folder of the assembly (asm.master reads its program
    while the program runs)."""
    if not isinstance(code, str) or not code.strip():
        raise ProgramError('INVALID_ARGUMENT', 'code is the text of the assembly program')
    overrides = check_overrides(parameters)
    try:
        tree = ast.parse(code, filename='<assembly_program>')
    except SyntaxError as exc:
        raise ProgramError('PROGRAM_SYNTAX', f'Python syntax error at line {exc.lineno}: {exc.msg}',
                           line=exc.lineno) from None
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.ClassDef, ast.Global, ast.Nonlocal, ast.With,
                             ast.AsyncFunctionDef, ast.While)):
            raise ProgramError('PROGRAM_SYNTAX', f'{type(node).__name__} is not supported', line=node.lineno)
        if (isinstance(node, ast.Attribute) and node.attr.startswith('_')) or \
                (isinstance(node, ast.Name) and node.id.startswith('_')):
            raise ProgramError('PROGRAM_SYNTAX', 'Names starting with "_" are reserved', line=node.lineno)
    made = []

    def assembly(name):
        if made:
            raise ProgramError('INVALID_PROGRAM', 'One assembly(name) per program')
        made.append(AssemblyProgram(name, overrides, folder))
        return made[0]
    safe = dict(range=lambda *a: range(*a) if len(range(*a)) <= 10000 else (_ for _ in ()).throw(
        ProgramError('PROGRAM_LIMIT', 'range is at most 10000 long')), len=len, min=min, max=max, abs=abs,
        round=round, enumerate=enumerate, zip=zip, sum=sum, float=float, int=int, bool=bool, str=str, list=list,
        tuple=tuple, dict=dict, sorted=sorted, any=any, all=all)
    namespace = {'__builtins__': safe, 'assembly': assembly, 'pi': math.pi, 'sin': math.sin, 'cos': math.cos,
                 'sqrt': math.sqrt, 'radians': math.radians, 'degrees': math.degrees}
    import sys
    remaining = [MAX_LINES]

    def trace(frame, event, arg):
        if frame.f_code.co_filename == '<assembly_program>' and event == 'line':
            remaining[0] -= 1
            if remaining[0] <= 0:
                raise ProgramError('PROGRAM_LIMIT', f'The program exceeded {MAX_LINES} line steps')
        return trace
    previous = sys.gettrace()
    try:
        sys.settrace(trace)
        exec(compile(tree, '<assembly_program>', 'exec'), namespace)
    except ProgramError:
        raise
    except Exception as exc:
        raise ProgramError('PROGRAM_EXCEPTION', f'{type(exc).__name__}: {exc}') from None
    finally:
        sys.settrace(previous)
    if not made:
        raise ProgramError('INVALID_PROGRAM', 'An assembly program starts with asm = assembly(name)')
    unknown = sorted(set(overrides) - set(made[0].parameters) -
                     set((made[0].master_part or {}).get('parameters') or {}))
    if unknown:
        declared = sorted(set(made[0].parameters) | set((made[0].master_part or {}).get('parameters') or {}))
        raise ProgramError('UNKNOWN_PARAMETER', 'parameters names what the program never declares with '
                           'asm.parameter or in its master part: ' + ', '.join(unknown[:16]), names=unknown[:64],
                           declared=declared[:64])
    program = made[0].compile()
    if not program['components']:
        raise ProgramError('INVALID_PROGRAM', 'The assembly has no component: asm.part(name, path, at=...)')
    return program


def is_assembly_request(code, output_path=None, document_path=None):
    for path in (output_path, document_path):
        if isinstance(path, str) and path.lower().endswith('.sldasm'):
            return True
    if not isinstance(code, str) or 'assembly(' not in code:
        return False
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return 'model.' not in code
    # AS6: the text of a part program inside an assembly program holds model. in a string; an assembly program
    # calls assembly() and never names model.
    names = [node for node in ast.walk(tree) if isinstance(node, ast.Name)]
    return any(node.id == 'assembly' for node in names) and not any(node.id == 'model' for node in names)


def _absolute(path, folder, what):
    if os.path.isabs(path):
        return os.path.normpath(path)
    if folder is None:
        raise ProgramError('INVALID_PATH', f'{what}: a relative path needs output_path or document_path (it is taken '
                           'from the folder of the assembly)')
    return os.path.normpath(os.path.join(folder, path))


def resolve(program, folder):
    """Absolute files of the components (relative ones from folder); COMPONENT_FILE_NOT_FOUND for a missing one.
    AS6: the output of a part program may be missing (create builds it); its program text is read (text) and hashed
    (sha256): CODE_FILE_NOT_FOUND when its code_path cannot be read."""
    built = set()
    for part in program.get('parts') or []:
        part['path'] = _absolute(part['file'], folder, part['component'])
        if 'code_path' in part:
            source = _absolute(part['code_path'], folder, part['component'])
            part['source_path'] = source
            try:
                text = Path(source).read_text(encoding='utf-8')
            except (OSError, UnicodeDecodeError) as exc:
                raise ProgramError('CODE_FILE_NOT_FOUND', f"{part['component']}: the shape program {source} cannot be "
                                   f'read ({type(exc).__name__})', component=part['component'], path=source) from None
            if not text.strip() or len(text) > MAX_PART_CODE:
                raise ProgramError('INVALID_PART_PROGRAM', f"{part['component']}: {source} holds no shape program of "
                                   f'at most {MAX_PART_CODE} characters', component=part['component'])
        else:
            text = part['code']
        part['text'] = text
        part['sha256'] = hashlib.sha256(text.encode('utf-8')).hexdigest()
        built.add(os.path.normcase(part['path']))
    missing = []
    for component in program['components']:
        path = _absolute(component['file'], folder, component['name'])
        component['path'] = path
        if not os.path.isfile(path) and os.path.normcase(path) not in built:
            missing.append({'component': component['name'], 'path': path})
        if component.get('mesh'):
            # H-08: the mesh the checks measure a graphics component by.
            component['mesh_path'] = _absolute(component['mesh'], folder, component['name'])
            if not os.path.isfile(component['mesh_path']):
                missing.append({'component': component['name'], 'path': component['mesh_path'], 'what': 'mesh'})
    if missing:
        raise ProgramError('COMPONENT_FILE_NOT_FOUND', 'Files of components do not exist: ' +
                           ', '.join(item['component'] for item in missing[:8]), missing=missing[:32])
    resolve_hinges(program)
    resolve_pockets(program)
    return program


def _entity_geometry(entities, side):
    """(kind, geometry in part mm) of a side record from the entities of a part draft, or None."""
    name = side['name']
    if side['entity'] == 'port':
        plane, axis = entities.get(('plane', name + '_Plane')), entities.get(('axis', name + '_Axis'))
        return plane, axis
    if side['entity'] == 'plane':
        return entities.get(('plane', name)) or entities.get(('plane', name + ' Plane')), None
    return None, entities.get(('axis', name))


def _turned(matrix, vector):
    a = [float(v) for v in matrix]
    return [sum(a[j * 3 + i] * float(vector[j]) for j in range(3)) for i in range(3)]


def _signed(first, second, axis):
    """Signed angle (degrees) about axis from vector first to second (both normal to axis)."""
    cross = [first[1] * second[2] - first[2] * second[1], first[2] * second[0] - first[0] * second[2],
             first[0] * second[1] - first[1] * second[0]]
    return math.degrees(math.atan2(sum(c * d for c, d in zip(cross, axis)), sum(x * y for x, y in zip(first, second))))


def resolve_hinges(program):
    """H-12: every hinge_angle becomes an angle limit mate with a plane of b whose angle to a stays on one side of
    0 and 180 degrees over the whole range (b's own plane, its other default planes or its port planes along the
    hinge axis: their normals square to it). HINGE_RANGE when no plane of b keeps the range on one side; it names
    the planes it tried with the range each would measure and the turn of a port plane that would do."""
    components = {item['name']: item for item in program.get('components') or []}
    for mate in program.get('mates') or []:
        hinge = mate.get('hinge')
        if not hinge or mate.get('resolved_hinge'):
            continue
        drafts = {}

        def entities(component):
            if component not in drafts:
                found = draft_of(program, components[component])
                drafts[component] = (found or {}).get('entities') or {
                    ('plane', 'Front Plane'): {'normal': [0., 0., 1.]}, ('plane', 'Top Plane'): {'normal': [0., 1., 0.]},
                    ('plane', 'Right Plane'): {'normal': [1., 0., 0.]}}
            return drafts[component]
        a, b, about = mate['a'], hinge['b'], hinge['about']
        matrix = lambda name: components[name].get('matrix') or [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]
        plane_a = _entity_geometry(entities(a['component']), a)[0]
        axis_geometry = _entity_geometry(entities(about['component']), about)[1]
        plane_b = _entity_geometry(entities(b['component']), b)[0]
        if not plane_a or not axis_geometry or not plane_b:
            raise ProgramError('HINGE_GEOMETRY', f"{mate['name']}: the planes and the axis of the hinge are not known "
                               'before the build (a part without a program): use mate.angle', mate=mate['name'])
        axis = _turned(matrix(about['component']), axis_geometry['direction'])
        size = math.sqrt(sum(v * v for v in axis))
        axis = [v / size for v in axis]
        normal_a = _turned(matrix(a['component']), plane_a['normal'])
        start = _signed(normal_a, _turned(matrix(b['component']), plane_b['normal']), axis)
        candidates = [(b['name'], b['entity'], plane_b)]
        for (kind, name), geometry in entities(b['component']).items():
            if kind == 'plane' and name not in (b['name'], b['name'] + ' Plane', b['name'] + '_Plane'):
                # A port's plane goes in as the plane <port>_Plane: as a port an angle mate takes its axis
                # (INVALID_MATE 'angle does not take a plane and a axis', MCP check of 6.46.0rc58).
                entity, label = 'plane', name
                if entity == 'plane' and name.endswith(' Plane') and name[:-6] in ('Front', 'Top', 'Right'):
                    label = name[:-6]          # the default planes as a program names them
                candidates.append((label, entity, geometry))
        chosen, tried = None, []
        for label, entity, geometry in candidates:
            normal = _turned(matrix(b['component']), geometry['normal'])
            if abs(sum(x * y for x, y in zip(normal, axis))) > 1e-6:
                continue                       # not turned by the hinge
            offset = _signed(normal_a, normal, axis) - start
            ends = [((t + offset + 180.) % 360.) - 180. for t in (hinge['min'], hinge['max'])]
            ends = [e if abs(e) > 1e-9 else 0. for e in ends]
            tried.append({'plane': label, 'offset_deg': round(offset, 3),
                          'range_deg': [round(hinge['min'] + offset, 3), round(hinge['max'] + offset, 3)]})
            low, high = min(ends), max(ends)
            # One side of the mate: the range in (2, 178) or in (-178, -2), without wrapping.
            wraps = high - low > hinge['max'] - hinge['min'] + 1e-6
            if not wraps and (2. < low and high < 178. or -178. < low and high < -2.):
                measured = sorted(abs(e) for e in ends)
                value = abs(((hinge['value'] + offset + 180.) % 360.) - 180.)
                chosen = {'b': {'component': b['component'], 'entity': entity, 'name': label}, 'value': value,
                          'min': measured[0], 'max': measured[1], 'offset_deg': round(offset, 6)}
                break
        if chosen is None:
            # MCP check of 6.46.0rc58: name what was tried and the turn that works (the range centred on 90).
            turn = 90. - (hinge['min'] + hinge['max']) / 2.
            seen = '; '.join(f"{item['plane']} {item['range_deg'][0]:g}..{item['range_deg'][1]:g}" for item in tried)
            fits = hinge['max'] - hinge['min'] < 176.
            raise ProgramError('HINGE_RANGE', f"{mate['name']}: the range {hinge['min']:g}..{hinge['max']:g} degrees "
                               f"passes 0 or 180 against every plane of {b['component']} along the hinge axis "
                               f"({seen or 'none'}); " + (
                                   f"add a port to {b['component']} whose plane is turned {turn:g} degrees about the "
                                   f"hinge axis from {b['name']} (its axis, the plane normal, square to the hinge "
                                   f"axis): the mate then measures {hinge['min'] + turn:g}..{hinge['max'] + turn:g}"
                                   if fits else 'a range of 176 degrees or more fits no angle mate: split it'),
                               mate=mate['name'], tried=tried, **({'port_turn_deg': round(turn, 6)} if fits else {}))
        mate.update(b=chosen['b'], value=round(chosen['value'], 9), min=round(chosen['min'], 9),
                    max=round(chosen['max'], 9), resolved_hinge={'plane': chosen['b'], 'offset_deg': chosen['offset_deg'],
                                                                 'signed': [hinge['min'], hinge['max']]})


def resolve_pockets(program):
    """R-10: append every asm.pocket to the program text of its host part: a floor plane at the lowest point of
    tool, the footprint of tool (its draft in host coordinates, projected along up and grown by clearance) as an
    outline in model coordinates, and a cut of depth + POCKET_THROUGH_MM up from the floor, scoped to the bodies of
    host the pocket meets. The text changes with tool and its place, so the host part is rebuilt (its sha256 and
    program hash follow the text). Each pocket gets result: bodies, floor_mm, removed_mm3, or POCKET_NO_EFFECT."""
    pockets = program.get('pockets') or []
    if not pockets:
        return
    import numpy as np
    from manifold3d import JoinType
    from .motion_rules import affine
    components = {item['name']: item for item in program['components']}

    def square(array):
        return np.vstack([np.array(affine(array or [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]), float),
                          [0., 0., 0., 1.]])
    for pocket in pockets:
        host, tool = components[pocket['host']], components[pocket['tool']]
        part = part_of(program, host.get('path'))
        if part is None or part.get('text') is None:
            raise ProgramError('POCKET_HOST', f"{pocket['name']}: {host['name']} has no part program here",
                               component=host['name'])
        found = draft_of(program, tool)
        if found is None or found.get('solid') is None:
            raise ProgramError('POCKET_TOOL_UNKNOWN', f"{pocket['name']}: {tool['name']} has no draft (no shape program "
                               'and no mesh): its footprint is not known before the build', component=tool['name'])
        host_matrix = square(host.get('matrix'))
        relative = np.linalg.inv(host_matrix) @ square(tool.get('matrix'))
        normal = np.linalg.inv(host_matrix[:3, :3]) @ np.array(POCKET_UP[pocket['up']])
        normal /= np.linalg.norm(normal)
        seed = np.array([0., 0., -1.]) if abs(normal[0]) > .9 else np.array([1., 0., 0.])
        x = seed - seed.dot(normal) * normal
        x /= np.linalg.norm(x)
        y = np.cross(normal, x)
        frame = np.vstack([x, y, normal])                          # host mm -> (u, v, height)
        to_frame = np.hstack([frame, np.zeros((3, 1))]) @ relative
        placed = found['solid'].transform(to_frame[:3, :].tolist())
        floor = float(placed.bounding_box()[2])
        shadow = placed.project()
        if pocket['clearance']:
            shadow = shadow.offset(pocket['clearance'], JoinType.Round, 2., 32)
        rings = [ring for ring in shadow.simplify(.02).to_polygons() if len(ring) >= 3]
        height = pocket['depth'] + POCKET_THROUGH_MM
        prism = shadow.extrude(height).translate([0., 0., floor])
        back = np.hstack([frame.T, np.zeros((3, 1))])               # (u, v, height) -> host mm
        cutter = prism.transform(back.tolist())
        from ..shape_draft import draft_components
        drafted = draft_components(_compiled(part['text'], part.get('parameters') or {}))
        hit, removed = [], 0.
        for key, item in drafted.items():
            if item.get('solid') is None or item.get('consumed_by') is not None or item.get('helper') or \
                    item.get('output') == 'sheet':
                continue
            volume = (item['solid'] ^ cutter).volume()
            if volume > 1e-6:
                hit.append(key)
                removed += volume
        result = {'floor_mm': [round(float(v), 4) for v in floor * normal], 'up_in_host': [round(float(v), 6)
                  for v in normal], 'outline_points': sum(len(ring) for ring in rings)}
        if not hit:
            pocket['result'] = {**result, 'removed_mm3': 0., 'warning': 'POCKET_NO_EFFECT'}
            continue
        point = lambda u, v: tuple(round(float(c), 4) for c in u * x + v * y + floor * normal)
        segments = []
        for ring in rings:
            corners = [point(u, v) for u, v in ring]
            segments += [("('line', %r, %r)" % (a, b)) for a, b in zip(corners, corners[1:] + corners[:1]) if a != b]
        origin = tuple(round(float(c), 4) for c in floor * normal)
        vector = lambda values: tuple(round(float(c), 9) for c in values)
        code = (f"\n# asm.pocket {pocket['name']}: the footprint of {tool['name']} (clearance {pocket['clearance']:g} mm), "
                f"{pocket['depth']:g} mm deep; written by the assembly program, an edit of it writes it again\n"
                f"model.extrude({pocket['name']!r}, model.outline({pocket['name'] + '_Outline'!r}, "
                f"model.plane({pocket['name'] + '_Floor'!r}, origin={origin!r}, normal={vector(normal)!r}, "
                f"x_dir={vector(x)!r}), [{', '.join(segments)}], coords='model'), operation='cut', "
                f"direction={vector(normal)!r}, depth={height:g}, scope={sorted(hit)!r})\n"
                # The cut ends 1 mm past the face of host on purpose: no face there for the end check to find.
                f"model.accept_warning('EXTRUDE_END_CHECK_AMBIGUOUS', component={pocket['name']!r}, "
                "reason='asm.pocket: the cut runs 1 mm past the face of host')\n")
        text = part['text'].rstrip('\n') + '\n' + code
        if len(text) > MAX_PART_CODE:
            raise ProgramError('POCKET_TOO_COMPLEX', f"{pocket['name']}: the outline makes the program of "
                               f"{host['name']} longer than {MAX_PART_CODE} characters", component=host['name'])
        part['text'] = text
        # A cut of a shape program names its result after itself: the body of host is called after the pocket.
        pocket['result'] = {**result, 'bodies': sorted(hit), 'removed_mm3': round(removed, 4),
                            'renamed': {body: pocket['name'] for body in sorted(hit)}}
    for part in program.get('parts') or []:
        if part.get('text') is not None:
            part['sha256'] = hashlib.sha256(part['text'].encode('utf-8')).hexdigest()


def part_of(program, path):
    """The part program (AS6) whose output is path, or None."""
    if not path:
        return None
    key = os.path.normcase(os.path.normpath(path))
    return next((part for part in program.get('parts') or []
                 if part.get('path') and os.path.normcase(part['path']) == key), None)


def stored_program(program):
    """The compiled program as the record keeps it: without the program texts read from code_path files."""
    if not program.get('parts'):
        return program
    return {**program, 'parts': [{key: value for key, value in part.items() if key != 'text'}
                                 for part in program['parts']]}


_DRAFTS = {}
_SIDECARS = {}
_COMPILED = {}


def _compiled(source, overrides):
    """The compiled shape program of a text with parameter overrides, cached (ProgramError for a broken program)."""
    key = (hashlib.sha256(source.encode('utf-8')).hexdigest(), json.dumps(overrides or {}, sort_keys=True))
    if key not in _COMPILED:
        from ..shape_program import run_program
        _COMPILED[key] = run_program(source, dict(overrides) if overrides else None)
        while len(_COMPILED) > 64:
            _COMPILED.pop(next(iter(_COMPILED)))
    return _COMPILED[key]


def _drafted(source, overrides):
    """{'box', 'entities', 'solid', 'program_hash'} of a shape program run with parameter overrides, cached by the
    text and the values. solid is the union of its draft solids (manifold3d, part mm) or None without them."""
    key = (hashlib.sha256(source.encode('utf-8')).hexdigest(), json.dumps(overrides or {}, sort_keys=True))
    if key not in _DRAFTS:
        from ..shape_draft import draft_components, draft_extents
        program = _compiled(source, overrides)
        drafted = draft_components(program)
        extents = draft_extents(program, drafted)
        finals = [item.get('solid') for item in drafted.values()
                  if item.get('consumed_by') is None and not item.get('helper') and item.get('output') != 'sheet']
        _DRAFTS[key] = {'box': list(extents['bbox']) if extents.get('bbox') else None,
                        'entities': program_entities(program),
                        'solid': _union(finals) if finals and all(item is not None for item in finals) else None,
                        'solids': len(finals), 'program_hash': program['program_hash']}
        while len(_DRAFTS) > 64:
            _DRAFTS.pop(next(iter(_DRAFTS)))
    return _DRAFTS[key]


def _part_program(path):
    """The draft of a part from its shape program (.shape.json beside it) with the parameter values it was built
    with (an edit with parameters keeps the text and changes them); None without one."""
    sidecar = Path(path).with_suffix('.shape.json')
    if not sidecar.is_file():
        return None
    key = (str(sidecar).lower(), sidecar.stat().st_mtime_ns)
    if key not in _SIDECARS:
        record = json.loads(sidecar.read_text(encoding='utf-8'))
        if record.get('schema') == SCHEMA:
            return None                     # an assembly record: component_draft reads it
        parameters = (record.get('program') or {}).get('parameters') or {}
        _SIDECARS[key] = (record['source'], {name: item['value'] for name, item in parameters.items()
                                             if isinstance(item, dict) and 'value' in item})
        while len(_SIDECARS) > 256:
            _SIDECARS.pop(next(iter(_SIDECARS)))
    source, values = _SIDECARS[key]
    return _drafted(source, values)


def _part_error(part, exc):
    details = {key: value for key, value in exc.details.items() if key != 'component'}
    return ProgramError(exc.code, f"the shape program of {part['component']}: {exc}", component=part['component'],
                        **details)


def part_program_hash(part):
    """The program hash a part program builds with its parameters (the hash its .shape.json then holds)."""
    try:
        return _compiled(part['text'], part.get('parameters') or {})['program_hash']
    except ProgramError as exc:
        raise _part_error(part, exc) from None


def program_part_draft(part):
    """The draft of a part program of the assembly program (AS6): its text run with its parameters; None when the
    program compiles but its draft cannot be made (the part comes with create: COMPONENT_GEOMETRY_UNKNOWN)."""
    part_program_hash(part)                  # a broken program is an error of the assembly program
    try:
        return _drafted(part['text'], part.get('parameters') or {})
    except ProgramError as exc:
        raise _part_error(part, exc) from None
    except Exception:
        return None


def draft_of(program, component):
    """The draft of a component: a part program from its program, any other file from what is beside it; H-17: a
    part without a program by its mesh (asm.part mesh=, the <part>.mesh.stl of import_file, or the tessellation the
    last create or edit of an assembly kept of it)."""
    part = part_of(program, component.get('path'))
    if part is not None and part.get('text') is not None:
        return program_part_draft(part)
    found = component_draft(component.get('path') or '')
    if found is None and component.get('mesh_path'):
        found = mesh_draft(component['mesh_path'])
    return found


def part_mesh_cache(path):
    """(stl, json) where create and edit of an assembly keep the tessellation of a part without a program, by the full
    path of the part."""
    import hashlib
    import os
    folder = Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'SolidworksMCP' / 'part-meshes'
    stem = hashlib.sha1(str(Path(path).resolve()).lower().encode('utf-8')).hexdigest()[:20]
    return folder / f'{stem}.stl', folder / f'{stem}.json'


def cached_part_mesh(path):
    """The kept tessellation of a part while the part file is the one it was made from, else None."""
    stl, facts = part_mesh_cache(path)
    try:
        stat, known = Path(path).stat(), json.loads(facts.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if known.get('size') != stat.st_size or known.get('mtime_ns') != stat.st_mtime_ns or not stl.is_file():
        return None
    return stl


_MESH_DRAFTS = {}


def mesh_draft(mesh_path):
    """{'box', 'entities', 'solid', 'solids', 'mesh'} of a part drawn by a mesh (solid when the mesh closes)."""
    from .mesh_pairs import part_triangles, solid_of
    try:
        stat = Path(mesh_path).stat()
    except OSError:
        return None
    key = (str(mesh_path).lower(), stat.st_size, stat.st_mtime_ns)
    if key not in _MESH_DRAFTS:
        try:
            triangles = part_triangles(mesh_path)
        except Exception:
            return None
        if triangles is None or not len(triangles):
            return None
        points = triangles.reshape(-1, 3)
        _MESH_DRAFTS[key] = {'box': [*points.min(axis=0).tolist(), *points.max(axis=0).tolist()],
                             'entities': {}, 'solid': solid_of(triangles), 'solids': 1, 'mesh': str(mesh_path)}
        while len(_MESH_DRAFTS) > 64:
            _MESH_DRAFTS.pop(next(iter(_MESH_DRAFTS)))
    return _MESH_DRAFTS[key]


def _union(solids):
    result = solids[0]
    for solid in solids[1:]:
        result = result + solid
    return result


def component_draft(path, depth=0):
    """{'box', 'entities', 'solid', 'partial'} of a component file: a part from its shape program, an assembly from
    its assembly program record (its components where the record says they stand after the build, its own ports and
    default planes); None without either."""
    if not isinstance(path, str) or not path:
        return None
    if path.lower().endswith('.sldprt'):
        found = _part_program(path)
        if found is None:
            # H-17: a part without a program is drawn by its mesh.
            from .mesh_import import mesh_sidecar
            sidecar = mesh_sidecar(path)
            source = sidecar if sidecar.is_file() else cached_part_mesh(path)
            found = mesh_draft(source) if source is not None else None
        return found
    if depth > 8:
        return None
    record = read_assembly_record(path)
    if record is None:
        return None
    from .mate_rules import DEFAULT_GEOMETRY, port_geometry
    from .motion_rules import affine
    program = record.get('program') or {}
    placed = record.get('placed') or {}
    boxes, solids, partial = [], [], False
    for component in program.get('components') or []:
        child = component_draft(component.get('path') or '', depth + 1)
        if child is not None and child.get('box') is None and child.get('solids') == 0:
            continue                    # a skeleton without bodies (asm.master of the subassembly)
        if child is None or child.get('box') is None:
            partial = True
            continue
        array = placed.get(component['name']) or component['matrix']
        boxes.append(placed_box(child['box'], array))
        if child.get('solid') is not None:
            solids.append(child['solid'].transform(affine(array)))
        else:
            partial = True
        partial = partial or bool(child.get('partial'))
    if not boxes:
        return None
    entities = {('plane', name): {'kind': 'plane', 'point': list(point), 'normal': list(normal)}
                for name, (point, normal) in DEFAULT_GEOMETRY.items()}
    for port in program.get('ports') or []:
        frame = port['frame']
        entities[('port', port['name'])] = dict(frame)
        entities[('axis', port['name'] + '_Axis')] = port_geometry(frame, 'axis')
        entities[('plane', port['name'] + '_Plane')] = port_geometry(frame, 'plane')
    return {'box': [min(box[i] for box in boxes) for i in range(3)] + [max(box[i + 3] for box in boxes)
                                                                         for i in range(3)],
            'entities': entities, 'solid': None if partial or not solids else _union(solids), 'partial': partial}


def part_draft(path):
    """(box [x0, y0, z0, x1, y1, z1] mm in component coordinates, method) of a part or an assembly made by programs,
    or None."""
    found = component_draft(path)
    return None if found is None else (found['box'], 'shape program draft of the part' if
                                       str(path).lower().endswith('.sldprt') else 'drafts of its components')


def program_entities(program):
    """{(entity, name): geometry or port frame} of a compiled shape program: the default planes, every
    model.plane, every model.port with its axis <name>_Axis and plane <name>_Plane."""
    from ..shape_freeform import plane_frame, port_frame
    from .mate_rules import DEFAULT_GEOMETRY, port_geometry
    found = {('plane', name): {'kind': 'plane', 'point': list(point), 'normal': list(normal)}
             for name, (point, normal) in DEFAULT_GEOMETRY.items()}
    for node in program.get('nodes') or []:
        if node['kind'] == 'plane':
            frame = plane_frame(node['geometry'], node['id'])
            found[('plane', node['id'])] = {'kind': 'plane', 'point': list(frame['origin']),
                                            'normal': list(frame['normal'])}
        elif node['kind'] == 'port':
            frame = port_frame(node['geometry'], node['id'])
            found[('port', node['id'])] = {key: list(frame[key]) for key in ('origin', 'x_axis', 'y_axis', 'z_axis')}
            found[('axis', node['id'] + '_Axis')] = port_geometry(frame, 'axis')
            found[('plane', node['id'] + '_Plane')] = port_geometry(frame, 'plane')
    return found


def entity_of(entities, side, role):
    """Part geometry of one side of a mate for its role, from program_entities; None when the part lacks it."""
    from .mate_rules import DEFAULT_PLANES, port_geometry
    if side['entity'] == 'port':
        frame = entities.get(('port', side['name']))
        return None if frame is None else port_geometry(frame, role)
    name = side['name']
    if side['entity'] == 'plane':
        name = DEFAULT_PLANES.get(name, name)
    return entities.get((side['entity'], name))


def mate_drafts(program, warnings):
    """How far the placements of the program are from each mate (mate_rules.measure), and the warnings:
    MATE_ENTITY_UNKNOWN (the part's shape program has no such plane, axis or port) and MATE_DISAGREES_WITH_PLACEMENT,
    one per component the solver will move (its mates and how far they are off) and one per mate between two fixed
    components that the placements do not meet (it fails natively)."""
    from .mate_rules import (DEFAULT_PLANES, DRAFT_DEG, DRAFT_MM, meets, measure, measure_width, placed,
                             rounded_measure, roles, width_roles)
    by_name = {component['name']: component for component in program['components']}
    results = []
    for mate in program.get('mates') or []:
        item = {'name': mate['name'], 'kind': mate['kind'],
                'a': {k: v for k, v in mate['a'].items() if v is not None},
                'b': {k: v for k, v in mate['b'].items() if v is not None}}
        for key in ('value', 'align', 'min', 'max'):
            if key in mate:
                item[key] = mate[key]
        for key in ('a2', 'b2'):
            if key in mate:
                item[key] = {k: v for k, v in mate[key].items() if v is not None}
        free = [side['component'] for side in (mate['a'], mate['b']) if not by_name[side['component']]['fixed']]
        item['free'] = free
        if mate['kind'] == 'lock':
            item['satisfied'] = True
            results.append(item)
            continue
        if mate['kind'] == 'width':
            order = (mate['a'], mate['a2'], mate['b'], mate['b2'])
            found_sides = list(zip(order, width_roles([side['entity'] for side in order])))
        else:
            found_sides = list(zip((mate['a'], mate['b']), roles(mate['kind'], mate['a']['entity'],
                                                                 mate['b']['entity'])))
        geometry = []
        for side, role in found_sides:
            component = by_name[side['component']]
            found = draft_of(program, component)
            if found is None:
                geometry.append(None)
                continue
            entity = entity_of(found['entities'], side, role)
            if entity is None:
                aliases = {native: alias for alias, native in DEFAULT_PLANES.items()}
                known = sorted(aliases.get(name, name) for kind, name in found['entities'] if kind == side['entity'])
                warnings.append({'code': 'MATE_ENTITY_UNKNOWN', 'mate': mate['name'], 'component': side['component'],
                                 'entity': side['entity'], 'name': side['name'], 'known': known[:24],
                                 'message': f"the shape program of {os.path.basename(component['path'])} has no "
                                            f"{side['entity']} {side['name']!r}: create fails unless the part has "
                                            'it natively'})
            geometry.append(None if entity is None else placed(entity, component['matrix']))
        if None in geometry:
            item['satisfied'] = None
            results.append(item)
            continue
        measured = (measure_width(geometry[:2], geometry[2:]) if mate['kind'] == 'width' else
                    measure(mate['kind'], geometry[0], geometry[1], mate.get('value')))
        holds, reason = meets(mate['kind'], measured, mate.get('align'), DRAFT_MM, DRAFT_DEG)
        item.update(satisfied=holds, residual=rounded_measure(measured))
        if not holds:
            item['off'] = reason
            if not free:
                warnings.append({'code': 'MATE_DISAGREES_WITH_PLACEMENT', 'mate': mate['name'], 'off': reason,
                                 'distance_mm': round(measured['distance_mm'], 6),
                                 'angle_deg': round(measured['angle_deg'], 6), 'moves': [],
                                 'message': 'both components are fixed and their placements do not meet the mate: '
                                            'it fails natively; give one fixed=False or correct at'})
        results.append(item)
    moved = {}
    for item in results:
        if item.get('satisfied') is False and item['free']:
            entry = moved.setdefault(item['free'][-1], {'mates': [], 'distance_mm': 0., 'angle_deg': 0.})
            entry['mates'].append(item['name'])
            entry['distance_mm'] = max(entry['distance_mm'], item['residual']['distance_mm'])
            entry['angle_deg'] = max(entry['angle_deg'], item['residual']['angle_deg'])
    for component, entry in moved.items():
        warnings.append({'code': 'MATE_DISAGREES_WITH_PLACEMENT', 'moves': [component], **entry,
                         'message': f"the solver moves {component} from its at: its mates are off by up to "
                                    f"{entry['distance_mm']:g} mm and {entry['angle_deg']:g} degrees there"})
    return results


def placed_box(box, array):
    from .assembly_transforms import apply
    corners = [apply(array, (x, y, z)) for x in (box[0], box[3]) for y in (box[1], box[4]) for z in (box[2], box[5])]
    return [min(c[i] for c in corners) for i in range(3)] + [max(c[i] for c in corners) for i in range(3)]


GAP_SEARCH_MM = 10.           # draft clearances are searched this far (manifold min_gap)


def _placed_solids(program):
    """{component: draft solid in assembly mm} of the components whose drafts have solids."""
    from .motion_rules import affine
    solids = {}
    for component in program['components']:
        found = draft_of(program, component)
        if found is not None and found.get('solid') is not None:
            solids[component['name']] = found['solid'].transform(affine(component['matrix']))
    return solids


def _solid_pair(a, b, search=GAP_SEARCH_MM):
    """(overlap mm3, clearance mm or None beyond search) of two draft solids."""
    volume = (a ^ b).volume()
    if volume > 1e-6:
        return volume, 0.
    gap = a.min_gap(b, search)
    return 0., (gap if gap < search else None)


def _boxes_apart(a, b, margin):
    from .body_relations import box_distance
    first, second = list(a.bounding_box()), list(b.bounding_box())
    return box_distance(first, second) > margin


def motion_draft(program, check):
    """A motion check on the draft solids: the moving components turned or slid position by position against the
    others (motion_rules.sweep). None when a solid or the axis is not known without SolidWorks."""
    from .mate_rules import placed
    from .motion_rules import affine, compose, motion_array, sweep
    joint = next(item for item in program.get('joints') or [] if item['name'] == check['joint'])
    by_name = {component['name']: component for component in program['components']}
    if 'entity' in joint:
        side = joint['entity']
        found = draft_of(program, by_name[side['component']])
        entity = None if found is None else entity_of(found['entities'], side, 'axis')
        if entity is None:
            return None
        line = placed(entity, by_name[side['component']]['matrix'])
        point, direction = line['point'], line['direction']
    else:
        point, direction = joint['point'], joint['direction']
    ignored = {tuple(pair) for pair in check['ignore']}
    moving, static = {}, {}
    for component in program['components']:
        found = draft_of(program, component)
        solid = None if found is None else found.get('solid')
        if component['name'] in joint['moving']:
            if solid is None:
                return None
            moving[component['name']] = (solid, component['matrix'])
        elif solid is not None and component['name'] not in set(check.get('exclude') or ()):
            static[component['name']] = solid.transform(affine(component['matrix']))
    margin = check['min_clearance_mm'] + GAP_SEARCH_MM

    def measure(position):
        move = motion_array(joint['kind'], point, direction, position)
        overlap, clearance, nearest, pairs = 0., None, None, []
        for name, (solid, array) in moving.items():
            placed_solid = solid.transform(affine(compose(move, array)))
            for other, other_solid in static.items():
                if tuple(sorted((name, other))) in ignored or _boxes_apart(placed_solid, other_solid, margin):
                    continue
                volume, gap = _solid_pair(placed_solid, other_solid)
                if volume > 0:
                    overlap, gap = overlap + volume, 0.
                    pairs.append({'a': name, 'b': other, 'overlap_mm3': round(volume, 4)})
                elif gap is not None and gap <= check['min_clearance_mm'] + 1e-3:
                    pairs.append({'a': name, 'b': other, 'clearance_mm': round(gap, 4)})
                if gap is not None and (clearance is None or gap < clearance):
                    clearance, nearest = gap, {'a': name, 'b': other}
        return {'overlap_mm3': overlap, 'clearance_mm': clearance, 'nearest': nearest, 'pairs': pairs}
    result = sweep(check['positions'], measure, check['min_clearance_mm'])
    result.pop('positions')
    unknown = sorted(set(by_name) - set(moving) - set(static))
    starts = [name for name in list(moving) if not by_name[name]['fixed']]
    return {**result, 'method': 'draft solids (manifold3d) of the part programs, turned or slid position by '
                                 'position; the first contact narrowed down by bisection',
            **({'not_measured': unknown} if unknown else {}),
            **({'start_positions': starts} if starts else {})}


def draft(program):
    """Boxes of the components in assembly coordinates and the checks predicted from them: boxes, and where the
    parts have draft solids (manifold3d), the overlaps, clearances and motions measured on them."""
    from .body_relations import box_distance
    boxes, warnings, meshes = {}, [], {}
    for component in program['components']:
        found = draft_of(program, component)
        if found is not None and found.get('mesh'):
            # H-17: say which components the draft draws by a mesh (MCP check of 6.46.0rc58: the answer named only
            # 'the part programs').
            meshes[component['name']] = found['mesh']
        if found is None:
            warnings.append({'code': 'COMPONENT_GEOMETRY_UNKNOWN', 'component': component['name'],
                             'message': 'The part has no shape program and no mesh beside it: its box comes with '
                                        'create (create and edit keep its tessellation for the next analyze; '
                                        "asm.part(..., mesh='file.stl') binds one now)"})
            continue
        if found.get('partial'):
            warnings.append({'code': 'COMPONENT_GEOMETRY_PARTIAL', 'component': component['name'],
                             'message': 'some components of this subassembly have no program: its box and solid '
                                        'are partial'})
        if found.get('box') is None:
            continue                    # a skeleton without bodies (asm.master): nothing to box or to measure
        boxes[component['name']] = [round(v, 6) for v in placed_box(found['box'], component['matrix'])]
    solids = _placed_solids(program) if any(check['kind'] in ('no_interference', 'clearance')
                                            for check in program['checks']) else {}
    predicted = []
    names = sorted(boxes)
    for check in program['checks']:
        if check['kind'] == 'no_interference':
            ignored = {tuple(pair) for pair in check['ignore']}
            # H-03: components the check excludes take no part in it.
            pool = [name for name in names if name not in set(check.get('exclude') or ())]
            touching = [[a, b] for i, a in enumerate(pool) for b in pool[i + 1:]
                        if tuple(sorted((a, b))) not in ignored and box_distance(boxes[a], boxes[b]) == 0. and
                        all(min(boxes[a][k + 3], boxes[b][k + 3]) - max(boxes[a][k], boxes[b][k]) > 1e-6
                            for k in range(3))]
            item = {**check, 'boxes_overlap': touching, 'method': 'boxes of the part drafts: an overlap of boxes is a '
                    'possible interference, create measures the bodies'}
            measured = [pair for pair in touching if pair[0] in solids and pair[1] in solids]
            if measured:
                overlaps = []
                for a, b in measured:
                    volume, _ = _solid_pair(solids[a], solids[b], 1e-3)
                    if volume > 0:
                        overlaps.append({'a': a, 'b': b, 'volume_mm3': round(volume, 4)})
                item.update(draft_overlaps=overlaps, method='boxes, then the draft solids (manifold3d) of the pairs '
                            'whose boxes overlap; create measures the bodies')
            predicted.append(item)
        elif check['kind'] == 'clearance' and check['a'] in boxes and check['b'] in boxes:
            item = {**check, 'box_gap_mm': round(box_distance(boxes[check['a']], boxes[check['b']]), 6),
                    'method': 'distance of the boxes: a lower bound of the clearance'}
            if check['a'] in solids and check['b'] in solids:
                volume, gap = _solid_pair(solids[check['a']], solids[check['b']], 1e3)
                item.update(draft_clearance_mm=round(0. if volume > 0 else gap, 4),
                            **({'draft_overlap_mm3': round(volume, 4)} if volume > 0 else {}),
                            method='the draft solids (manifold3d, curves in 64 segments); create measures the bodies')
            predicted.append(item)
        elif check['kind'] == 'motion':
            found = motion_draft(program, check)
            predicted.append(check_answer(check, found if found is not None else
                                          {'method': 'measured by create: a moving or static part has no draft '
                                                     'solid, or the joint axis is not in a program'}))
        else:
            predicted.append({**check, 'method': 'measured by create'})
    answer = {'components': [{'name': c['name'], 'file': os.path.basename(c['path']), 'at': c['at'],
                              'rotate': c['rotate'], 'fixed': c['fixed'], **({'box_mm': boxes[c['name']]}
                                                                             if c['name'] in boxes else {}),
                              **({'draft': 'mesh', 'mesh': meshes[c['name']]} if c['name'] in meshes else {})}
                             for c in program['components']],
              'checks': predicted, 'warnings': warnings}
    if program.get('mates'):
        answer['mates'] = mate_drafts(program, warnings)
    if program.get('parameters'):
        answer['parameters'] = {name: item['value'] for name, item in program['parameters'].items()}
    if program.get('pockets'):
        answer['pockets'] = pocket_answers(program)
        warnings += pocket_warnings(program)
    return answer


def pocket_answers(program):
    """The pockets of an assembly program as answers report them (R-10)."""
    return [{key: item[key] for key in ('name', 'host', 'tool', 'depth', 'clearance', 'up')} | (item.get('result') or {})
            for item in program.get('pockets') or []]


def pocket_warnings(program):
    return [{'code': 'POCKET_NO_EFFECT', 'pocket': item['name'], 'host': item['host'], 'tool': item['tool'],
             'message': f"{item['tool']} does not reach into {item['host']}: its lowest point is the floor of the "
                        f"pocket, so place it {item['depth']:g} mm into {item['host']} (where it sits); nothing is "
                        'cut until then'}
            for item in program.get('pockets') or [] if (item.get('result') or {}).get('warning') == 'POCKET_NO_EFFECT']


def parts_answer(actions):
    """The part programs of an answer: component, file, action and parameters (AS6)."""
    return [{key: item[key] for key in ('component', 'file', 'action', 'parameters', 'changed_outside')
             if key in item} for item in actions]


def program_name(inverse, native):
    """The program name of a component, nested ones too: 'sub-1/part-1' answers as '<sub>/part-1'."""
    head, _, rest = str(native).partition('/')
    name = inverse.get(head, head)
    return f'{name}/{rest}' if rest else name


def unmeasured_of(unmeasured, inverse, wanted=None):
    """The entries of unmeasured_components (SolidWorks names) under program names; wanted: the program names of the
    top-level components a check measures (None: all)."""
    found = []
    for item in unmeasured:
        name = program_name(inverse, item['component'])
        if wanted is None or name.split('/')[0] in wanted:
            found.append({**item, 'component': name})
    return found


def program_meshes(program, names):
    """H-08: {SolidWorks name: mesh file} of the components asm.part(..., mesh=) binds to a mesh."""
    return {names[item['name']]: item['mesh_path'] for item in program.get('components') or []
            if item.get('mesh_path') and item['name'] in names}


def unmeasured_failure(item, unmeasured):
    """A check that could not measure a component is not passed (H-08: a
    graphics component with a mesh is measured by it)."""
    from .build_assembly import failing_unmeasured, split_unmeasured
    failing = failing_unmeasured(unmeasured)
    rest, by_mesh = split_unmeasured(unmeasured)
    if rest:
        item['unmeasured'] = rest
    if by_mesh and not item.get('mesh_components'):
        item['measured_by_mesh'] = by_mesh
    if failing:
        item.update(passed=False, reason='UNMEASURED',
                    hint='graphics_only: the part holds a mesh imported as graphics; no_bodies: no solid body loaded '
                         '(missing files of a subassembly); lightweight: resolve it. The check cannot measure such a '
                         'component: model the interfaces as solids, or leave it out with exclude=[...] and say so')
    return item


CHECKS_BUDGET_SEC = 180.       # H-07: what the checks of an assembly build may take by default


def check_label(check):
    """'clearance A-B', 'motion flip', 'no_interference': a check as progress and not_checked name it."""
    if check.get('kind') == 'clearance':
        return f"clearance {check.get('a')}-{check.get('b')}"
    if check.get('kind') == 'motion':
        return f"motion {check.get('joint')}"
    return str(check.get('kind'))


def native_checks(automation, doc, program, names, unmeasured=None, budget_sec=None):
    """The checks of the program measured on the built assembly; names maps program names to components.

    a check that cannot measure a component (a mesh imported as graphics, a
    component without bodies, a lightweight one) is not passed: passed false, reason UNMEASURED, unmeasured names it.
    The values it could not measure are no longer null-and-passed."""
    from .build_assembly import _pair_evidence, _placed_copies, component_interference, unmeasured_components
    from .com_utils import com_get, typed
    inverse = {value: key for key, value in names.items()}
    meshes = program_meshes(program, names)
    if unmeasured is None:
        masters = {names[program['master']]} if program.get('master') in names else set()
        unmeasured = unmeasured_components(automation, doc, expected_empty=masters, meshes=meshes) \
            if program['checks'] else []
    with_mesh = {entry['component']: entry['mesh'] for entry in unmeasured if entry.get('mesh')}
    results = []
    # Progress per check (and per position of a motion), and a time budget:
    # a check the budget does not reach is skipped (reason BUDGET), a motion sweep it cuts short is partial.
    deadline = time.monotonic() + (CHECKS_BUDGET_SEC if budget_sec is None else float(budget_sec))
    runtime = getattr(automation, '_runtime', None)
    for index, check in enumerate(program['checks']):
        excluded = set(check.get('exclude') or ())
        if time.monotonic() > deadline:
            results.append({**check, 'passed': False, 'skipped': True, 'reason': 'BUDGET'})
            continue
        if runtime is not None:
            try:
                runtime.record_progress('checks', completed=index, total=len(program['checks']), unit='checks',
                                        check=check_label(check))
            except Exception:
                pass
        if check['kind'] == 'no_interference':
            measured = None
            if excluded:
                measured = [native for name, native in names.items() if name not in excluded]
            found = component_interference(automation, doc, measured, check['min_clearance_mm'], 400, meshes=meshes,
                                           internal=bool(check.get('internal')))
            ignored = {tuple(pair) for pair in check['ignore']}
            overlaps = [{**item, 'a': program_name(inverse, item['a']), 'b': program_name(inverse, item['b'])}
                        for item in found['overlaps']]
            overlaps = [item for item in overlaps if tuple(sorted((item['a'], item['b']))) not in ignored]
            close = [{**item, 'a': program_name(inverse, item['a']), 'b': program_name(inverse, item['b'])}
                     for item in found['too_close'] if check['min_clearance_mm'] > 0]
            close = [item for item in close if tuple(sorted((item['a'], item['b']))) not in ignored]
            item = {**check, 'overlaps': overlaps, 'too_close': close,
                    'passed': not overlaps and not close and not found['unknown']}
            if check.get('internal'):
                # R-05: the pairs of bodies inside the multibody components, under program names.
                inside = [{**entry, 'component': program_name(inverse, entry['component'])}
                          for entry in found.get('internal_overlaps') or []]
                near = [{**entry, 'component': program_name(inverse, entry['component'])}
                        for entry in found.get('internal_too_close') or []]
                item.update(internal_overlaps=inside, internal_too_close=near)
                item['passed'] = item['passed'] and not inside and not near
            if found['unknown']:
                item['unknown'] = [{**entry, 'a': inverse.get(entry['a'], entry['a']),
                                    'b': inverse.get(entry['b'], entry['b'])} for entry in found['unknown']]
            results.append(unmeasured_failure(item, unmeasured_of(unmeasured, inverse,
                                                                  {name for name in names if name not in excluded})))
        elif check['kind'] == 'clearance':
            component = lambda name: typed(typed(doc, 'IAssemblyDoc').GetComponentByName(names[name]), 'IComponent2')
            method = None
            if names.get(check['a']) in with_mesh or names.get(check['b']) in with_mesh:
                # H-08: a component imported as graphics is measured by its mesh.
                from .mesh_pairs import component_item, pair_evidence
                sides = [component_item(component(name), name, with_mesh.get(names[name]))
                         for name in (check['a'], check['b'])]
                volume, distance, points, errors = 0., None, None, []
                if all(side is not None for side in sides):
                    evidence = pair_evidence(sides[0], sides[1], check.get('min_mm') or 0.)
                    volume = float(evidence.get('intersection_volume_mm3') or 0.) \
                        if evidence['relation'] == 'OVERLAP' else 0.
                    distance = None if evidence['relation'] == 'UNKNOWN' else evidence.get('clearance_mm')
                    errors = [item.get('code') for item in evidence['errors']]
                method = 'mesh'
            else:
                volume, distance, points, errors = _pair_evidence(doc, _placed_copies(component(check['a'])),
                                                                  _placed_copies(component(check['b'])), 0.)
            value = 0. if volume > 0 else distance
            passed = (value is not None and volume == 0 and
                      (check.get('min_mm') is None or value + 1e-3 >= check['min_mm']) and
                      (check.get('max_mm') is None or value - 1e-3 <= check['max_mm']))
            item = {**check, 'clearance_mm': None if value is None else round(value, 6),
                    'overlap_mm3': round(volume, 6), 'passed': passed, **({'method': method} if method else {})}
            if value is None:
                # Nothing measured: never a pass (H-03). The components without bodies are named, or the errors of
                # the measurement when both had bodies.
                item.update(reason='UNMEASURED', **({'errors': [e for e in errors if e][:3]} if errors else {}))
                failing = unmeasured_of(unmeasured, inverse, {check['a'], check['b']})
                item['unmeasured'] = failing or [{'component': f"{check['a']}, {check['b']}",
                                                  'reason': 'measurement_failed'}]
            results.append(item)
        elif check['kind'] == 'motion':
            item = check_answer(check, native_motion(automation, doc, program, names, check, deadline=deadline,
                                                     meshes=meshes))
            if item.get('passed') is None:
                # The sweep could not run (no bodies, no axis): not a pass (H-03).
                item['passed'] = False
            static = {name for name in names if name not in excluded}
            results.append(unmeasured_failure(item, unmeasured_of(unmeasured, inverse, static)))
        elif check['kind'] == 'mass':
            mass = typed(com_get(com_get(doc, 'Extension'), 'CreateMassProperty2'), 'IMassProperty2')
            kg = float(com_get(mass, 'Mass'))
            results.append({**check, 'mass_kg': round(kg, 6), 'volume_mm3': round(float(com_get(mass, 'Volume')) * 1e9, 3),
                            'center_mm': [round(float(v) * 1000., 4) for v in list(com_get(mass, 'CenterOfMass'))],
                            'passed': check.get('max_kg') is None or kg <= check['max_kg'] + 1e-12})
    return results


BASELINE_MM = 1e-4            # clearances and margins that moved less than this are unchanged
BASELINE_MM3 = 1e-3
BASELINE_KG = 1e-6


def _check_key(check, seen):
    kind = check.get('kind')
    if kind == 'clearance':
        return f"clearance {check.get('a')}-{check.get('b')}"
    if kind == 'motion':
        return f"motion {check.get('joint')}"
    seen[kind] = seen.get(kind, 0) + 1
    return kind if seen[kind] == 1 else f'{kind} {seen[kind]}'


def _pairs(items, value):
    return {tuple(sorted((item['a'], item['b']))): item.get(value) for item in items or []
            if item.get('a') is not None and item.get('b') is not None}


def _moved(before, after, tolerance):
    if before is None or after is None:
        return before is not after
    return abs(float(before) - float(after)) > tolerance


def compare_checks(before, after):
    """N3 of the competitive review (a baseline): what the checks of this run changed against the last run, so an
    edit names new interference and changed clearances instead of every number again. {changed [{check, passed
    [before, after], clearance_mm, overlap_mm3, new_overlaps, gone_overlaps, mass_kg, margin_mm, first_contact, ...}],
    unchanged, new_checks, dropped_checks}; None without results of the last run."""
    if not before:
        return None
    seen_before, seen_after = {}, {}
    old = {_check_key(check, seen_before): check for check in before}
    new = {_check_key(check, seen_after): check for check in after or []}
    changed, unchanged = [], 0
    for key, check in new.items():
        if key not in old:
            continue
        previous, entry = old[key], {'check': key}
        if previous.get('passed') != check.get('passed'):
            entry['passed'] = [previous.get('passed'), check.get('passed')]
        kind = check.get('kind')
        if kind == 'clearance':
            for field, tolerance in (('clearance_mm', BASELINE_MM), ('overlap_mm3', BASELINE_MM3)):
                if _moved(previous.get(field), check.get(field), tolerance):
                    entry[field] = [previous.get(field), check.get(field)]
        elif kind == 'no_interference':
            for field, value, tolerance in (('overlaps', 'volume_mm3', BASELINE_MM3),
                                            ('too_close', 'clearance_mm', BASELINE_MM)):
                was, now = _pairs(previous.get(field), value), _pairs(check.get(field), value)
                label = 'overlaps' if field == 'overlaps' else 'too_close'
                added = [{'a': a, 'b': b, value: now[(a, b)]} for a, b in now if (a, b) not in was]
                gone = [{'a': a, 'b': b, value: was[(a, b)]} for a, b in was if (a, b) not in now]
                moved = [{'a': a, 'b': b, value: [was[(a, b)], now[(a, b)]]} for a, b in now
                         if (a, b) in was and _moved(was[(a, b)], now[(a, b)], tolerance)]
                for name, items in ((f'new_{label}', added), (f'gone_{label}', gone), (f'{label}_changed', moved)):
                    if items:
                        entry[name] = items[:32]
        elif kind == 'mass':
            if _moved(previous.get('mass_kg'), check.get('mass_kg'), BASELINE_KG):
                entry['mass_kg'] = [previous.get('mass_kg'), check.get('mass_kg')]
        elif kind == 'motion':
            if _moved(previous.get('margin_mm'), check.get('margin_mm'), BASELINE_MM):
                entry['margin_mm'] = [previous.get('margin_mm'), check.get('margin_mm')]
            was = (previous.get('first_contact') or {}).get('position')
            now = (check.get('first_contact') or {}).get('position')
            if _moved(was, now, 1e-3):
                entry['first_contact'] = [was, now]
        if len(entry) > 1:
            changed.append(entry)
        else:
            unchanged += 1
    return {'changed': changed, 'unchanged': unchanged,
            **({'new_checks': [key for key in new if key not in old]} if any(key not in old for key in new) else {}),
            **({'dropped_checks': [key for key in old if key not in new]} if any(key not in new for key in old)
               else {})}


def joint_away(program, joint, names, moving):
    """[{component, moved_mm, angle_deg}] of the moving components of a joint farther than 0.01 mm or 0.01 degree from
    the start pose (at, rotate) of the program (H-11)."""
    from .assembly_reading import transform_array
    from .assembly_transforms import difference
    by_name = {item['name']: item for item in program.get('components') or []}
    away = []
    for name, item in zip(joint['moving'], moving):
        start = (by_name.get(name) or {}).get('matrix')
        if item is None or not start:
            continue
        try:
            change = difference(start, transform_array(item))
        except Exception:
            continue
        if change['moved_mm'] > .01 or change['turned_deg'] > .01:
            away.append({'component': name, 'moved_mm': round(change['moved_mm'], 4),
                         'angle_deg': round(change['turned_deg'], 4)})
    return away


def joint_offset(start, current, kind, direction):
    """Where a moving component stands on its joint, from the start pose of the program: the signed turn about direction
    (degrees) or the travel along it (mm) from the placement start (ArrayData) to current."""
    import numpy as np
    a, b = np.asarray(start, float), np.asarray(current, float)
    d = np.asarray(direction, float) / np.linalg.norm(direction)
    if kind == 'slide':
        return float(np.dot(b[9:12] - a[9:12], d) * 1000.)
    first, second = a[:9].reshape(3, 3).T, b[:9].reshape(3, 3).T      # columns: the images of the part axes
    relative = second @ first.T
    sine = .5 * np.dot([relative[2, 1] - relative[1, 2], relative[0, 2] - relative[2, 0],
                        relative[1, 0] - relative[0, 1]], d)
    cosine = (np.trace(relative) - 1.) / 2.
    return float(np.degrees(np.arctan2(sine, cosine)))


def native_motion(automation, doc, program, names, check, deadline=None, meshes=None):
    """A motion check on the built assembly (assembly_motion.native_sweep): the joint axis read from the built
    components, the moving components swept against the others, names answered as the program's."""
    from .assembly_mates import entity_geometry
    from .assembly_motion import native_sweep
    from .build_assembly import find_component
    from .com_utils import com_get
    from .motion_rules import MotionError, unit
    joint = next(item for item in program.get('joints') or [] if item['name'] == check['joint'])
    inverse = {value: key for key, value in names.items()}
    try:
        if 'entity' in joint:
            side = joint['entity']
            item = find_component(doc, names[side['component']])
            feature = side['name'] + '_Axis' if side['entity'] == 'port' else side['name']
            line = None if item is None else entity_geometry(item, 'axis', feature)
            if line is None:
                raise MotionError('ENTITY_NOT_FOUND', f"{side['component']} has no {side['entity']} {side['name']!r}")
            point, direction = line['point'], unit(line['direction'])
        else:
            point, direction = joint['point'], unit(joint['direction'])
        moving = [find_component(doc, names[name]) for name in joint['moving']]
        # The positions are turns from the pose the moving components are
        # in; one that stands away from the start pose of the program is named (JOINT_NOT_AT_START).
        away = joint_away(program, joint, names, moving)
        # H-11: position 0 is the start pose of the program; a component standing elsewhere on its joint starts the
        # sweep from where it stands (start_position).
        start_position = 0.
        start = next((item.get('matrix') for item in program.get('components') or []
                      if item['name'] == joint['moving'][0]), None)
        if start and moving and moving[0] is not None:
            from .assembly_reading import transform_array
            start_position = joint_offset(start, transform_array(moving[0]), joint['kind'], direction)
        static = None
        excluded = {names[name] for name in check.get('exclude') or () if name in names}
        if excluded:
            # H-03: components the check excludes are not swept against.
            from .assembly_reading import components as tree_components
            skip = excluded | {names[name] for name in joint['moving']}
            static = [item for item in tree_components(automation, doc)
                      if str(com_get(item, 'Name2', default='') or '') not in skip]
        # H-07: progress per position, the budget of the checks, and no sweep from a pose that already overlaps.
        found = native_sweep(automation, doc, moving, point, direction, joint['kind'], check['positions'],
                             check['min_clearance_mm'], [tuple(names.get(name, name) for name in pair)
                                                         for pair in check['ignore']], static=static,
                             deadline=deadline, label=check_label(check), start_check=True, meshes=meshes,
                             start_position=start_position)
    except MotionError as exc:
        # H-03: a sweep that could not run is not a pass.
        return {'passed': False, 'reason': exc.code, 'message': str(exc)}
    if away:
        found['joint_not_at_start'] = away
        found['start_angle_measured' if joint['kind'] == 'turn' else 'start_travel_measured'] = round(start_position, 4)
        found['warning'] = {'code': 'JOINT_NOT_AT_START', 'message': (
            f"the moving components stand {start_position:.2f} {'degrees' if joint['kind'] == 'turn' else 'mm'} "
            'from the start pose of the program; the positions are counted from the start pose (0)')}
    rename = lambda pairs: [{**pair, 'a': inverse.get(pair['a'], pair['a']), 'b': inverse.get(pair['b'], pair['b'])}
                            for pair in pairs]
    found.pop('positions', None)            # the program answers the summary (motion_rules.check_answer)
    # H-03: native_checks names what the sweep could not measure under program names (unmeasured).
    found.pop('unmeasured_components', None)
    if found.get('first_contact'):
        found['first_contact']['pairs'] = rename(found['first_contact']['pairs'])
    if found.get('closest') and 'a' in found['closest']:
        found['closest'] = rename([found['closest']])[0]
    if found.get('contacts'):
        found['contacts']['pairs'] = rename(found['contacts']['pairs'])
    found['moving'] = [inverse.get(name, name) for name in found['moving']]
    found['static'] = [inverse.get(name, name) for name in found['static']]
    if found.get('mesh_components'):
        found['mesh_components'] = [program_name(inverse, name) for name in found['mesh_components']]
    return found


def sidecar(path):
    return Path(path).with_suffix('.shape.json')


def read_assembly_record(path):
    file = sidecar(path)
    if not file.is_file():
        return None
    record = json.loads(file.read_text(encoding='utf-8'))
    return record if record.get('schema') == SCHEMA else None


def write_assembly_record(path, record):
    file = sidecar(path)
    temporary = file.with_suffix('.tmp')
    temporary.write_text(json.dumps(record, indent=1, ensure_ascii=False), encoding='utf-8')
    os.replace(temporary, file)


def history_folder(path):
    return Path(path).parent / '.solidworks-mcp-history' / Path(path).stem


def keep_history(path):
    """Copy the saved assembly and its record before an edit; the last HISTORY_DEPTH are kept."""
    folder = history_folder(path)
    folder.mkdir(parents=True, exist_ok=True)
    entries = sorted(folder.glob('*.SLDASM'))
    sequence = int(entries[-1].stem.split('-')[0]) + 1 if entries else 1
    entry = folder / f'{sequence:08d}-{uuid.uuid4().hex[:8]}.SLDASM'
    shutil.copyfile(path, entry)
    if sidecar(path).is_file():
        shutil.copyfile(sidecar(path), entry.with_suffix('.shape.json'))
    for old in sorted(folder.glob('*.SLDASM'))[:-HISTORY_DEPTH]:
        # AS6: an entry also holds the part files its edit rebuilt (<entry>.parts, <entry>.parts.json).
        for stale in (old, old.with_suffix('.shape.json'), old.with_suffix('.parts.json')):
            try:
                stale.unlink()
            except OSError:
                pass
        shutil.rmtree(str(old) + '.parts', ignore_errors=True)
    return entry


def part_state(path):
    """{exists, program_hash} of the output file of a part program: the hash of the shape program and values the
    file was built with (its .shape.json), None for a file without one."""
    file = Path(path)
    if not file.is_file():
        return {'exists': False, 'program_hash': None}
    try:
        record = json.loads(file.with_suffix('.shape.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {'exists': True, 'program_hash': None}
    if not isinstance(record, dict) or record.get('schema') == SCHEMA:
        return {'exists': True, 'program_hash': None}
    return {'exists': True, 'program_hash': (record.get('program') or {}).get('program_hash'),
            'revision': record.get('revision')}


def part_actions(program, old=None, mode='create'):
    """What create or edit does with every part program (AS6), from the files beside the parts (no SolidWorks):
    [{component, file, path, action, parameters, program_hash, changed_outside?}]. action: build (no file yet),
    reuse or keep (the file holds this program and these values), rebuild (edit: the program text or its parameters
    changed since the last build) or conflict (the file holds another program or none: create refuses it).
    changed_outside: the file was changed since this assembly last built it (an edit of the part's own program)."""
    previous = {os.path.normcase(part['path']): part for part in (old or {}).get('parts') or [] if part.get('path')}
    found = []
    for part in program.get('parts') or []:
        wanted = part_program_hash(part)
        part['program_hash'] = wanted
        state = part_state(part['path'])
        before = previous.get(os.path.normcase(part['path']))
        if not state['exists']:
            action = 'build'
        elif state['program_hash'] is None:
            action = 'conflict'
        elif state['program_hash'] == wanted:
            action = 'reuse' if mode == 'create' else 'keep'
        elif mode == 'create' or before is None:
            action = 'conflict'
        else:
            changed = before.get('sha256') != part['sha256'] or before.get('parameters') != part['parameters']
            action = 'rebuild' if changed else 'keep'
        entry = {'component': part['component'], 'file': os.path.basename(part['path']), 'path': part['path'],
                 'action': action, 'parameters': part['parameters'], 'program_hash': wanted}
        if before is not None and before.get('program_hash') and state['program_hash'] and \
                state['program_hash'] != before['program_hash']:
            entry['changed_outside'] = True
        found.append(entry)
    return found


def moved_mesh_warnings(old, new, plan):
    """Components drawn by a mesh (a bought part: asm.part mesh=, the <part>.mesh.stl of import_file, the kept
    tessellation of a part without a program) that this edit moves while no check measures them. The module of a printer
    accessory moved over the beam of its bracket and its 4-pin plug hit it on the printer: the module was a mesh left
    out of every check, and nothing said so.

    A component is measured by a no_interference it is not excluded from, by a clearance that names it and by the
    motion of a joint that moves it (a motion check measures only what turns or slides against the rest)."""
    from .assembly_transforms import difference
    moved = [name for name in plan.get('move') or []]
    if not moved:
        return []
    after = {item['name']: item for item in new['components']}
    before = {item['name']: item for item in old['components']}
    covered = set()
    for check in new.get('checks') or []:
        if check['kind'] == 'no_interference':
            covered |= set(after) - set(check.get('exclude') or ())
        elif check['kind'] == 'clearance':
            covered |= {check.get('a'), check.get('b')}
        elif check['kind'] == 'motion':
            covered |= set(((new.get('joints') or {}).get(check.get('joint')) or {}).get('moving') or ())
    warnings = []
    for name in moved:
        if name in covered or name not in after or name not in before:
            continue
        found = draft_of(new, after[name])
        if not found or not found.get('mesh'):
            continue
        change = difference(before[name]['matrix'], after[name]['matrix'])
        warnings.append({'code': 'MESH_COMPONENT_UNCHECKED', 'component': name, 'mesh': str(found['mesh']),
                         'moved_mm': round(change['moved_mm'], 3), 'turned_deg': round(change['turned_deg'], 3),
                         'message': f"{name} is drawn by a mesh (a bought part) and this edit moves it "
                                    f"{change['moved_mm']:.3g} mm" +
                                    (f" and {change['turned_deg']:.3g} degrees" if change['turned_deg'] > 1e-3 else '') +
                                    ', but no check measures it: its pairs with the parts around it are not checked. '
                                    'Leave it in asm.check.no_interference() or add asm.check.clearance(it, part, '
                                    'min=...) for the parts it comes near; model its plugs, cables and buttons as '
                                    'solids (they are not in a mesh of the outer shell).'})
    return warnings


def plan_edit(old, new, actions=None):
    """The native actions that turn the recorded program old into new: components to remove, add, move, fix or
    release (a component whose file changed is removed and added); with mates on either side also mates_remove
    (gone, changed or tied to a component removed, added again or moved) and mates_add. AS6: with part programs on either
    side parts_build and parts_rebuild (from actions, see part_actions, or else from the program texts and
    parameters), and parameters {name: [before, after]} for the assembly parameters that changed."""
    from .assembly_transforms import same_placement
    before = {item['name']: item for item in old['components']}
    after = {item['name']: item for item in new['components']}
    plan = {'remove': [], 'add': [], 'move': [], 'fix': [], 'release': []}
    old_parameters, new_parameters = old.get('parameters') or {}, new.get('parameters') or {}
    if old_parameters or new_parameters:
        value = lambda found, name: (found.get(name) or {}).get('value')
        names = list(old_parameters) + [key for key in new_parameters if key not in old_parameters]
        plan['parameters'] = {name: [value(old_parameters, name), value(new_parameters, name)] for name in names
                              if value(old_parameters, name) != value(new_parameters, name)}
    old_parts = {os.path.normcase(part['path']): part for part in old.get('parts') or [] if part.get('path')}
    new_parts = {os.path.normcase(part['path']): part for part in new.get('parts') or [] if part.get('path')}
    if old_parts or new_parts:
        if actions is None:
            plan['parts_build'] = [part['component'] for key, part in new_parts.items() if key not in old_parts]
            plan['parts_rebuild'] = [part['component'] for key, part in new_parts.items() if key in old_parts and (
                old_parts[key].get('sha256') != part.get('sha256') or
                old_parts[key].get('parameters') != part.get('parameters'))]
        else:
            plan['parts_build'] = [item['component'] for item in actions if item['action'] == 'build']
            plan['parts_rebuild'] = [item['component'] for item in actions if item['action'] == 'rebuild']
    for name, item in before.items():
        if name not in after or os.path.normcase(after[name]['path']) != os.path.normcase(item['path']):
            plan['remove'].append(name)
    for name, item in after.items():
        if name not in before or name in plan['remove']:
            plan['add'].append(name)
            continue
        if not same_placement(before[name]['matrix'], item['matrix']):
            plan['move'].append(name)
        if before[name]['fixed'] != item['fixed']:
            plan['fix' if item['fixed'] else 'release'].append(name)
    old_ports = {port['name']: port for port in old.get('ports') or []}
    new_ports = {port['name']: port for port in new.get('ports') or []}
    if old_ports or new_ports:
        plan['ports_remove'] = [name for name, port in old_ports.items()
                                if name not in new_ports or new_ports[name] != port]
        plan['ports_add'] = [name for name in new_ports if name not in old_ports or name in plan['ports_remove']]
    old_mates = {mate['name']: mate for mate in old.get('mates') or []}
    new_mates = {mate['name']: mate for mate in new.get('mates') or []}
    if old_mates or new_mates:
        # The mates of a moved component are made again after the move.
        # A lock kept from before held the old relative pose: the solver put the component back and applied the shift
        # a second time, in the turned axes of its partner (the AMS 18 mm into the printer).
        changed = set(plan['remove']) | set(plan['add']) | set(plan['move'])
        touches = lambda mate: any(side in mate and mate[side]['component'] in changed for side in ('a', 'a2', 'b', 'b2'))
        plan['mates_remove'] = [name for name, mate in old_mates.items()
                                if name not in new_mates or new_mates[name] != mate or touches(mate)]
        plan['mates_add'] = [name for name in new_mates if name not in old_mates or name in plan['mates_remove']]
    return plan


def program_hash(program):
    content = [{key: item[key] for key in ('name', 'path', 'matrix', 'fixed')} for item in program['components']]
    hashed = [content, program['checks']] + ([program['mates']] if program.get('mates') else []) + \
        [program[key] for key in ('ports', 'joints') if program.get(key)]
    if program.get('parts'):
        # AS6: what every part program builds (its text and values), so a changed part changes the program.
        hashed.append([{key: part.get(key) for key in ('path', 'sha256', 'parameters')} for part in program['parts']])
    if program.get('parameters'):
        hashed.append({name: item['value'] for name, item in program['parameters'].items()})
    return hashlib.sha256(json.dumps(hashed, sort_keys=True).encode()).hexdigest()
