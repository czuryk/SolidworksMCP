"""Places of the feature tree an edit could not build at or select fast (27.12.2026).

The first solid of a part. An edit builds a component where a fresh create puts it: the rollback bar goes before the
entry that follows it (shape_folders.InPlaceBuild, 6.46.0rc66). For the first solid of the part no solid stands before
the bar while some follow it, and there IFeatureManager.FeatureExtrusion3 answers None whatever Merge, UseFeatScope,
UseAutoSelect and the direction are (six combinations, FeatureExtrusion2 as well; SW2026 SP2.1): every edit that
rebuilt a first model.extrude failed with EXTRUDE_FAILED (NO_FEATURE). The recipes that end in a native extrude (the slot
and the round pad of model.rounded_prism) failed the same way with NATIVE_RECIPE_FAILED: 'Extrude failed on sketch'. One
solid before the bar is enough, so:

1. a small box far from the part goes in before the bar (IModeler.CreateBodyFromBox3, IPartDoc.CreateFeatureFromBody3),
   the extrude is built at its place and the box is deleted again;
2. an extrude SolidWorks still refuses at its place is built at the end of the tree and moved before the entry that
   follows it (IModelDocExtension.ReorderFeature(name, anchor, 2)); its absorbed outline goes along;
3. when neither works the first error stands, with create and replace=true as the way out (error_actions).

Folders. A folder of the program whose new components were built elsewhere in the tree takes them in with
ReorderFeature instead of being deleted and made again around features that do not follow one another.
"""

from __future__ import annotations

import logging

from ..shape_program import ProgramError
from .com_utils import array_r8, com_get, create_select_data, typed

logger = logging.getLogger(__name__)

HELPER = 'McpFirstBodyHelper'
HELPER_AT_M = (90., 90., 90.)       # far from any part, inside the 500 m half space of SolidWorks
HELPER_SIZE_M = .001
MOVE_BEFORE, MOVE_AFTER = 2, 3      # swMoveLocation_e
DELETE_EXACT = 4                    # swDeleteSelectionOptions_e.swDelete_Advanced
CHECK_BODY = 1                      # swCreateFeatureBodyOpts_e.swCreateFeatureBodyCheck
# Ends that take nothing from other bodies: only such an extrude may be built at the end of the tree and moved.
FREE_ENDS = ('blind', 'mid_plane')


def _extension(doc):
    return typed(typed(doc, 'IModelDoc2').Extension, 'IModelDocExtension')


# ---------------------------------------------------------------------------------------------
# The first solid of the part
# ---------------------------------------------------------------------------------------------

def needs_solid(placer, spec):
    """Whether an extrude is about to be built before every solid of the part: a free-form one, or the one a recipe
    ends in (spec['extrusion'] of shape_equations: a slot, a round pad)."""
    return (placer.mode == 'in_place' and bool(placer.rolled)
            and (spec.get('kind') == 'extrude' or bool(spec.get('extrusion')))
            and not list(placer.a._get_solid_bodies(placer.doc) or []))


def add_helper(automation, doc):
    """The box before the rollback bar: its feature name, or None when SolidWorks made none (the extrude is then
    built at the end of the tree)."""
    from .com_utils import get_modeler
    try:
        modeler = get_modeler(automation.app)
        modeler = typed(modeler, 'IModeler') or modeler
        body = modeler.CreateBodyFromBox3(array_r8([*HELPER_AT_M, 0., 0., 1., *[HELPER_SIZE_M] * 3]))
        part = typed(doc, 'IPartDoc') or doc
        feature = part.CreateFeatureFromBody3(typed(body, 'IBody2') or body, False, CHECK_BODY)
        if feature is None:
            return None
        feature = typed(feature, 'IFeature') or feature
        feature.Name = HELPER
        return str(com_get(feature, 'Name', default='') or '') or None
    except Exception as exc:
        from .com_utils import is_rpc_disconnect
        if is_rpc_disconnect(exc):
            raise
        logger.warning('No helper body before the first solid: %s', exc)
        return None


def drop_helper(automation, doc, name, placer=None):
    """Delete the box again; HELPER_BODY_LEFT when it stays (the edit is then rolled back, never saved with it)."""
    feature = automation._find_feature(doc, name)
    doc.ClearSelection2(True)
    if feature is not None and feature.Select2(False, 0):
        _extension(doc).DeleteSelection2(DELETE_EXACT)
    doc.ClearSelection2(True)
    if automation._find_feature(doc, name) is not None:
        raise ProgramError('HELPER_BODY_LEFT', f'The helper body {name} could not be deleted again', stage='tree_edits',
                           feature=name)
    model = getattr(placer, 'model', None)
    if model is not None and name in model.names:
        # The tree was read while the box stood in it.
        place = model.names.index(name)
        del model.names[place]
        if placer.gap is not None and placer.gap > place:
            placer.gap -= 1


def refused_at_place(placer, spec, error):
    """Whether SolidWorks made nothing at the place of an extrude that can be built at the end of the tree."""
    attempts = (getattr(error, 'details', None) or {}).get('attempts') or []
    end = ((spec.get('freeform') or {}).get('end') or {}).get('type')
    return (error.code == 'EXTRUDE_FAILED' and placer.mode == 'in_place' and bool(placer.rolled)
            and spec.get('kind') == 'extrude' and (spec.get('freeform') or {}).get('operation') == 'new'
            and end in FREE_ENDS and not spec.get('sketches') and bool(attempts)
            and all(item.get('reason') == 'NO_FEATURE' for item in attempts))


def build_at_end(placer, compiler, specs, index, total, first):
    """Build a refused extrude at the end of the tree and move it to its place. The first error stands when it is
    refused there too; an extrude that is built but does not move stays at the end (the rest is built there as well,
    as edits did before 6.46.0rc66)."""
    from .shape_folders import TreeModel
    spec = specs[index]
    names, gap = placer.model.names, placer.gap
    anchor = names[gap] if gap is not None and gap < len(names) else None
    placer._to_end()
    try:
        compiler.build_counted(specs, index, total)
    except ProgramError as again:
        first.details = {**(first.details or {}), 'at_the_end_of_the_tree': again.code}
        raise first from again
    moved = False
    if anchor is not None:
        try:
            moved = bool(_extension(placer.doc).ReorderFeature(spec['id'], anchor, MOVE_BEFORE))
        except Exception as exc:
            logger.warning('ReorderFeature(%s, %s) failed: %s', spec['id'], anchor, exc)
    model = TreeModel.read(placer.a, placer.doc, compiler.ownership)
    if moved and model.in_program_order(placer.order):
        placer.model, placer.gap = model, None
        placer.stats['components'] += 1
        placer.stats['moved_into_place'] = placer.stats.get('moved_into_place', []) + [spec['id']]
        return
    placer.mode = 'end_of_tree'
    placer.reason = (f"SolidWorks made {spec['id']} only at the end of the tree and did not move it before {anchor}: "
                     'create with replace=true puts the tree in program order')
    placer.model = None


def build_component(placer, compiler, specs, index, total):
    """One component of an edit at its place in the tree (InPlaceBuild.before and after around the build)."""
    spec = specs[index]
    placer.before(spec)
    helper = add_helper(placer.a, placer.doc) if needs_solid(placer, spec) else None
    try:
        compiler.build_counted(specs, index, total)
    except ProgramError as exc:
        if not refused_at_place(placer, spec, exc):
            raise
        if helper:
            drop_helper(placer.a, placer.doc, helper, placer)
        logger.info('%s was refused at its place in the tree, building it at the end', spec['id'])
        build_at_end(placer, compiler, specs, index, total, exc)
        return
    placer.after(spec)
    if helper:
        drop_helper(placer.a, placer.doc, helper, placer)
        placer.stats['helper_bodies'] = placer.stats.get('helper_bodies', 0) + 1


# ---------------------------------------------------------------------------------------------
# Folders
# ---------------------------------------------------------------------------------------------

def select_features(automation, doc, names):
    """Select these features, all of them or none: one MultiSelect2 (with the tree on one Select2 of a large
    part cost 63 ms, a minute for the 980 features of a body with ten folders), one by one when it selects fewer.
    True when every one is selected."""
    from .native_stl import dispatch_array
    features = [automation._find_feature(doc, name) for name in names]
    doc.ClearSelection2(True)
    if not features or any(item is None for item in features):
        return False
    if len(features) > 1:
        try:
            chosen = int(_extension(doc).MultiSelect2(dispatch_array(features), False, create_select_data(doc, 0)) or 0)
            if chosen == len(features):
                return True
        except Exception as exc:
            logger.debug('MultiSelect2 failed, selecting one by one: %s', exc)
        doc.ClearSelection2(True)
    for index, item in enumerate(features):
        if not item.Select2(index > 0, 0):
            doc.ClearSelection2(True)
            return False
    return True


def delete_together(automation, doc, names, tree=()):
    """Delete these features and sketches of the part: the names that are still there. tree: the names of the feature
    tree in their order.

    SolidWorks rebuilds what follows after every deletion: 17 of them took 74 s of an edit that moved one groove of a hull
    (29.12.2026), and as long in one selection. With the rollback bar before the first of them nothing is rebuilt
    until it returns to the end (measured for delete_features). Exactly the selection goes (swDelete_Advanced); a sketch
    selected together with the feature that absorbed it stays as one of its own and goes in the second pass."""
    from .com_utils import is_rpc_disconnect
    from .feature_index import ROLLBACK_BEFORE, ROLLBACK_END, _manager
    there = lambda found: [name for name in found if automation._find_feature(doc, name) is not None]      # noqa: E731
    present = there(dict.fromkeys(names))
    places = {name: index for index, name in enumerate(tree)}
    first = min((name for name in present if name in places), key=places.get, default=None)
    manager, rolled = _manager(doc), False
    if first is not None and len(present) > 1:
        try:
            rolled = bool(manager.EditRollback(ROLLBACK_BEFORE, first))
        except Exception as exc:
            if is_rpc_disconnect(exc):
                raise
            logger.info('EditRollback before %s failed, deleting without it: %s', first, exc)
    try:
        for _ in range(2 if len(present) > 1 else 0):
            try:
                if select_features(automation, doc, present):
                    _extension(doc).DeleteSelection2(DELETE_EXACT)
            except Exception as exc:
                if is_rpc_disconnect(exc):
                    raise
                logger.info('%d features were not deleted together: %s', len(present), exc)
            present = there(present)
            if not present:
                break
        for name in present:            # what did not go together, one by one in the order given (the dependents first)
            feature = automation._find_feature(doc, name)
            doc.ClearSelection2(True)
            if feature is not None and feature.Select2(False, 0):
                _extension(doc).DeleteSelection2(0)
    finally:
        doc.ClearSelection2(True)
        if rolled and not manager.EditRollback(ROLLBACK_END, ''):
            raise ProgramError('NATIVE_DELETE_FAILED', 'The rollback bar did not return to the end of the tree',
                               stage='tree_edits')
    return there(present)


def move_into_folder(automation, doc, names, last):
    """Move these entries behind last, the last feature in a folder, in their order (ReorderFeature 'after the last
    member' stays in the folder): the names SolidWorks did not move."""
    extension, left = _extension(doc), []
    for name in names:
        try:
            moved = bool(extension.ReorderFeature(name, last, MOVE_AFTER))
        except Exception as exc:
            logger.info('ReorderFeature(%s, %s) failed: %s', name, last, exc)
            moved = False
        if moved:
            last = name
        else:
            left.append(name)
    return left


def new_folder_conflicts(old_program, program, inventory, ownership, deleted=()):
    """[{folder, feature, type, component}] of the folders this edit brings whose name a feature of the tree has that
    stays: SolidWorks keeps one feature of a name, so the folder would not be made (FOLDER_NAME_TAKEN after the
    build). inventory is {name: GetTypeName2} or a function that reads it (asked only when the edit brings a folder),
    deleted the components the edit removes for good."""
    from .feature_folders import FOLDER_TYPE

    def pieces(source):
        return [item['name'] for item in ((source or {}).get('folders') or {}).get('pieces') or []]
    known = set(pieces(old_program))
    if not set(pieces(program)) - known:
        return []
    inventory = inventory() if callable(inventory) else inventory
    owner = {}
    for component, owned in (ownership or {}).items():
        for name in list(owned.get('features') or []) + list(owned.get('support') or []):
            owner[name] = component
    taken = {name.lower(): name for name, kind in (inventory or {}).items()
             if kind != FOLDER_TYPE and owner.get(name) not in set(deleted)}
    return [{'folder': name, 'feature': taken[name.lower()], 'type': inventory[taken[name.lower()]],
             **({'component': owner[taken[name.lower()]]} if taken[name.lower()] in owner else {})}
            for name in pieces(program) if name not in known and name.lower() in taken]


def refuse_folder_conflicts(old_program, program, inventory, ownership, deleted=()):
    """FOLDER_NAME_TAKEN before anything is built (the tree is known when the edit begins)."""
    found = new_folder_conflicts(old_program, program, inventory, ownership, deleted)
    if found:
        error = ProgramError('FOLDER_NAME_TAKEN', '; '.join(
            f"the folder {item['folder']!r} has the name of the feature {item['feature']} ({item['type']}) of the part"
            for item in found[:6]) + ': name the folder differently in model.folder; nothing was changed',
            folder=found[0]['folder'], conflicts=found[:32])
        error.fix = 'code'
        raise error
