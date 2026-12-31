"""Who holds the memory when Windows runs short of it; no COM.

SOLIDWORKS_MEMORY_HIGH came because the whole system was short of memory and advised closing documents
and restarting SolidWorks, which held 1 GB; the MCP server itself held 6.2 GB, five idle servers 1.6 GB each. When the
commit headroom is the only reason, the largest holder is named and the advice is about that one.
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

SERVER_HIGH_GB = 2.         # server_memory advises a restart of the server above this, its caches aside
RELIEVE_MB = 64.            # draft caches smaller than this are left alone


def process_table():
    """[(pid, program name)] of the running processes (Toolhelp snapshot)."""
    class Entry(ctypes.Structure):
        _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD), ('th32ProcessID', wintypes.DWORD),
                    ('th32DefaultHeapID', ctypes.c_size_t), ('th32ModuleID', wintypes.DWORD),
                    ('cntThreads', wintypes.DWORD), ('th32ParentProcessID', wintypes.DWORD),
                    ('pcPriClassBase', wintypes.LONG), ('dwFlags', wintypes.DWORD), ('szExeFile', wintypes.WCHAR * 260)]
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
    if snapshot == ctypes.c_void_p(-1).value:
        return []
    found = []
    try:
        entry = Entry()
        entry.dwSize = ctypes.sizeof(entry)
        present = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while present:
            found.append((int(entry.th32ProcessID), str(entry.szExeFile)))
            present = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    return found


def holders():
    """Private GB of this server, of SolidWorks, of the other Python processes and of the largest other program."""
    from .session_identity import process_private_bytes
    own, totals, count = os.getpid(), {}, {}
    for pid, name in process_table():
        size = process_private_bytes(pid) if pid else None
        if not size:
            continue
        key = 'server' if pid == own else name.lower().rsplit('.exe', 1)[0]
        totals[key] = totals.get(key, 0) + size
        count[key] = count.get(key, 0) + 1
    python = totals.pop('python', 0) + totals.pop('pythonw', 0)
    server, solidworks = totals.pop('server', 0), totals.pop('sldworks', 0)
    other = max(totals.items(), key=lambda item: item[1], default=(None, 0))
    return {'server_gb': round(server / 2**30, 2), 'solidworks_gb': round(solidworks / 2**30, 2),
            'other_python_gb': round(python / 2**30, 2),
            'other_python_processes': count.get('python', 0) + count.get('pythonw', 0),
            'largest_other': other[0], 'largest_other_gb': round(other[1] / 2**30, 2)}


def blame(held, freed_mb=0.):
    """('server' | 'other_servers' | 'solidworks' | 'other', the advice) for a system short of memory."""
    sizes = {'server': held['server_gb'], 'other_servers': held['other_python_gb'],
             'solidworks': held['solidworks_gb'], 'other': held['largest_other_gb']}
    who = max(sizes, key=lambda key: sizes[key])
    if who == 'solidworks':
        return who, None                 # solidworks_memory has the advice about SolidWorks
    rest = f"SolidWorks holds {held['solidworks_gb']:g} GB: restarting it would not help"
    if who == 'server':
        text = f"the MCP server itself holds {held['server_gb']:g} GB; {rest}. "
        text += (f'Its draft caches ({freed_mb:.0f} MB) were emptied just now. ' if freed_mb else '')
        text += ('expert_tools server_memory lists what it holds; a new client session starts a fresh server')
    elif who == 'other_servers':
        text = (f"{held['other_python_processes']} other Python processes hold {held['other_python_gb']:g} GB, idle "
                f'servers of other client sessions among them; {rest}. Close the client sessions not needed')
    else:
        text = (f"{held['largest_other']} holds {held['largest_other_gb']:g} GB, more than SolidWorks and the server; "
                f'{rest}. Tell the user')
    return who, 'Windows is short of committed memory: ' + text


def relieve(minimum_mb=RELIEVE_MB):
    """Empty the draft caches of this process when they hold something worth it; MB freed."""
    from ..cache_budget import clear_drafts, held_bytes
    if held_bytes() < minimum_mb * 2**20:
        return 0.
    return round(clear_drafts() / 2**20, 1)


def explain(state):
    """The state of solidworks_memory with the real holder of the memory, when only the headroom of the system is
    short: warning SYSTEM_MEMORY_LOW, holders, and an action about the one that holds most."""
    if state.get('reasons') != ['commit_headroom']:
        return state
    freed = relieve()
    held = holders()
    who, action = blame(held, freed)
    state.update(holders=held, **({'server_caches_freed_mb': freed} if freed else {}))
    if action:
        state.update(warning='SYSTEM_MEMORY_LOW', held_by=who, action=action)
    return state
