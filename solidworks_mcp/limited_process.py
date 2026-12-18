"""External programs the server starts run inside a Windows Job Object.

17.12.2026: the Bambu Studio command line with flattened H2D presets and ten filaments took every byte of the 64 GB
of the user's computer, which hung and had to be restarted. A job with JOB_OBJECT_LIMIT_PROCESS_MEMORY makes the
system itself refuse the memory beyond the limit, KILL_ON_JOB_CLOSE ends whatever is left when the call returns, a
CPU time limit (JOB_TIME) and a wall-clock wait end a process that hangs, DIE_ON_UNHANDLED_EXCEPTION keeps a crash
(Bambu Studio segfaults on some 3MF files) from waiting on an error dialog. The process starts suspended and runs only
once it is in the job.
"""

from __future__ import annotations

import ctypes
import subprocess
import time

DEFAULT_MEMORY_MB = 4096
DEFAULT_SECONDS = 180
CREATE_SUSPENDED = 0x00000004
CREATE_NO_WINDOW = 0x08000000
TAIL = 2000
OUT_OF_MEMORY = {0xC0000017, 0xC000012D}          # STATUS_NO_MEMORY, STATUS_COMMITMENT_LIMIT


def run_limited(args, memory_mb=DEFAULT_MEMORY_MB, seconds=DEFAULT_SECONDS, cwd=None):
    """Run args (a list) with at most memory_mb of memory and seconds of time. {returncode, elapsed_ms,
    peak_memory_mb, killed ('memory', 'time' or None), stdout, stderr (their last characters), limits}."""
    import win32api
    import win32job
    if not isinstance(args, (list, tuple)) or not args:
        raise ValueError('args is the program and its arguments as a list')
    job = win32job.CreateJobObject(None, '')
    try:
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        basic = info['BasicLimitInformation']
        basic['LimitFlags'] = (win32job.JOB_OBJECT_LIMIT_PROCESS_MEMORY | win32job.JOB_OBJECT_LIMIT_JOB_MEMORY |
                               win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | win32job.JOB_OBJECT_LIMIT_JOB_TIME |
                               win32job.JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION)
        basic['PerJobUserTimeLimit'] = int(seconds * 10_000_000)          # 100 ns units of CPU time
        info['ProcessMemoryLimit'] = int(memory_mb) * 1024 * 1024
        info['JobMemoryLimit'] = int(memory_mb) * 1024 * 1024
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        started = time.monotonic()
        process = subprocess.Popen([str(arg) for arg in args], cwd=cwd, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   creationflags=CREATE_SUSPENDED | CREATE_NO_WINDOW)
        try:
            win32job.AssignProcessToJobObject(job, int(process._handle))
        except Exception:
            process.kill()
            process.communicate()
            raise
        ctypes.windll.ntdll.NtResumeProcess(ctypes.c_void_p(int(process._handle)))
        killed = None
        try:
            out, err = process.communicate(timeout=seconds)
        except subprocess.TimeoutExpired:
            win32job.TerminateJobObject(job, 1)
            out, err = process.communicate()
            killed = 'time'
        elapsed = time.monotonic() - started
        used = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        peak = max(int(used.get('PeakProcessMemoryUsed') or 0), int(used.get('PeakJobMemoryUsed') or 0)) / 2 ** 20
        text = (out[-TAIL:] + err[-TAIL:]).decode('utf-8', 'replace').lower()
        # A refused allocation: the peak reached the limit, or one large request failed (MemoryError, bad_alloc).
        if killed is None and process.returncode != 0 and (
                peak >= .9 * memory_mb or (process.returncode & 0xFFFFFFFF) in OUT_OF_MEMORY or
                any(word in text for word in ('memoryerror', 'bad_alloc', 'out of memory'))):
            killed = 'memory'
        if killed is None and process.returncode != 0 and elapsed >= seconds:
            killed = 'time'
        return {'returncode': process.returncode, 'elapsed_ms': round(elapsed * 1000),
                'peak_memory_mb': round(peak, 1), 'killed': killed,
                'stdout': out.decode('utf-8', 'replace')[-TAIL:], 'stderr': err.decode('utf-8', 'replace')[-TAIL:],
                'limits': {'memory_mb': int(memory_mb), 'seconds': seconds}}
    finally:
        # KILL_ON_JOB_CLOSE: closing the last handle ends every process still in the job.
        win32api.CloseHandle(job)
