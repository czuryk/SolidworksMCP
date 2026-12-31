"""What SolidWorks would refuse in the part programs of an assembly, told before anything is built (found by the live
test of 27.12.2026: a port 'head' beside a component 'Head' was refused only when create had built two other
parts; analyze of the part itself says it at once). No SolidWorks here."""

from __future__ import annotations

from ..shape_program import ProgramError


def refuse_unbuildable(program, actions, code='PART_BUILD_FAILED'):
    """Plan the native features of every part program that is still to be built or rebuilt; ProgramError with the error of
    the part (part_error) for one that cannot be. actions: assembly_program.part_actions."""
    from ..record_codec import refuse_oversized
    from ..shape_equations import plan_recipes
    from .assembly_parts import _failure
    from .assembly_program import _compiled
    wanted = {item['component'] for item in actions or [] if item['action'] in ('build', 'rebuild')}
    for part in program.get('parts') or []:
        if part['component'] not in wanted or 'text' not in part:
            continue
        try:
            compiled = _compiled(part['text'], part.get('parameters') or {})
            specs = plan_recipes(compiled, {name: f'D{index + 1}@ShapeParameters'
                                            for index, name in enumerate(compiled['parameters'])})
            refuse_oversized(compiled, part['text'], specs)
        except ProgramError as exc:
            answer = {'error_name': exc.code, 'message': str(exc),
                      'data': {'error': {'details': exc.details, 'fix': 'code'}}}
            raise _failure(code, part, answer, 'cannot be built') from None
