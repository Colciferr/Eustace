"""The mark that moves while Eustace works, and this console window's font. The mark was a star until 3.15.0 and
is now the bow tie of Eustace's cat; the setting is still called "star", and so are the names here."""

import atexit
import ctypes
from ctypes import wintypes
import os

import eustace.agent.calls  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, install, security, toolset, ui

# --- The "Thinking..." animation, a bow tie that turns and bounces, drawn with glyphs only the Eustace Mono font has ---
# glyph = STAR_BASE + width index * len(STAR_HEIGHTS) + height index. These three constants are repeated in
# tools/build_star_font.py, which draws the glyphs; tests/test_star.py holds the two copies and the font together.
STAR_BASE = 0xE900
STAR_WIDTHS = (7, 5, 3, 1)                 # pixel widths: face on, turning, turning, edge on
STAR_HEIGHTS = (0, 2, 4, 5)                # pixels above the baseline
_STAR_SPIN = (0, 1, 2, 3, 2, 1)            # width index per frame. Half a turn; on a symmetric star it reads as whole
_STAR_BOUNCE = (0, 1, 2, 3, 3, 2, 1, 0)    # height index per frame. Out of step with the spin: repeats every 24 frames
STAR_FRAME_SECONDS = 0.1                   # one frame per wake-up of _StreamWorker's wait loop
STAR_IDLE = chr(STAR_BASE)
_STAR: dict = {"on": False, "plain": False}
# The full-screen view is drawn for Eustace Mono. In a classic console window with any other font, these eight
# characters are missing from the window's font; Windows then borrows them from another font whose lines sit
# elsewhere in the cell, so a box's rounded corners no longer meet its sides. Each has a stand-in that every
# console font has had since the DOS character set.
_PLAIN_SYMBOLS = str.maketrans({"╭": "┌", "╮": "┐", "╰": "└", "╯": "┘", "━": "─", "❯": ">", "✓": "√", "▸": ">"})
_STD_OUTPUT_HANDLE = wintypes.DWORD(-11 & 0xFFFFFFFF)


class _ConsoleFontInfoEx(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.ULONG), ("nFont", wintypes.DWORD), ("dwFontSize", wintypes._COORD),
                ("FontFamily", wintypes.UINT), ("FontWeight", wintypes.UINT), ("FaceName", wintypes.WCHAR * 32)]


toolset.desktop._kernel32.GetCurrentConsoleFontEx.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(_ConsoleFontInfoEx)]
toolset.desktop._kernel32.GetCurrentConsoleFontEx.restype = wintypes.BOOL
toolset.desktop._kernel32.SetCurrentConsoleFontEx.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(_ConsoleFontInfoEx)]
toolset.desktop._kernel32.SetCurrentConsoleFontEx.restype = wintypes.BOOL
_FIXED_TRUETYPE_FONT = 0x36  # FF_MODERN | TMPF_VECTOR | TMPF_TRUETYPE
_CONSOLE_FONT_BEFORE: list = []  # the font this window had when Eustace switched it; put back at exit
toolset.desktop._kernel32.GetConsoleWindow.argtypes = []
toolset.desktop._kernel32.GetConsoleWindow.restype = wintypes.HWND
toolset.desktop._user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
toolset.desktop._user32.GetClassNameW.restype = ctypes.c_int
_CLASSIC_CONSOLE_WINDOW = "ConsoleWindowClass"


def star_frame(n: int) -> str:
    """The character for frame n of the thinking animation."""
    return chr(STAR_BASE + _STAR_SPIN[n % len(_STAR_SPIN)] * len(STAR_HEIGHTS) + _STAR_BOUNCE[n % len(_STAR_BOUNCE)])


def _accent() -> str:
    """The color of the startup banner's border; the star uses the same one."""
    return "red" if security.permissions.ELEVATED else "yellow" if core.env.DEV_MODE else "cyan"


def get_star_mode() -> str:
    """config.json "star": "auto" (default: on when this console's font is Eustace Mono), "on" or "off"."""
    value = core.config._read_config().get("star", "auto")
    value = value.strip().lower() if isinstance(value, str) else ""
    return value if value in ("auto", "on", "off") else "auto"


def _read_console_font():
    """This console window's font as Windows describes it, or None when it cannot be read."""
    try:
        info = _ConsoleFontInfoEx()
        info.cbSize = ctypes.sizeof(info)
        if toolset.desktop._kernel32.GetCurrentConsoleFontEx(toolset.desktop._kernel32.GetStdHandle(_STD_OUTPUT_HANDLE), False, ctypes.byref(info)):
            return info
    except Exception:
        pass
    return None


def _set_console_font(info) -> bool:
    """Asks this console window to draw with the given font. The change lasts for the window's session only;
    nothing is saved to the shortcut or the user's console defaults."""
    try:
        return bool(toolset.desktop._kernel32.SetCurrentConsoleFontEx(toolset.desktop._kernel32.GetStdHandle(_STD_OUTPUT_HANDLE), False, ctypes.byref(info)))
    except Exception:
        return False


def _console_font_face() -> str:
    """The font this console window draws with ("" when it cannot be read)."""
    info = _read_console_font()
    return info.FaceName if info is not None else ""


def _console_window_class() -> str:
    """The window class of this console's window ("" when there is none or it cannot be read)."""
    try:
        name = ctypes.create_unicode_buffer(64)
        window = toolset.desktop._kernel32.GetConsoleWindow()
        return name.value if window and toolset.desktop._user32.GetClassNameW(window, name, 64) else ""
    except Exception:
        return ""


def _console_is_hosted() -> bool:
    """True when another program draws this console (Windows Terminal, VS Code, ConEmu). The font Windows
    reports for such a console is not the one on screen, so it proves nothing about the star's glyphs."""
    if any(os.environ.get(v) for v in ("WT_SESSION", "TERM_PROGRAM", "ConEmuPID")):
        return True
    # A hosted console has a window too ("PseudoConsoleWindow"), and Windows even reports it as visible, so only
    # the classic console's own window class counts. Anything unrecognized is treated as hosted.
    return _console_window_class() != _CLASSIC_CONSOLE_WINDOW


def _adopt_star_font() -> bool:
    """Switches this console window to the star's font, at the size it had, for as long as Eustace runs.
    Only a classic console window can be switched, only when the font is installed, and never when the star
    is off. If the window ends up with any other font, the old one is put back. Returns whether it switched."""
    if get_star_mode() == "off" or not ui.widgets._ui_enabled() or _console_is_hosted() or not os.path.isfile(install.font._user_font_path()):
        return False
    before = _read_console_font()
    if before is None:
        return False
    if before.FaceName == install.font.STAR_FONT_FAMILY:
        # The window's own setting is the star font. If the font was only loaded a moment ago the window opened
        # without it and is showing Windows' substitute, so it is asked for the same font again.
        if install.font._FONT_FRESH["loaded"]:
            _set_console_font(before)
        return False
    wanted = _ConsoleFontInfoEx()
    wanted.cbSize = ctypes.sizeof(wanted)
    wanted.dwFontSize.Y = before.dwFontSize.Y  # same height; the width follows from the font
    wanted.FontFamily, wanted.FontWeight, wanted.FaceName = _FIXED_TRUETYPE_FONT, before.FontWeight or 400, install.font.STAR_FONT_FAMILY
    after = _read_console_font() if _set_console_font(wanted) else None
    if after is not None and after.FaceName == install.font.STAR_FONT_FAMILY:
        _CONSOLE_FONT_BEFORE[:] = [before]
        return True
    _set_console_font(before)  # the console accepts a name it cannot use and picks something else
    install.font._LOG.warning("This window did not take the font %s (it reported %r); the bow tie is off.",
                 install.font.STAR_FONT_FAMILY, after.FaceName if after is not None else "nothing")
    return False


def _restore_console_font() -> None:
    """Puts back the font the window had before _adopt_star_font, if it switched."""
    while _CONSOLE_FONT_BEFORE:
        _set_console_font(_CONSOLE_FONT_BEFORE.pop())


atexit.register(_restore_console_font)
