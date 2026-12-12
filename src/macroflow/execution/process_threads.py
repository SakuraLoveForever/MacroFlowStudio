"""Windows thread IDs without collecting unused per-thread CPU times."""
import ctypes
from ctypes import wintypes


class _THREADENTRY32(ctypes.Structure):
    _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD),
                ('th32ThreadID', wintypes.DWORD), ('th32OwnerProcessID', wintypes.DWORD),
                ('tpBasePri', wintypes.LONG), ('tpDeltaPri', wintypes.LONG),
                ('dwFlags', wintypes.DWORD)]


def process_thread_ids(pid: int) -> tuple[int, ...]:
    """Take fresh thread metadata; WinDLL releases the GIL during native calls.

    Complete enumeration before returning so an API failure cannot turn partial
    thread evidence into a desktop ownership decision.
    """
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    for name in ('Thread32First', 'Thread32Next'):
        function = getattr(kernel32, name)
        function.argtypes = [wintypes.HANDLE, ctypes.POINTER(_THREADENTRY32)]
        function.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000004, 0)  # TH32CS_SNAPTHREAD
    if snapshot == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = _THREADENTRY32(dwSize=ctypes.sizeof(_THREADENTRY32))
        available = kernel32.Thread32First(snapshot, ctypes.byref(entry))
        ids = []
        while available:
            if entry.dwSize < _THREADENTRY32.th32OwnerProcessID.offset + ctypes.sizeof(wintypes.DWORD):
                raise ctypes.WinError(13, 'Thread enumeration returned incomplete thread identity')
            if entry.th32OwnerProcessID == pid:
                ids.append(entry.th32ThreadID)
            entry.dwSize = ctypes.sizeof(_THREADENTRY32)
            available = kernel32.Thread32Next(snapshot, ctypes.byref(entry))
        error = ctypes.get_last_error()
        if error != 18:  # ERROR_NO_MORE_FILES is the only successful end of enumeration.
            raise ctypes.WinError(error)
        return tuple(ids)
    finally:
        kernel32.CloseHandle(snapshot)
