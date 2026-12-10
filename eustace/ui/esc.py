"""ESC detection while Eustace works."""

import ctypes
from ctypes import wintypes
import msvcrt

import eustace.agent.skills  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import toolset, ui

# --- ESC detection: peek the console input buffer without consuming typed-ahead text ---
toolset.desktop._kernel32.GetStdHandle.restype = wintypes.HANDLE
toolset.desktop._kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
toolset.desktop._kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
toolset.desktop._kernel32.GetConsoleMode.restype = wintypes.BOOL
toolset.desktop._kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
toolset.desktop._kernel32.SetConsoleMode.restype = wintypes.BOOL
toolset.desktop._kernel32.GetNumberOfConsoleInputEvents.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
toolset.desktop._kernel32.FlushConsoleInputBuffer.argtypes = [wintypes.HANDLE]

_STD_INPUT_HANDLE = wintypes.DWORD(-10 & 0xFFFFFFFF)
_KEY_EVENT = 0x0001
_VK_ESCAPE = 0x1B


class _KeyEventRecord(ctypes.Structure):
    _fields_ = [
        ("bKeyDown", wintypes.BOOL),
        ("wRepeatCount", wintypes.WORD),
        ("wVirtualKeyCode", wintypes.WORD),
        ("wVirtualScanCode", wintypes.WORD),
        ("UnicodeChar", wintypes.WCHAR),
        ("dwControlKeyState", wintypes.DWORD),
    ]


class _EventUnion(ctypes.Union):
    _fields_ = [("KeyEvent", _KeyEventRecord), ("_raw", ctypes.c_byte * 16)]


class _InputRecord(ctypes.Structure):
    _fields_ = [("EventType", wintypes.WORD), ("Event", _EventUnion)]


toolset.desktop._kernel32.PeekConsoleInputW.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(_InputRecord), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)
]


def check_user_abort():
    """Raises KeyboardInterrupt if ESC is waiting in the console input buffer (or was pressed in the full-screen view)."""
    if ui.screen.SCREEN is not None:
        ui.screen.SCREEN.check_abort()
        return
    try:
        handle = toolset.desktop._kernel32.GetStdHandle(_STD_INPUT_HANDLE)
        pending = wintypes.DWORD(0)
        if not toolset.desktop._kernel32.GetNumberOfConsoleInputEvents(handle, ctypes.byref(pending)) or pending.value == 0:
            return
        records = (_InputRecord * pending.value)()
        read = wintypes.DWORD(0)
        if not toolset.desktop._kernel32.PeekConsoleInputW(handle, records, pending.value, ctypes.byref(read)):
            return
        for i in range(read.value):
            rec = records[i]
            key = rec.Event.KeyEvent
            if rec.EventType == _KEY_EVENT and key.bKeyDown and key.wVirtualKeyCode == _VK_ESCAPE:
                toolset.desktop._kernel32.FlushConsoleInputBuffer(handle)
                raise KeyboardInterrupt("Aborted via ESC key")
    except KeyboardInterrupt:
        raise
    except Exception:
        while msvcrt.kbhit():
            if msvcrt.getch() == b"\x1b":
                raise KeyboardInterrupt("Aborted via ESC key")
