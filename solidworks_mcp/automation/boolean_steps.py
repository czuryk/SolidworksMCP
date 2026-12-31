"""Booleans SolidWorks does not make with one Combine feature, and the pair of bodies a refused one fails at.

One Combine takes all selected bodies at once, which three programs the draft accepts
do not survive: an intersection with an input of several bodies keeps what ALL of them share (nothing), a union of
separate pieces is refused whole, a difference takes one target only. They are built in steps here: intersections one
body at a time with copies of the other input (Move/Copy Body that moves nothing), one union per connected group, one
cut per target. A Combine that is refused is taken apart on temporary copies: the error names the first two bodies it
fails at and where (failing_pair, at_mm), and a cut whose tools pass one by one on the copies is made one by one.
"""

from __future__ import annotations

from ..shape_program import ProgramError
from .boolean_order import bounds, overlaps, union_copy
from .com_utils import com_get, create_select_data, is_rpc_disconnect, resolve_solidworks_constant, typed

CODES = {'union': 'SWBODYADD', 'difference': 'SWBODYCUT', 'intersection': 'SWBODYINTERSECT'}
MIN_VOLUME_MM3 = 1e-6
MAX_PROBES = 512


def needs_steps(operation, groups, expected, targets=1):
    """Whether this Boolean takes more than one Combine: groups are the bodies of each input."""
    if operation == 'intersection':
        return any(len(group) > 1 for group in groups)
    if operation == 'difference':
        return sum(len(group) for group in groups[:targets]) > 1
    return expected > 1


def operate(kind, a, b):
    """(bodies, error) of a Boolean on temporary copies of two bodies."""
    first, second = typed(a, 'IBody2').Copy2(False), typed(b, 'IBody2').Copy2(False)
    if first is None or second is None:
        raise ProgramError('BODY_COPY_FAILED', 'Cannot copy the inputs of a Boolean')
    answer = typed(first, 'IBody2').Operations2(resolve_solidworks_constant(CODES[kind]), second, 0)
    if not isinstance(answer, tuple) or len(answer) != 2:
        raise ProgramError('BODY_BOOLEAN_UNKNOWN', 'Unexpected result of a temporary Boolean')
    return list(answer[0] or []), int(answer[1] or 0)


def volume_mm3(body):
    return abs(float(list(com_get(typed(body, 'IBody2'), 'GetMassProperties', 1.))[3])) * 1e9


def place(body):
    """The six numbers of the box of a body, in mm: what tells a body that did not move from the others."""
    return [value * 1000. for value in bounds(body)]


def in_order(places, made):
    """The names of made ({name: place}) in the order of the places they are at."""
    left, result = dict(made), []
    for wanted in places:
        if not left:
            break
        name = min(sorted(left), key=lambda key: sum(abs(a - b) for a, b in zip(left[key], wanted)))
        result.append(name)
        del left[name]
    return result + sorted(left)


def meeting_place(a, b):
    """The middle of what the boxes of two bodies share, in mm."""
    first, second = bounds(a), bounds(b)
    return [round((max(first[i], second[i]) + min(first[i + 3], second[i + 3])) * 500., 3) for i in range(3)]


class Steps:
    """Native features of one Boolean component: the last one carries its name, the others name_Step1, ..."""

    def __init__(self, compiler, spec):
        self.c, self.name = compiler, spec['id']
        self.features = []

    def body(self, name):
        body = self.c.a._find_body(self.c.doc, name)
        self.c.require(body is not None, 'Boolean input body is missing: ' + name)
        return body

    def _select(self, names, marks):
        self.c.doc.ClearSelection2(True)
        for index, (name, mark) in enumerate(zip(names, marks)):
            self.c.require(bool(typed(self.body(name), 'IBody2').Select2(
                index > 0, create_select_data(self.c.doc, mark))), 'Cannot select Boolean input body')

    def _made(self, feature, before, used):
        """Names of the bodies a feature left in place of the used ones."""
        self.features.append(f'{self.name}_Step{len(self.features) + 1}')
        feature.Name = self.features[-1]
        untouched = before - set(used)
        names = self.c.body_names()
        self.c.require(untouched <= names, 'Boolean modified a body outside the explicit scope')
        result = []
        for body in self.c.bodies():
            if str(com_get(body, 'Name')) in untouched:
                continue
            # A name of its own at once: the next feature would give its result the name of this one.
            body.Name = f'{self.features[-1]}_{len(result) + 1}'
            result.append(str(com_get(body, 'Name')))
        return result

    def manager(self):
        return typed(self.c.doc.FeatureManager, 'IFeatureManager')

    def copies(self, name, count):
        """Names of count copies of a body, exactly on it; the body itself stays."""
        if count < 1:
            return []
        before = self.c.body_names()
        self._select([name], [1])
        feature = self.manager().InsertMoveCopyBody2(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, True, count)
        self.c.require(feature is not None, 'Cannot copy a Boolean input: ' + name, 'NATIVE_BOOLEAN_FAILED')
        made = self._made(feature, before, set())
        self.c.require(len(made) == count, f'Expected {count} copies of {name}, found {len(made)}')
        return made

    def stay(self, names):
        """A feature that owns bodies the Boolean leaves as they are (a union none of whose inputs touch): their new
        names, in the order of names."""
        before = self.c.body_names()
        places = [place(self.body(name)) for name in names]
        self._select(names, [1] * len(names))
        feature = self.manager().InsertMoveCopyBody2(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, False, 1)
        self.c.require(feature is not None, 'Cannot keep separate bodies as one component', 'NATIVE_BOOLEAN_FAILED')
        made = self._made(feature, before, set(names))
        # SolidWorks lists them in an order of its own that changes from build to build.
        return in_order(places, {name: place(self.body(name)) for name in made})

    def delete(self, names):
        before = self.c.body_names()
        self._select(names, [0] * len(names))
        feature = self.manager().InsertDeleteBody2(False)
        self.c.require(feature is not None, 'Cannot remove an input the intersection does not reach',
                       'NATIVE_BOOLEAN_FAILED')
        self._made(feature, before, set(names))

    def combine(self, operation, names):
        """One Combine feature: the names of the bodies it leaves, None when SolidWorks refuses it."""
        before = self.c.body_names()
        self._select(names, [1 if operation == 'difference' and index == 0 else 2 for index in range(len(names))])
        feature = self.manager().InsertCombineFeature(resolve_solidworks_constant(CODES[operation]), None, None)
        return None if feature is None else self._made(feature, before, set(names))

    def finish(self):
        """Give the last feature the name of the component; the others become its own features."""
        from .shape_parametric import persist
        doc = self.c.doc
        self.c.a._find_feature(doc, self.features[-1]).Name = self.name
        for name in self.features[:-1]:
            self.c.feature_refs[name] = persist(doc, self.c.a._find_feature(doc, name))


def cut_targets(steps, targets, cutters):
    """Cut every target by the cutters near it; a cutter near several is copied first."""
    boxes = {name: bounds(steps.body(name)) for name in [*targets, *cutters]}
    by_target = {name: [] for name in targets}
    for cutter in cutters:
        near = [name for name in targets if overlaps(boxes[name], boxes[cutter])] or [targets[0]]
        for target, tool in zip(near, [cutter] + steps.copies(cutter, len(near) - 1)):
            by_target[target].append(tool)
    result = []
    for target in targets:
        if not by_target[target]:
            result.append(target)
            continue
        made = steps.combine('difference', [target] + by_target[target])
        if made is None:
            raise refused(steps, 'difference', [target] + by_target[target])
        result.extend(made)
    return result


def intersect_groups(steps, groups):
    """What every input shares, body by body: the pieces of the first input against those of the next one."""
    current = list(groups[0])
    for group in groups[1:]:
        boxes = {name: bounds(steps.body(name)) for name in [*current, *group]}
        pairs = []
        for a in current:
            for b in group:
                if overlaps(boxes[a], boxes[b]):
                    bodies, error = operate('intersection', steps.body(a), steps.body(b))
                    if not error and any(volume_mm3(body) > MIN_VOLUME_MM3 for body in bodies):
                        pairs.append((a, b))
        steps.c.require(bool(pairs), 'The inputs of the intersection share no volume', 'NATIVE_BOOLEAN_EMPTY')
        # A body in several pairs is needed several times: copies stand in for the later ones.
        stock = {name: [name] + steps.copies(name, sum(name in pair for pair in pairs) - 1)
                 for name in [*current, *group] if any(name in pair for pair in pairs)}
        unused = [name for name in [*current, *group] if name not in stock]
        left = []
        for a, b in pairs:
            names = [stock[a].pop(0), stock[b].pop(0)]
            made = steps.combine('intersection', names)
            if made is None:
                raise refused(steps, 'intersection', names)
            left.extend(made)
        if unused:
            steps.delete(unused)
        current = left
    return current


def connected_groups(bodies):
    """The bodies ({name: IBody2}) as lists that can be united into one solid each, in an order that works."""
    boxes = {name: bounds(body) for name, body in bodies.items()}
    pending, groups, probes = sorted(bodies), [], 0
    while pending:
        first = pending.pop(0)
        aggregate, group = typed(bodies[first], 'IBody2').Copy2(False), [first]
        advanced = True
        while advanced:
            advanced = False
            box = bounds(aggregate)
            for name in [name for name in pending if overlaps(box, boxes[name])]:
                probes += 1
                if probes > MAX_PROBES:
                    raise ProgramError('UNION_PROBE_BUDGET_EXCEEDED', 'Too many inputs to find the pieces of the union',
                                       max_probes=MAX_PROBES)
                try:
                    merged, _ = union_copy(aggregate, bodies[name])
                except ProgramError:
                    merged = None
                if merged is not None:
                    aggregate, advanced = merged, True
                    group.append(name)
                    pending.remove(name)
                    break
        groups.append(group)
    return groups


def unite_groups(steps, names, expected):
    groups = connected_groups({name: steps.body(name) for name in names})
    if len(groups) != expected:
        raise ProgramError('NATIVE_BOOLEAN_DISCONNECTED', f'The inputs of the union make {len(groups)} separate '
                           f'solids, expected_bodies is {expected}', component=steps.name, stage=steps.c.stage,
                           connectivity='DISCONNECTED', disconnected_groups=[sorted(group) for group in groups][:16],
                           expected_bodies=expected)
    result = []
    for group in groups:
        made = steps.combine('union', group) if len(group) > 1 else group
        if made is None:
            raise refused(steps, 'union', group)
        result.extend(made)
    return result if steps.features else steps.stay(result)


def failing_cut(body, target, cutters):
    """The first cutter a cut of temporary copies fails at: {'failing_pair', 'at_mm', 'native_error'}, or None when
    every cutter passes one after the other. body(name) answers the document body."""
    pieces, done, original = [body(target)], [], body(target)
    for cutter in cutters:
        tool = body(cutter)
        kept, failure = [], None
        for piece in pieces:
            if not overlaps(bounds(piece), bounds(tool)):
                kept.append(piece)
                continue
            result, error = operate('difference', piece, tool)
            if error:
                failure = error
                break
            kept.extend(result)
        if failure is not None:
            for earlier in reversed(done):
                other = body(earlier)
                if not overlaps(bounds(other), bounds(tool)):
                    continue
                first, error = operate('difference', original, other)
                if not error and any(operate('difference', piece, tool)[1] for piece in first):
                    return {'failing_pair': [earlier, cutter], 'at_mm': meeting_place(other, tool),
                            'native_error': failure}
            return {'failing_pair': [target, cutter], 'at_mm': meeting_place(original, tool), 'native_error': failure}
        pieces = kept
        done.append(cutter)
    return None


def failing_union(body, names):
    """The two inputs a union of temporary copies fails at, or None."""
    groups = connected_groups({name: body(name) for name in names})
    if len(groups) < 2:
        return None
    best = None
    for name in groups[1][:32]:
        for other in groups[0][:64]:
            a, b = bounds(body(name)), bounds(body(other))
            gap = max(max(a[i] - b[i + 3], b[i] - a[i + 3]) for i in range(3)) * 1000.
            if best is None or gap < best[0]:
                best = (gap, other, name)
    gap, other, name = best
    return {'failing_pair': [other, name], 'at_mm': meeting_place(body(other), body(name)),
            'box_gap_mm': round(max(gap, 0.), 4), 'pieces': len(groups)}


def named(compiler, finding):
    """The finding with component names in place of body names."""
    owner = {body: name for name, item in compiler.components.items() for body in item.get('bodies') or []}
    if finding:
        bodies = finding['failing_pair']
        components = [owner.get(body, body) for body in bodies]
        finding = {**finding, 'failing_pair': components, **({'failing_bodies': bodies} if bodies != components else {})}
    return finding


def diagnose(compiler, operation, names):
    """Where a refused Boolean fails, tried out on temporary copies; {} when it cannot be told."""
    def body(name):
        return compiler.a._find_body(compiler.doc, name)
    try:
        if operation == 'difference':
            finding = failing_cut(body, names[0], names[1:])
            return named(compiler, finding) or {'one_by_one': True}
        if operation == 'union':
            return named(compiler, failing_union(body, names)) or {}
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        return {'diagnosis_error': str(exc)[:200]}
    return {}


def refusal_text(finding):
    if not finding.get('failing_pair'):
        return 'Native Boolean failed; inspect input order and connectivity evidence'
    first, second = finding['failing_pair']
    place = ', '.join(f'{value:g}' for value in finding['at_mm'])
    return (f'Native Boolean failed at {first} and {second} near ({place}): they touch only along an edge, in a plane or '
            'at a point there, or leave a wall of no thickness; overlap them by 0.05 mm or move them 0.05 mm apart')


def refused(steps, operation, names):
    finding = diagnose(steps.c, operation, names)
    return ProgramError('NATIVE_BOOLEAN_FAILED', refusal_text(finding), component=steps.name, stage=steps.c.stage,
                        operation=operation, input_order=list(names), **finding)


def in_steps(compiler, spec, groups, targets=1):
    """Build a Boolean of several features: (body names, diagnostics)."""
    steps, operation = Steps(compiler, spec), spec['operation']
    if operation == 'intersection':
        result = intersect_groups(steps, groups)
    elif operation == 'difference':
        bodies = [name for group in groups[:targets] for name in group]
        result = cut_targets(steps, bodies, [name for group in groups[targets:] for name in group])
    else:
        result = unite_groups(steps, [name for group in groups for name in group], spec['expected_bodies'])
    steps.finish()
    return result, {'strategy': 'in_steps', 'step_features': len(steps.features)}


def one_by_one(compiler, spec, names):
    """A cut refused as one feature whose cutters pass one after the other on copies."""
    steps, pieces = Steps(compiler, spec), [names[0]]
    for cutter in names[1:]:
        pieces = cut_targets(steps, pieces, [cutter])
    steps.finish()
    return pieces, {'strategy': 'one_by_one', 'step_features': len(steps.features)}
