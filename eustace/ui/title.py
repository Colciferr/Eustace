"""The window title while Eustace runs."""

import atexit
import ctypes
from ctypes import wintypes

import eustace.ui.star  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import toolset

# --- The window title: what the terminal tab (or the console window's title bar) says while Eustace runs ---
# Windows Terminal draws its tab titles in its own interface font, not the console's, so the star there is the
# standard Unicode one (U+2605, which Segoe UI Symbol has), never a glyph from Eustace Mono.
WINDOW_TITLE = "\u2605 Eustace"  # the star is written as an escape: the console never draws it
_TITLE_BUFFER_CHARS = 1024
toolset.desktop._kernel32.GetConsoleTitleW.argtypes = [wintypes.LPWSTR, wintypes.DWORD]
toolset.desktop._kernel32.GetConsoleTitleW.restype = wintypes.DWORD
toolset.desktop._kernel32.SetConsoleTitleW.argtypes = [wintypes.LPCWSTR]
toolset.desktop._kernel32.SetConsoleTitleW.restype = wintypes.BOOL
_TITLE_BEFORE: list = []  # the title this window had when Eustace set its own; put back at exit


def _read_console_title() -> str | None:
    """This console's title, or None when there is no console or it cannot be read."""
    try:
        buffer = ctypes.create_unicode_buffer(_TITLE_BUFFER_CHARS)
        return buffer.value if toolset.desktop._kernel32.GetConsoleTitleW(buffer, _TITLE_BUFFER_CHARS) else None
    except Exception:
        return None


def _set_console_title(title: str) -> bool:
    """Sets this console's title. In Windows Terminal it becomes the tab's title, unless the profile has
    "suppressApplicationTitle" on."""
    try:
        return bool(toolset.desktop._kernel32.SetConsoleTitleW(title))
    except Exception:
        return False


def _adopt_window_title() -> bool:
    """Titles the window WINDOW_TITLE for as long as Eustace runs, remembering the title it had. Returns whether it
    set it. Calling it again (after a command Eustace ran may have retitled the window) only sets the title."""
    if _TITLE_BEFORE:
        return _set_console_title(WINDOW_TITLE)
    before = _read_console_title()
    if before is None or not _set_console_title(WINDOW_TITLE):
        return False
    _TITLE_BEFORE.append(before)
    return True


def _restore_window_title() -> None:
    """Puts back the title the window had before _adopt_window_title, if it set one."""
    while _TITLE_BEFORE:
        _set_console_title(_TITLE_BEFORE.pop())


atexit.register(_restore_window_title)
