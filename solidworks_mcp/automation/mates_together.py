"""Several mates made in one go, with one rebuild and one check for all of them.

The ten mates of a large assembly took up to 9.4 s, because each one was followed
by a rebuild of the assembly, a walk of its tree and a check of every mate before it. Here all of them are created, the
assembly is rebuilt once and every mate is checked as assembly_mates.create_mate checks it: error code, type, solve
state, measured intent, and the mates made earlier. When anything is off the new mates are deleted, the components go
back to where they stood and the answer is None: the caller makes the mates one by one, which names the failing one and
its cause.
"""

from __future__ import annotations

import logging

from ..shape_program import ProgramError
from .assembly_reading import transform_array
from .com_utils import com_get, typed
from .mate_rules import MateError

logger = logging.getLogger(__name__)


def create_mates(automation, doc, specs, guard=(), cache=None):
    """The 'made' entries of the mates of specs (assembly_mates.create_mate) in their order, or None when they do not
    all hold together: then nothing of them is left."""
    from . import assembly_mates as mates
    if len(specs) < 2:
        return None
    try:
        items = [mates.prepared(automation, doc, spec) for spec in specs]
    except MateError as exc:
        logger.debug('The mates are made one by one: %s', exc)
        return None
    loose = mates._loose_components(automation, doc, None)
    homes = {label: (component, transform_array(component)) for label, component in loose.items()}
    assembly = typed(doc, 'IAssemblyDoc') or doc
    entries, reason = [], None
    for item in items:
        raw = assembly.CreateMate(mates.mate_data(doc, item))
        if raw is None:
            reason = f"SolidWorks made no mate {item['name']}"
            break
        feature = typed(raw, 'IFeature') or raw
        made = {**mates.made_entry(item), 'native': str(com_get(feature, 'Name', default='') or '')}
        entries.append((item, feature, made))
    if reason is None:
        mates._model(doc).EditRebuild3()
        faults = _faults(automation, doc, entries, cache)
        turned = [entries[index] for index, (cause, measured) in faults.items()
                  if cause == 'DISTANCE' and mates.other_side(entries[index][2], measured)]
        if turned:
            for _, feature, _ in turned:
                mates.flip(doc, feature)
            mates._model(doc).EditRebuild3()
            faults = _faults(automation, doc, entries, cache)
        broken = [] if faults else _broken(automation, doc, guard, cache)
        if faults or broken:
            reason = ', '.join([f"{entries[index][0]['name']} {cause}" for index, (cause, _) in faults.items()] +
                               [f'{name} no longer holds' for name in broken])
    if reason is not None:
        logger.debug('The mates are made one by one: %s', reason)
        _take_back(automation, doc, entries, homes)
        return None
    for item, feature, made in entries:
        mates.rename(feature, made, item['name'])
    return [made for _, _, made in entries]


def _faults(automation, doc, entries, cache):
    """{index: (cause, measure)} of the new mates that do not hold."""
    from . import assembly_mates as mates
    found = {}
    for index, (item, feature, made) in enumerate(entries):
        code, warning = mates._code(feature)
        holds, cause, measured, _ = mates._check_new(automation, doc, made, code, warning, cache)
        kind = mates._mate_type(feature)
        if kind is not None and kind != item['native']:
            holds, cause = False, 'TYPE'
        if not holds:
            found[index] = (cause, measured)
    return found


def _broken(automation, doc, guard, cache):
    """Names of the earlier mates the new ones turned off their intent."""
    from . import assembly_mates as mates
    guard = list(guard or ())
    if not guard:
        return []
    errors = mates._errors(automation, doc)
    return [earlier.get('name') or earlier['native'] for earlier in guard
            if not mates.check_made(automation, doc, earlier, errors, cache)[0]]


def _take_back(automation, doc, entries, homes):
    """Delete the new mates and put the components back to where they stood."""
    from . import assembly_mates as mates
    for _, feature, _ in reversed(entries):
        mates._delete(doc, feature)
    assembly = typed(doc, 'IAssemblyDoc') or doc
    left = [made['native'] for _, _, made in entries if assembly.FeatureByName(made['native']) is not None]
    if left:
        raise ProgramError('MATE_FAILED', 'These mates did not hold together and SolidWorks did not delete them again: '
                           + ', '.join(left[:8]), mates=left[:32])
    if any(not mates.same_placement(array, transform_array(component), 1e-6, 1e-6)
           for component, array in homes.values()):
        raw = com_get(automation.app, 'GetMathUtility')
        stay = mates._put_back(typed(raw, 'IMathUtility') or raw, mates._model(doc), homes)
        if stay:
            logger.debug('Not back at their start: %s', ', '.join(stay))
