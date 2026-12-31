"""Curves by formula drawn into the open sketch (6.46.0rc68).

SolidWorks solves all formula curves of a sketch again after each new one, so the time of an outline grew with the square
of its sides. With the automatic solving of the sketch off while they are drawn, the sketch is solved once at the end: 26
sides that follow a parameter take 1.7 s instead of 9.6 and 0.5 GB of SolidWorks memory instead of 0.9, 26 constant ones
1.1 s instead of 7.6 (SolidWorks 2026 SP2.1, 31.12.2026). The points are the same. What is left of the memory:
solidworks_mcp/curve_costs.py.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager

from .com_utils import is_rpc_disconnect, resolve_solidworks_constant, typed

logger = logging.getLogger(__name__)


@contextmanager
def solving_off(manager):
    """The open sketch is not solved inside the block and solved once after it. A sketch whose automatic solving is off
    already stays so; a SolidWorks without the switch draws as before."""
    try:
        was = bool(manager.AutoSolve)
        if was:
            manager.AutoSolve = False
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        logger.info('The automatic solving of the sketch cannot be switched: %s', exc)
        was = False
    try:
        yield
    finally:
        if was:
            manager.AutoSolve = True


@contextmanager
def _no_relations(app, manager):
    """Entities go into the sketch as given: no automatic relations, no snapping."""
    option = resolve_solidworks_constant('swSketchAutomaticRelations')
    relations, added = app.GetUserPreferenceToggle(option), manager.AddToDB
    try:
        app.SetUserPreferenceToggle(option, False)
        manager.AddToDB = True
        yield
    finally:
        manager.AddToDB = added
        app.SetUserPreferenceToggle(option, relations)


def _create(manager, curve, mode):
    x, y, z = (list(curve['xyz']) + [''])[:3]
    return manager.CreateEquationSpline2(x, y, z if mode == '3d' else '', str(curve['range'][0]), str(curve['range'][1]),
                                         False, 0, 0, 0, True, True)


def draw(compiler, spec):
    """The curves of a planned sketch drawn into the open sketch: the sketch segments in the order of the curves."""
    curves, mode = spec['curves'], spec['mode']
    if not curves:
        return []
    manager = typed(compiler.doc.SketchManager, 'ISketchManager') or compiler.doc.SketchManager

    def every():
        made = []
        with _no_relations(compiler.a.app, manager):
            for curve in curves:
                logger.info('Shape stage=curve sketch=%s expression_lengths=%s', spec['name'], list(map(len, curve['xyz'])))
                segment = _create(manager, curve, mode)
                compiler.require(segment is not None, 'Equation-driven curve was rejected')
                made.append(segment)
        for segment in made:
            typed(segment, 'ISketchSegment').ConstructionGeometry = False
        return made
    if len(curves) == 1:            # solved once either way
        return every()
    with solving_off(manager):
        return every()
