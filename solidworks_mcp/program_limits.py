"""What the text of a shape or assembly program may do, and refusals that name the place and the limit; COM-free.

A program that ran too long said "exceeded 50000 line steps" without the loop, and the
assembly programs had fewer functions than the shape programs (no hypot, atan2, asin, acos, tan).
"""

from __future__ import annotations

import io

from .shape_program import ProgramError, math_functions

PRINTED = 8000                  # characters of print a program may leave in the answer


class LineSteps:
    """Counts the lines a program runs; trace is for sys.settrace. PROGRAM_LIMIT names the line that ran most."""

    def __init__(self, filename, limit):
        self.filename, self.limit, self.count, self.lines = filename, limit, 0, {}

    def trace(self, frame, event, arg):
        # The files of model.include run under the name of the program followed by their path.
        name = frame.f_code.co_filename
        if event == 'line' and name.startswith(self.filename) and name[len(self.filename):][:1] in ('', ' '):
            self.count += 1
            place = (name[len(self.filename) + 1:], frame.f_lineno)
            self.lines[place] = self.lines.get(place, 0) + 1
            if self.count >= self.limit:
                (included, line), passes = max(self.lines.items(), key=lambda item: item[1])
                raise ProgramError('PROGRAM_LIMIT', f'The program exceeded {self.limit} line steps: line {line} ' +
                                   (f'of {included} ' if included else '') + f'ran {passes} times. Take fewer passes, or '
                                   'put the work of the loop into one comprehension', passes=passes, limit=self.limit,
                                   **({'include': included, 'include_line': line} if included else {'line': line}))
        return self.trace


def locate(exc, filename, code):
    """The line of a program an exception came from, into the details of a ProgramError with its text; returns it."""
    line, traceback = None, exc.__traceback__
    while traceback is not None:
        if traceback.tb_frame.f_code.co_filename == filename:
            line = traceback.tb_lineno
        traceback = traceback.tb_next
    if isinstance(exc, ProgramError):
        line = exc.details.setdefault('line', line) if line else exc.details.get('line')
        lines = code.splitlines()
        if isinstance(line, int) and 1 <= line <= len(lines):
            exc.details.setdefault('source_line', lines[line - 1].strip()[:200])
    return line


def assembly_names():
    """(functions, printed): the functions of shape programs with plain numbers, for assembly programs and the checks
    of inspect_model, and a stream that holds what print wrote."""
    stream = io.StringIO()

    def printed(*args, **kwargs):
        if 'file' in kwargs:
            raise ProgramError('PROGRAM_SYNTAX', 'print cannot write to files')
        if stream.tell() < PRINTED:
            print(*args, file=stream, **kwargs)
    return {**math_functions(None), 'reversed': reversed, 'set': set, 'frozenset': frozenset, 'isinstance': isinstance,
            'map': map, 'filter': filter, 'divmod': divmod, 'ValueError': ValueError, 'print': printed}, stream


# Modes asked of probe_reference that became expert tools: the main tools stay small.
LIVES_ELSEWHERE = {**{mode: f"expert_tools mesh_geometry(mode='{mode}')"
                      for mode in ('cad_faces', 'sketch', 'stations', 'features', 'mate_search', 'overlap')},
                   **{mode: f"expert_tools print_check(mode='{mode}')" for mode in ('thickness', 'narrow_slots', 'row',
                                                                                    'printability')},
                   'blueprint': 'the expert tool blueprint', 'camera': 'the expert tool solve_camera',
                   'pixel_to_surface': 'the expert tool photo_to_model'}


def schema_problem(exc):
    """The words of a jsonschema.ValidationError with sizes instead of the value: a program of 150 000 characters was
    repeated whole in "... is too long", and the limit was not named."""
    kind, limit, value = exc.validator, exc.validator_value, exc.instance
    if kind in ('maxLength', 'minLength'):
        return f"{len(value)} characters, {'at most' if kind == 'maxLength' else 'at least'} {limit}"
    if kind in ('maxItems', 'minItems', 'maxProperties', 'minProperties'):
        return f"{len(value)} items, {'at most' if kind.startswith('max') else 'at least'} {limit}"
    text = exc.message
    if kind == 'enum' and isinstance(value, str) and value in LIVES_ELSEWHERE:
        text += f'; {value} is {LIVES_ELSEWHERE[value]}'
    return text if len(text) <= 600 else text[:280] + ' ... ' + text[-280:]
