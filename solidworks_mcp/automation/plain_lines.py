"""Plain lines in the sketches of a part: drawn, compared with the record and moved in place (6.46.0rc68). Which outlines
are drawn that way, and why, is in solidworks_mcp/plain_outlines.py."""

from __future__ import annotations

import logging
import math

from ..plain_outlines import SAME_MM, side
from ..shape_program import ProgramError

logger = logging.getLogger(__name__)

MOVED_MM = 1e-5             # a corner of the part this far from the record was moved by hand
VALUES_PER_LINE = 12        # ISketch.GetLines2: colour, style, width, layer, ... and the two ends from the sixth on


def draw(c, shape):
    """The lines of an outline in the open sketch, in the order of its sides."""
    from .shape_freeform import _entities_off
    sm = c.doc.SketchManager
    at = [tuple(value * .001 for value in corner) for corner in shape.corners]
    restore = _entities_off(c)
    try:
        for start, end in shape.sides:
            c.require(sm.CreateLine(*at[start], *at[end]) is not None, 'SolidWorks refused a side of the outline')
    finally:
        restore()


def _open_sketch(doc):
    from .com_utils import com_get, typed
    sketch = com_get(doc.SketchManager, 'ActiveSketch')
    return typed(sketch, 'ISketch') or sketch


def fix_points(doc):
    """Fix every point of the open sketch; how many were fixed. The geometry is right without it, so a refusal is
    logged only."""
    from .com_utils import com_get, create_select_data, is_rpc_disconnect, typed
    from .native_stl import dispatch_array
    points = list(com_get(_open_sketch(doc), 'GetSketchPoints2') or [])
    try:
        doc.ClearSelection2(True)
        extension = typed(doc.Extension, 'IModelDocExtension') or doc.Extension
        chosen = int(extension.MultiSelect2(dispatch_array(points), False, create_select_data(doc, 0)) or 0)
        if chosen != len(points):
            logger.info('%d of %d sketch points were selected: the outline is not fixed', chosen, len(points))
            return 0
        com_get(doc, 'SketchAddConstraints', 'sgFIXED')
        return chosen
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        logger.info('The outline is not fixed: %s', exc)
        return 0
    finally:
        doc.ClearSelection2(True)


def native_sides(sketch):
    """[(start, end)] in mm of the straight segments of a sketch, read with one call."""
    from .com_utils import com_get
    data = list(com_get(sketch, 'GetLines2', 0) or [])
    return [(tuple(value * 1000 for value in data[at + 6:at + 9]), tuple(value * 1000 for value in data[at + 9:at + 12]))
            for at in range(0, len(data) - VALUES_PER_LINE + 1, VALUES_PER_LINE)]


def _there(ends, found, hint):
    """Whether a side with these ends is among those found (hint: where it is expected)."""
    def matches(other):
        return any(math.dist(ends[0], a) <= MOVED_MM and math.dist(ends[1], b) <= MOVED_MM
                   for a, b in (other, other[::-1]))
    return hint < len(found) and matches(found[hint]) or any(matches(other) for other in found)


def changed(automation, doc, name, members):
    """Whether the sketch of recorded plain lines no longer holds them; ProgramError when the sketch is gone."""
    from .com_utils import com_get
    feature = automation._find_feature(doc, name)
    if feature is None:
        raise ProgramError('NATIVE_MAPPING_STALE', f'The sketch {name} is not in the part any more', sketch=name)
    found = native_sides(com_get(feature, 'GetSpecificFeature2'))
    return not all(_there(side(curve, curve['mode']), found, index) for index, curve in enumerate(members))


def move_corners(automation, doc, name, mode, moved):
    """Move the corners of an outline of plain lines inside its sketch; moved: [(corner now, corner planned)] in mm.

    A point of a closed sketch does not move (ISketchPoint.SetCoords answers True and changes nothing), a fixed one
    neither: the sketch is opened, its fixings go and come back."""
    from .com_utils import com_get, typed
    model = typed(doc, 'IModelDoc2') or doc
    feature = automation._find_feature(doc, name)
    model.ClearSelection2(True)
    if feature is None or not feature.Select2(False, 0):
        raise ProgramError('NATIVE_EDIT_FAILED', f'Cannot select the sketch {name}', sketch=name)
    model.EditSketch()
    sm = model.SketchManager
    sketch = com_get(sm, 'ActiveSketch')
    if sketch is None:
        raise ProgramError('NATIVE_EDIT_FAILED', f'SolidWorks did not open the sketch {name}', sketch=name)
    sketch = typed(sketch, 'ISketch') or sketch
    old_add = sm.AddToDB
    try:
        points = [typed(point, 'ISketchPoint') or point for point in com_get(sketch, 'GetSketchPoints2') or []]
        places = [tuple(float(com_get(point, axis)) * 1000 for axis in ('X', 'Y', 'Z')) for point in points]
        # The axis of a revolve is a line of the sketch too: it must stand where it was.
        others = [ends for ends in native_sides(sketch)
                  if any(all(math.dist(end, now) > MOVED_MM for now, _ in moved) for end in ends)]
        manager = com_get(sketch, 'RelationManager')
        (typed(manager, 'ISketchRelationManager') or manager).DeleteAllRelations()
        sm.AddToDB = True
        todo = []
        for now, planned_at in moved:
            found = [point for point, place in zip(points, places) if math.dist(place, now) <= MOVED_MM]
            if not found:
                raise ProgramError('NATIVE_MAPPING_STALE', f'A corner of the outline {name} is not where the record has '
                                   'it', sketch=name, corner=[round(value, 6) for value in now])
            if math.dist(now, planned_at) > 0:
                todo += [(point, now, planned_at) for point in found]
        # A corner that lands where another one still stands could be merged with it: all go aside first.
        taken = [place for place, planned_at in moved if math.dist(place, planned_at) > SAME_MM]
        aside = any(math.dist(planned_at, place) <= 10 * MOVED_MM for _, now, planned_at in todo for place in taken
                    if math.dist(place, now) > SAME_MM)
        if aside:
            size = 1 + max(abs(value) for pair in moved for place in pair for value in place)
            for number, (point, _, planned_at) in enumerate(todo):
                far = [value + 3 * size + number for value in planned_at[:2]] + [planned_at[2]]
                point.SetCoords(*(value * .001 for value in far))
        for point, _, planned_at in todo:
            point.SetCoords(*(value * .001 for value in planned_at))
        sm.AddToDB = old_add
        fix_points(model)
        standing = [tuple(float(com_get(point, axis)) * 1000 for axis in ('X', 'Y', 'Z')) for point, _, _ in todo]
        wrong = [place for place, (_, _, planned_at) in zip(standing, todo) if math.dist(place, planned_at) > MOVED_MM]
        if wrong:
            raise ProgramError('NATIVE_EDIT_FAILED', f'{len(wrong)} corners of the outline {name} did not move to their '
                               'new places', sketch=name)
        after = native_sides(sketch) if others else []
        if not all(_there(ends, after, 0) for ends in others):
            raise ProgramError('NATIVE_EDIT_FAILED', f'Another line of the sketch {name} (its axis) moved with a corner of '
                               'the outline: create with replace=true builds the part anew', sketch=name)
    finally:
        sm.AddToDB = old_add
        model.ClearSelection2(True)
        (sm.Insert3DSketch if mode == '3d' else sm.InsertSketch)(False)
    return len(todo)
