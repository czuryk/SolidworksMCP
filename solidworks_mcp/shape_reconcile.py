"""Pure dependency planning for incremental native shape changes."""
import json
from .shape_equations import topology
from .shape_freeform import next_tail


# These nodes read the live body of their first seed while they are built.
LIVE_HOST_KINDS={'surface_patch','anchored_extrude'}
# These copy the live bodies of all their seeds.
LIVE_SEED_KINDS={'mirror','pattern'}


def hidden_host_consumers(new_specs,changed):
    """Preserved nodes that keep the host of a node to build consumed.

    A saved Boolean or placement that already absorbed the host leaves it
    without a live body. Rebuilding that consumer restores the body first; the
    program order then builds the new node before the consumer.
    """
    hosts={s['seeds'][0] for s in new_specs if s['id'] in changed and s['kind'] in LIVE_HOST_KINDS}
    hosts|={seed for s in new_specs if s['id'] in changed and s['kind'] in LIVE_SEED_KINDS for seed in s['seeds']}
    # Extrudes and surface curves read the live bodies of their scope, end body and face host.
    hosts|={host for s in new_specs if s['id'] in changed for host in s.get('live_hosts') or []}
    return {s['id'] for s in new_specs if s['id'] not in changed and hosts & set(
        s['seeds'] if s['kind'] in {'combine','place'} else s.get('consumes') or [])}


NATIVE_SHAPE_KEYS=('slot','circle')


def native_shape_values(spec):
    """Values of the native slot or circle sketches of a spec (rounded_prism with a full round)."""
    return [{key:sketch[key] for key in NATIVE_SHAPE_KEYS if key in sketch}
            for sketch in spec.get('sketches') or [] if any(key in sketch for key in NATIVE_SHAPE_KEYS)]


def reconcile_plan(old_specs,new_specs,rebuild_native_shapes=False,keep_order=False,rebuild=()):
    """Components to remove, build and preserve when the program changes from old to new specs.

    rebuild_native_shapes: a rounded_prism drawn as a native slot or circle (corner radius half
    the smaller side) is rebuilt when its sizes change instead of being updated in place. An
    in-place update of such a slot ended in ICE (ProfileFeature code 51) on SW2026 while a
    create of the same component built.

    keep_order (6.46.0rc66, parts with an ownership map): a component whose place in the program order
    changed (outside a longest common subsequence of the two orders) is built again, at its new place:
    an edit builds in place, so the tree keeps the program order and its folders.

    rebuild (6.46.0rc68): components of the part that cannot take their new values in place for a reason their topology
    does not show (an outline of plain lines one side of which is bent or follows a parameter now).
    """
    old={s['id']:s for s in old_specs};new={s['id']:s for s in new_specs}
    old_top={s['id']:s for s in topology(old_specs)}
    new_top={s['id']:s for s in topology(new_specs)}
    changed=set(old)^set(new)
    changed.update(set(rebuild) & old.keys() & new.keys())
    changed.update(k for k in old.keys() & new.keys()
                   if json.dumps(old_top[k],sort_keys=True)!=json.dumps(new_top[k],sort_keys=True))
    moved=set()
    if keep_order:
        from .shape_folders import order_moves
        moved=order_moves([s['id'] for s in old_specs],[s['id'] for s in new_specs])
        changed.update(moved)
    if rebuild_native_shapes:
        changed.update(k for k in old.keys() & new.keys()
                       if native_shape_values(old[k]) and
                       json.dumps(native_shape_values(old[k]),sort_keys=True)!=
                       json.dumps(native_shape_values(new[k]),sort_keys=True))
    # A changed solid invalidates dependent native Boolean/Mirror selections.
    # The union of both graphs also handles removed or retargeted dependencies.
    while True:
        more={s['id'] for s in old_specs+new_specs if set(s.get('seeds') or []) & changed}
        more|=hidden_host_consumers(new_specs,changed)
        more|=next_tail(new_specs,changed)
        if more.issubset(changed):break
        changed.update(more)
    return {'remove':[s['id'] for s in reversed(old_specs) if s['id'] in changed],
            'build':[s['id'] for s in new_specs if s['id'] in changed],
            'preserve':[s['id'] for s in new_specs if s['id'] not in changed],
            'deleted':[s['id'] for s in old_specs if s['id'] not in new],
            'added':[s['id'] for s in new_specs if s['id'] not in old],
            **({'moved':[s['id'] for s in new_specs if s['id'] in moved]} if moved else {})}
