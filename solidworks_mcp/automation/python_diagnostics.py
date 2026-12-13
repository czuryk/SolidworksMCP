"""Preserve raw-script evidence without inferring rollback or repeating COM calls."""
import os
import re
import tempfile
import time
import uuid
from pathlib import Path

from ..shape_program import ProgramError
from .runtime import structured_error

# An answer holds at most this much script output; the whole text goes to a file.
OUTPUT_LIMIT = 8192
OUTPUT_HEAD = 2048
OUTPUT_TAIL = 4096


def output_directory():
    override = os.environ.get('SOLIDWORKS_MCP_OUTPUT_DIR')
    return Path(override) if override else (
        Path(os.environ.get('LOCALAPPDATA') or tempfile.gettempdir()) / 'SolidworksMCP' / 'python-output')


def clip_output(text, kind='stdout'):
    """(text for the answer, path of the whole text or None): head and tail of an output longer than OUTPUT_LIMIT."""
    if not text or len(text) <= OUTPUT_LIMIT:
        return text, None
    path = None
    try:
        directory = output_directory()
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f'{time.strftime("%Y%m%d-%H%M%S")}-{uuid.uuid4().hex[:6]}-{kind}.txt'
        path.write_text(text, encoding='utf-8')
    except OSError:
        path = None
    left = len(text) - OUTPUT_HEAD - OUTPUT_TAIL
    where = f'the whole text: {path}' if path else 'the whole text could not be written to a file'
    return (text[:OUTPUT_HEAD] + f'\n... {left} characters left out ({where}) ...\n' + text[-OUTPUT_TAIL:],
            str(path) if path else None)


SERVER_FRAME = re.compile(r'  File "[^"]*[\\/]solidworks_mcp[\\/]server\.py", line \d+, in [^\n]*\n(?:    [^\n]*\n)?')


def script_traceback(traceback_text):
    """The traceback without the frames of the server's own exec wrapper (E2): the script and helper frames stay."""
    return SERVER_FRAME.sub('', traceback_text or '')


def execution_failure(exc, stage, traceback_text, stdout, stderr, watchdog=None, location=None):
    hresult = getattr(exc, 'hresult', None)
    if not isinstance(hresult, int) or isinstance(hresult, bool):
        hresult = None
    if isinstance(exc, ProgramError):
        code = exc.code
    elif isinstance(exc, SyntaxError):
        code = 'PYTHON_SYNTAX_ERROR'
    elif isinstance(exc, (SystemExit, KeyboardInterrupt)):
        code = 'PYTHON_SCRIPT_INTERRUPTED'
    elif hresult is not None:
        unsigned = hresult & 0xffffffff
        code = ('COM_OBJECT_DISCONNECTED' if unsigned in {0x80010108, 0x800401FD}
                else 'COM_MEMBER_MISMATCH' if unsigned in {0x80020003, 0x80020006}
                else 'COM_CALL_FAILED')
    else:
        code = 'PYTHON_EXECUTION_ERROR'
    # Registered helpers run before the script: they may already have touched the part.
    executed = stage in {'helpers', 'execute_python', 'post_execution'}
    message = f'{type(exc).__name__}: {exc}'
    traceback_text = script_traceback(traceback_text)
    stdout, stdout_path = clip_output(stdout, 'stdout')
    stderr, stderr_path = clip_output(stderr, 'stderr')
    sections = [message]
    if stdout:
        sections.append('=== Output before failure ===\n' + stdout.rstrip())
    if stderr:
        sections.append('=== Stderr before failure ===\n' + stderr.rstrip())
    sections.append('=== Traceback ===\n' + traceback_text)
    details = {'exception_type': type(exc).__name__,
               'script_execution_started': executed,
               'script_state': 'PARTIAL_EFFECTS_POSSIBLE' if executed else 'NOT_EXECUTED',
               'automatic_retry': False}
    from .com_helpers import call_hint
    from .python_scripts import missing_name_hint
    hint = call_hint(message) or missing_name_hint(exc)
    if hint:
        # The usual COM trap behind this error and the call form that works.
        details['call_hint'] = hint
    if location:
        # The script file (or <mcp-execute-python>) and the line that raised, with its text.
        details['script_location'] = location
    if isinstance(exc, ProgramError):
        details['native_details'] = exc.details
        if exc.details.get('native_outcome_unknown'):
            # Preserve the executor quarantine signal across diagnostic wrapping.
            details['native_outcome_unknown'] = True
    # E2: the domain code heads the answer ("Error Code: PYTHON_EXECUTION_ERROR"), not 999 swUnknownError.
    return {'success': False, 'message': '\n\n'.join(sections),
            'error_code': -1, 'error_name': code,
            'data': {'error_type': type(exc).__name__, 'error_message': str(exc),
                     'traceback': traceback_text, 'stdout': stdout, 'stderr': stderr,
                     **({'stdout_path': stdout_path} if stdout_path else {}),
                     **({'stderr_path': stderr_path} if stderr_path else {}),
                     'result': None, 'watchdog': watchdog,
                     'error': structured_error(code, message, stage=stage,
                         recoverable=False, document_restored=None,
                         com_hresult=hresult, details=details)}}
