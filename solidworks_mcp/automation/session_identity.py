"""Read SolidWorks process identities without calling COM or its UI thread."""

import ctypes
import math
import os
import time
from ctypes import wintypes


def process_created_at(pid):
    """Creation time of a running process; None when it has exited or never existed."""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    try:
        handle = kernel.OpenProcess(0x1000, False, int(pid))
    except (TypeError, ValueError, OverflowError, ctypes.ArgumentError):
        return None
    if not handle:
        return None
    try:
        code = wintypes.DWORD()
        # A handle can outlive its process; 259 is STILL_ACTIVE.
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
            return None
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        return ticks / 1e7 - 11644473600
    finally:
        kernel.CloseHandle(handle)


def process_cpu_seconds(pid):
    """Kernel plus user CPU time of a process in seconds, or None; no COM."""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    try:
        handle = kernel.OpenProcess(0x1000, False, int(pid))
    except (TypeError, ValueError, OverflowError, ctypes.ArgumentError):
        return None
    if not handle:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        busy = sum((t.dwHighDateTime << 32) | t.dwLowDateTime for t in times[2:])
        return busy / 1e7
    finally:
        kernel.CloseHandle(handle)


def solidworks_cpu_seconds():
    """CPU seconds of all running SolidWorks processes, or None: a native build that advances no
    counter still burns CPU, so a stall is only reported when this stops growing too."""
    try:
        values = [process_cpu_seconds(p['pid']) for p in solidworks_processes()]
    except OSError:
        return None
    values = [v for v in values if v is not None]
    return sum(values) if values else None


def process_alive(pid, created_at):
    """True only for the same process instance; a reused PID has another creation time."""
    if pid is None or created_at is None:
        return False
    current = process_created_at(pid)
    return current is not None and abs(current - float(created_at)) < 1e-3


def process_private_bytes(pid):
    """Committed private memory of a process in bytes, or None; no COM."""
    class Counters(ctypes.Structure):
        _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in (
                'PeakWorkingSetSize', 'WorkingSetSize', 'QuotaPeakPagedPoolUsage', 'QuotaPagedPoolUsage',
                'QuotaPeakNonPagedPoolUsage', 'QuotaNonPagedPoolUsage', 'PagefileUsage',
                'PeakPagefileUsage', 'PrivateUsage')]
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    try:
        handle = kernel.OpenProcess(0x1000, False, int(pid))
    except (TypeError, ValueError, OverflowError, ctypes.ArgumentError):
        return None
    if not handle:
        return None
    try:
        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        query = ctypes.WinDLL('psapi', use_last_error=True).GetProcessMemoryInfo
        query.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        if not query(handle, ctypes.byref(counters), counters.cb):
            return None
        return int(counters.PrivateUsage)
    finally:
        kernel.CloseHandle(handle)


def commit_memory():
    """System commit charge: (available bytes, limit bytes), or None."""
    class Status(ctypes.Structure):
        _fields_ = [('dwLength', wintypes.DWORD), ('dwMemoryLoad', wintypes.DWORD)] + [
            (name, ctypes.c_ulonglong) for name in (
                'ullTotalPhys', 'ullAvailPhys', 'ullTotalPageFile', 'ullAvailPageFile',
                'ullTotalVirtual', 'ullAvailVirtual', 'ullAvailExtendedVirtual')]
    status = Status()
    status.dwLength = ctypes.sizeof(status)
    if not ctypes.WinDLL('kernel32', use_last_error=True).GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return int(status.ullAvailPageFile), int(status.ullTotalPageFile)


def physical_memory():
    """Installed physical memory in bytes, or None."""
    class Status(ctypes.Structure):
        _fields_ = [('dwLength', wintypes.DWORD), ('dwMemoryLoad', wintypes.DWORD)] + [
            (name, ctypes.c_ulonglong) for name in (
                'ullTotalPhys', 'ullAvailPhys', 'ullTotalPageFile', 'ullAvailPageFile',
                'ullTotalVirtual', 'ullAvailVirtual', 'ullAvailExtendedVirtual')]
    status = Status()
    status.dwLength = ctypes.sizeof(status)
    if not ctypes.WinDLL('kernel32', use_last_error=True).GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return int(status.ullTotalPhys)


def _setting(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


# SolidWorks grows with every rebuild of a long session and warns, then fails, near the commit limit.
MEMORY_WARNING_SHARE = .15      # Warn when less than this share of the commit limit is still available.
MEMORY_WARNING_GB = 24.         # ...or when SolidWorks alone holds more than this,
MEMORY_RAM_SHARE = .40          # ...or more than this share of the physical memory,
MEMORY_GROWTH_GB = 6.           # ...or grew this much since this MCP process first saw it,
MEMORY_REBUILD_GROWTH_MB = 4096.  # ...or this much during one build (a new 300-component car took 2.3 GB).
_baseline = {}                  # SolidWorks pid -> private bytes first seen by this process.
_mark = {}                      # 'bytes', 'at': private bytes at the start of the current build.
# An open document is not a leak. Measured 06.12.2026 (SW2026 SP2.1, 64 GB RAM): seven small
# open documents held 5.9-6.4 GB, 2.2 GB after six were closed: about 0.6 GB each.
MEMORY_PER_DOCUMENT_GB = .6
_documents = {}                 # 'count', 'at': open documents of SolidWorks, read on the STA (GetDocumentCount).

# The automatic restart of SolidWorks before a shape build (shape_service.prepare_build_memory), 6.46.0rc52. 64-bit
# SolidWorks has no memory limit of its own, only the commit limit of the system; the fixed 10 GB of 6.32.0rc1 was
# a round example, not a measured failure. The default is half the physical memory: the other half stays for
# Windows, the MCP server and the client, and SOLIDWORKS_MEMORY_HIGH (a share of 40 % or 24 GB) comes no later than
# the restart. At least 4 GB (no restart loop on a small machine), at most the absolute warning (1.5 times the
# largest SolidWorks on record, 15.9 GB). 10 GB when the physical memory cannot be read.
AUTO_RESTART_RAM_SHARE = .5
AUTO_RESTART_MIN_GB = 4.
AUTO_RESTART_MAX_GB = MEMORY_WARNING_GB
AUTO_RESTART_FALLBACK_GB = 10.
AUTO_RESTART_VARIABLE = 'SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB'
AUTO_RESTART_OFF = frozenset({'', '0', 'off', 'none', 'false'})


def auto_restart_limit():
    """The limit of the automatic restart before a build: (GB, source), or (None, 'off'); COM-free.

    SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB unset or auto: half the physical memory, 4-24 GB (physical_memory), or 10 GB
    when it cannot be read (fallback). A number: exactly that number (environment). 0, off, none, false or an empty
    value: no automatic restart (off). Anything else (10GB, -5): the adaptive limit (invalid_environment), so a typo
    neither turns the guard off nor fails every build.
    """
    raw = os.environ.get(AUTO_RESTART_VARIABLE)
    value = None if raw is None else raw.strip().lower()
    source = 'physical_memory'
    if value in AUTO_RESTART_OFF:
        return None, 'off'
    if value not in (None, 'auto'):
        try:
            number = float(value)
        except ValueError:
            number = None
        if number == 0:
            return None, 'off'
        if number is not None and math.isfinite(number) and number > 0:
            return number, 'environment'
        source = 'invalid_environment'
    try:
        ram = physical_memory()
    except Exception:
        ram = None
    if not ram:
        return AUTO_RESTART_FALLBACK_GB, ('fallback' if source == 'physical_memory' else source)
    share = AUTO_RESTART_RAM_SHARE * ram / 2**30
    return round(min(AUTO_RESTART_MAX_GB, max(AUTO_RESTART_MIN_GB, share)), 1), source


DOCUMENT_PATHS_LIMIT = 20       # Paths of at most this many open documents are kept (R1 reopens them).


def note_documents(app):
    """Read the open documents of SolidWorks on the STA (the one COM reader of this module) and keep their count
    for the COM-free memory readers, and the paths of the saved ones and of the active one for a forced restart
    (R1), which cannot ask a SolidWorks that stopped answering."""
    from .com_utils import com_get
    try:
        # A property on the dynamic dispatch of SW2026 (an int), a method on a typed wrapper: com_get reads both
        # (6.45.0rc8 through MCP: app.GetDocumentCount() raised, so the count never reached the memory state).
        count = int(com_get(app, 'GetDocumentCount'))
    except Exception:
        return None
    _documents.update(count=count, at=time.time())
    if count <= DOCUMENT_PATHS_LIMIT:
        try:
            paths = [str(com_get(doc, 'GetPathName', default='') or '')
                     for doc in list(com_get(app, 'GetDocuments', default=None) or [])]
            active = com_get(app, 'ActiveDoc', default=None)
            _documents.update(paths=[path for path in paths if path],
                              active=(str(com_get(active, 'GetPathName', default='') or '') or None)
                              if active is not None else None)
        except Exception:
            pass
    return count


def known_documents():
    """The saved documents and the active one last seen open ({'paths': [...], 'active': path}); R1."""
    return {'paths': list(_documents.get('paths') or []), 'active': _documents.get('active')}


def forget_documents():
    """A restarted SolidWorks has none of the documents counted before."""
    _documents.clear()


def mark_memory():
    """Private bytes of SolidWorks at the start of a build; the next state reports the growth."""
    try:
        total = sum(process_private_bytes(p['pid']) or 0 for p in solidworks_processes())
    except OSError:
        return None
    _mark.update(bytes=total)
    return total


def solidworks_memory(app=None):
    """Memory pressure of the running SolidWorks; a COM-free health signal.

    Thresholds: commit headroom, an absolute size, a share of the physical memory, the growth since
    this MCP process first saw the SolidWorks process and the growth during the current build
    (after mark_memory). SOLIDWORKS_MCP_MEMORY_RAM_SHARE, SOLIDWORKS_MCP_MEMORY_GROWTH_GB and
    SOLIDWORKS_MCP_MEMORY_REBUILD_GROWTH_MB override the defaults. app (on the STA only): count the
    open documents first; the growth they explain (SOLIDWORKS_MCP_MEMORY_PER_DOCUMENT_GB each, 0.6) is
    not a growth warning (R10), and the action names them. auto_restart_above_gb and auto_restart_source:
    the limit of the automatic restart before a build in force and where it comes from (auto_restart_limit).
    """
    if app is not None:
        note_documents(app)
    try:
        processes = solidworks_processes()
    except OSError:
        return None
    if not processes:
        return None
    private = [process_private_bytes(p['pid']) or 0 for p in processes]
    total = sum(private)
    for process, value in zip(processes, private):
        _baseline.setdefault(process['pid'], value)
    growth = total - sum(_baseline.get(p['pid'], v) for p, v in zip(processes, private))
    state = {'solidworks_private_gb': round(total / 2**30, 2),
             'growth_since_start_gb': round(growth / 2**30, 2)}
    documents = _documents.get('count')
    per_document = _setting('SOLIDWORKS_MCP_MEMORY_PER_DOCUMENT_GB', MEMORY_PER_DOCUMENT_GB)
    if documents is not None:
        state['open_documents'] = documents
    if _mark.get('bytes') is not None:
        state['growth_this_build_mb'] = round((total - _mark['bytes']) / 2**20)
    ram = physical_memory()
    if ram:
        state['physical_memory_gb'] = round(ram / 2**30, 1)
        state['share_of_physical'] = round(total / ram, 3)
    commit = commit_memory()
    if commit:
        state.update(commit_available_gb=round(commit[0] / 2**30, 2), commit_limit_gb=round(commit[1] / 2**30, 2))
    limit, source = auto_restart_limit()
    state.update(auto_restart_above_gb=limit, auto_restart_source=source)
    reasons = []
    if commit and commit[0] < MEMORY_WARNING_SHARE * commit[1]:
        reasons.append('commit_headroom')
    if state['solidworks_private_gb'] > MEMORY_WARNING_GB:
        reasons.append('absolute')
    if ram and total > _setting('SOLIDWORKS_MCP_MEMORY_RAM_SHARE', MEMORY_RAM_SHARE) * ram:
        reasons.append('share_of_physical')
    # Open documents explain part of the growth (all open ones are counted: the share of those already open at the
    # baseline is not known, and the absolute, physical and commit thresholds still catch real pressure).
    explained = (documents or 0) * per_document * 2**30
    if growth - explained > _setting('SOLIDWORKS_MCP_MEMORY_GROWTH_GB', MEMORY_GROWTH_GB) * 2**30:
        reasons.append('growth_since_start')
    if state.get('growth_this_build_mb', 0) > _setting('SOLIDWORKS_MCP_MEMORY_REBUILD_GROWTH_MB',
                                                        MEMORY_REBUILD_GROWTH_MB):
        reasons.append('growth_this_build')
    if reasons:
        state['warning'] = 'SOLIDWORKS_MEMORY_HIGH'
        state['reasons'] = reasons
        if documents and documents > 1:
            state['action'] = (f'SolidWorks holds {documents} open documents (about {per_document:g} GB each) and a '
                               'lot of committed memory: close the documents not needed (expert_tools '
                               'close_document) first; if it stays high, run expert_tools restart_solidworks with '
                               'save_unsaved=true (saves the open documents and opens them again) before more '
                               'builds.')
        else:
            automatic = (f'above {limit:g} GB a create or edit restarts it first (auto_restart_above_gb; '
                         f'{AUTO_RESTART_VARIABLE} overrides it)' if limit is not None else
                         f'the automatic restart before a build is off ({AUTO_RESTART_VARIABLE})')
            state['action'] = ('SolidWorks holds a lot of committed memory and will soon show a low-memory dialog. '
                               'Run expert_tools restart_solidworks with save_unsaved=true (saves the open documents '
                               f'and opens them again) before more builds; {automatic}.')
        try:
            # A system short of memory is not SolidWorks holding it; the largest holder is named.
            from .memory_blame import explain
            state = explain(state)
        except Exception:
            pass
    return state


OWN_PROCESS = {'pid': os.getpid(), 'created_at': process_created_at(os.getpid())}


def process_snapshot():
    """Identities and private bytes for benchmark/status; no COM or window messages."""
    try:
        return {'mcp': {**OWN_PROCESS, 'private_bytes': process_private_bytes(OWN_PROCESS['pid'])},
                'solidworks': [{**p, 'private_bytes': process_private_bytes(p['pid'])}
                              for p in solidworks_processes()]}
    except OSError as exc:
        return {'probe_error': str(exc), 'mcp': OWN_PROCESS}


class ProcessEntry(ctypes.Structure):
    _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD),
                ('th32ProcessID', wintypes.DWORD), ('th32DefaultHeapID', ctypes.c_size_t),
                ('th32ModuleID', wintypes.DWORD), ('cntThreads', wintypes.DWORD),
                ('th32ParentProcessID', wintypes.DWORD), ('pcPriClassBase', wintypes.LONG),
                ('dwFlags', wintypes.DWORD), ('szExeFile', wintypes.WCHAR * 260)]


def process_parents():
    """{pid: pid of the process that started it} of every running process; empty when the table cannot be read."""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot, parents = kernel.CreateToolhelp32Snapshot(2, 0), {}
    if snapshot == ctypes.c_void_p(-1).value:
        return parents
    try:
        entry = ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        present = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while present:
            parents[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            present = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    return parents


def solidworks_processes():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
    if snapshot == ctypes.c_void_p(-1).value:
        raise OSError(ctypes.get_last_error(), 'Cannot enumerate process identities')
    result = []
    try:
        entry = ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        present = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while present:
            if entry.szExeFile.lower() == 'sldworks.exe':
                handle = kernel.OpenProcess(0x1000, False, entry.th32ProcessID)
                if not handle:
                    raise OSError(ctypes.get_last_error(), 'Cannot verify SolidWorks process')
                try:
                    times = [wintypes.FILETIME() for _ in range(4)]
                    if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                        raise OSError(ctypes.get_last_error(), 'Cannot verify process creation time')
                    ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
                    result.append({'pid': entry.th32ProcessID,
                                   'created_at': ticks / 1e7 - 11644473600})
                finally:
                    kernel.CloseHandle(handle)
            present = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    return sorted(result, key=lambda item: item['pid'])
