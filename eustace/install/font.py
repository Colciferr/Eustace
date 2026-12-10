"""The star font: installing and removing it for this account."""

import contextlib
import ctypes
from ctypes import wintypes
import hashlib
import io
import json
import logging
import os
import shutil
import winreg

import eustace.install.update  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, install

# --- The star font (eustace --install-font / --remove-font) ---
# The star on the "Thinking..." line is drawn with sixteen glyphs that only this font has: a
# console cell shows one character, and no standard character can turn or move inside its cell. The font is
# Cascadia Mono plus those glyphs (tools/build_star_font.py, license in fonts/OFL.txt). Installing it is the
# user's choice and needs no admin rights; without it Eustace looks exactly as it did before.
STAR_FONT_FAMILY = "Eustace Mono"
STAR_FONT_FILE = "EustaceMono-Regular.ttf"   # the file as shipped; an installed copy has the font's hash in its name
SHIPPED_FONT_PATH = os.path.join(install.update._share_root(), STAR_FONT_FILE)
_FONT_REG_KEY = r"Software\Microsoft\Windows NT\CurrentVersion\Fonts"
_FONT_REG_VALUE = f"{STAR_FONT_FAMILY} (TrueType)"
_HWND_BROADCAST, _WM_FONTCHANGE, _SMTO_ABORTIFHUNG = 0xFFFF, 0x001D, 0x0002
_FONT_REMOVED_MARK = "star-font-removed"   # written by --remove-font: starts leave the font alone until an install
_FONT_FRESH = {"loaded": False}            # set when this run had to install or load the font
_FONT_TAGS: dict = {}
_LOG = logging.getLogger("eustace")


def _star_font_source() -> str | None:
    """The font file that came with this install, or the one in a source checkout."""
    for path in (SHIPPED_FONT_PATH, os.path.join(os.path.dirname(os.path.abspath(core.base.CLI_FILE)), "fonts", STAR_FONT_FILE)):
        if os.path.isfile(path):
            return path
    return None


def _user_font_dir() -> str:
    """Where Windows keeps fonts installed for one user (the "Install" button in Explorer puts them here)."""
    local = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(local, "Microsoft", "Windows", "Fonts")


def _font_tag(path: str) -> str:
    """Eight hex digits that name one build of the font ("" when the file cannot be read)."""
    try:
        info = os.stat(path)
        key = (path, info.st_size, info.st_mtime_ns)
        if key not in _FONT_TAGS:
            with open(path, "rb") as f:
                _FONT_TAGS[key] = hashlib.sha256(f.read()).hexdigest()[:8]
        return _FONT_TAGS[key]
    except OSError:
        return ""


def _user_font_path() -> str:
    """Where this version's font is installed for the user. The name carries the font's hash, because Windows
    keeps a loaded font file locked: a changed font could never be copied over the old one (2.4.0 and earlier
    tried, and every install after the font changed ended in "permission denied"). A new build of the font is
    a new file beside the old one, and the old one is deleted once nothing has it open."""
    stem, ext = os.path.splitext(STAR_FONT_FILE)
    source = _star_font_source()
    tag = _font_tag(source) if source else ""
    return os.path.join(_user_font_dir(), f"{stem}-{tag}{ext}" if tag else STAR_FONT_FILE)


def _installed_font_files() -> list[str]:
    """Every copy of the font in the user's font folder, whichever build it is."""
    stem, ext = os.path.splitext(STAR_FONT_FILE.lower())
    folder = _user_font_dir()
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    return sorted(os.path.join(folder, n) for n in names if n.lower().startswith(stem) and n.lower().endswith(ext))


def _same_path(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def _registered_font_path() -> str | None:
    """The file the user's registry names for the font, or None when the font is not registered."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _FONT_REG_KEY, 0, winreg.KEY_QUERY_VALUE) as key:
            return str(winreg.QueryValueEx(key, _FONT_REG_VALUE)[0])
    except OSError:
        return None


def _announce_font(path: str, add: bool) -> int:
    """Loads (or unloads) the font for this logon session and tells running programs the font list changed.
    Returns how many fonts Windows loaded or unloaded: 0 means it refused. Unloading repeats until Windows has
    nothing left to unload, because every load of the same file counts separately."""
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    change = gdi32.AddFontResourceW if add else gdi32.RemoveFontResourceW
    change.argtypes, change.restype = [wintypes.LPCWSTR], ctypes.c_int
    count = change(path)
    for _ in range(31 if count and not add else 0):
        if not change(path):
            break
    user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                           wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
    user32.SendMessageTimeoutW(_HWND_BROADCAST, _WM_FONTCHANGE, 0, 0, _SMTO_ABORTIFHUNG, 1000, None)
    return count


class _LogFontW(ctypes.Structure):
    _fields_ = ([(n, wintypes.LONG) for n in ("lfHeight", "lfWidth", "lfEscapement", "lfOrientation", "lfWeight")]
                + [(n, wintypes.BYTE) for n in ("lfItalic", "lfUnderline", "lfStrikeOut", "lfCharSet", "lfOutPrecision",
                                                "lfClipPrecision", "lfQuality", "lfPitchAndFamily")]
                + [("lfFaceName", wintypes.WCHAR * 32)])


def _font_family_loaded() -> bool:
    """True when Windows can draw with the font right now. A font file in the user's folder is not enough:
    Windows loads it at logon only if it is registered, and otherwise only when a program asks."""
    try:
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        callback_type = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, wintypes.LPARAM)
        user32.GetDC.argtypes, user32.GetDC.restype = [wintypes.HWND], wintypes.HDC
        user32.ReleaseDC.argtypes, user32.ReleaseDC.restype = [wintypes.HWND, wintypes.HDC], ctypes.c_int
        gdi32.EnumFontFamiliesExW.argtypes = [wintypes.HDC, ctypes.POINTER(_LogFontW), callback_type,
                                              wintypes.LPARAM, wintypes.DWORD]
        gdi32.EnumFontFamiliesExW.restype = ctypes.c_int
        found = []
        wanted = _LogFontW()
        wanted.lfCharSet = 1  # DEFAULT_CHARSET: every character set the face has
        wanted.lfFaceName = STAR_FONT_FAMILY
        dc = user32.GetDC(None)
        try:
            seen = callback_type(lambda *_: found.append(1) or 0)   # 0 stops the listing at the first match
            gdi32.EnumFontFamiliesExW(dc, ctypes.byref(wanted), seen, 0, 0)
        finally:
            user32.ReleaseDC(None, dc)
        return bool(found)
    except Exception:
        return False


def _same_file_bytes(a: str, b: str) -> bool:
    try:
        with open(a, "rb") as fa, open(b, "rb") as fb:
            return fa.read() == fb.read()
    except OSError:
        return False


def _star_opted_out() -> bool:
    """True when config.json says "star": "off": setup and updates then leave the font alone."""
    try:
        with open(os.path.join(install.update._UPDATE_HOME, "config.json"), encoding="utf-8") as f:
            value = json.load(f).get("star")
        return isinstance(value, str) and value.strip().lower() == "off"
    except (OSError, ValueError, AttributeError):
        return False


def _font_removed_mark(write: bool | None = None) -> bool:
    """Whether the user removed the font with --remove-font. write=True records that, write=False forgets it."""
    mark = os.path.join(install.update._UPDATE_HOME, _FONT_REMOVED_MARK)
    try:
        if write:
            os.makedirs(install.update._UPDATE_HOME, exist_ok=True)
            with open(mark, "w", encoding="utf-8") as f:
                f.write(core.base.VERSION + "\n")
        elif write is False and os.path.exists(mark):
            os.unlink(mark)
    except OSError:
        pass
    return os.path.exists(mark)


def _install_star_font(brief: bool = False) -> int:
    """eustace --install-font: puts this version's font into the user's own font folder, registers it under HKCU
    and loads it. An earlier build of the font is unloaded and deleted; it is never written over. Returns the
    exit code. brief is how setup.ps1, an update and every start call it: nothing happens when the user switched
    the star off, and nothing is printed when the font was already in place."""
    if brief and _star_opted_out():
        return 0
    src = _star_font_source()
    if src is None:
        print(f"[!!] The font file is missing from this install (expected {SHIPPED_FONT_PATH}).")
        return 1
    dest = _user_font_path()
    try:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        copied = not _same_file_bytes(src, dest)
        if copied:
            shutil.copyfile(src, dest + ".part")
            os.replace(dest + ".part", dest)
    except OSError as e:
        print(f"[!!] Could not copy the font to {dest} ({e}).\n"
              f"     If a window is using {STAR_FONT_FAMILY}, close it and run  eustace --install-font  again.")
        return 1
    registered = _same_path(_registered_font_path(), dest)
    if not registered:
        try:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _FONT_REG_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, _FONT_REG_VALUE, 0, winreg.REG_SZ, dest)
        except OSError as e:
            print(f"[!!] Copied the font to {dest}, but could not register it for your account ({e}).")
            return 1
    replaced = False
    for old in _installed_font_files():
        if _same_path(old, dest):
            continue
        replaced = True
        _announce_font(old, add=False)
        try:
            os.remove(old)
        except OSError:
            pass  # a window that is still open draws with it; the next start tries again
    loaded = 1
    if copied or not registered or not _font_family_loaded():
        loaded = _announce_font(dest, add=True)
        _FONT_FRESH["loaded"] = bool(loaded)
    _font_removed_mark(write=False)
    for_terminal = install.wtfont._sync_wt_fragment()
    if brief:
        if copied:
            print(f"[ok] Star font installed for your account ({STAR_FONT_FAMILY}). Eustace switches its own window to\n"
                  "     it while it runs and puts your font back when it exits.")
            if replaced:
                print("     Windows that were already open keep the font's previous version until they are closed.")
        return 0
    print(f"[ok] {STAR_FONT_FAMILY} is installed for your account only (no admin rights used):\n     {dest}")
    if not loaded:
        print("[!!] Windows did not load it. A policy on this PC may block fonts that are not installed for all\n"
              "     users; the steps below will show whether it is available.")
    print(
        "\nWhere the star shows:\n"
        "  Windows PowerShell / Command Prompt window: nothing to do. Eustace switches its own window to the\n"
        "    font when it starts and puts your font back when it exits.\n"
        + ("  Windows Terminal, PowerShell tabs: Eustace has set the font for them. Close every Windows Terminal\n"
           "    window and open it again to see the star.\n" if for_terminal else
           "  Windows Terminal, PowerShell tabs: start Eustace in one and it sets the font for them. The star\n"
           "    shows once Windows Terminal has been closed and opened again.\n")
        + f"  Windows Terminal, other tabs: Settings > the profile > Appearance > Font face > {STAR_FONT_FAMILY}, then add\n"
        '    "star": "on"  to config.json in your .eustace folder (Eustace cannot read that terminal\'s font).\n'
        "The font is Cascadia Mono with the star added, so Eustace's window shows that typeface.\n"
        "Inside Eustace, /status says whether the star is on and why. Undo with  eustace --remove-font."
    )
    return 0


def _remove_star_font() -> int:
    """eustace --remove-font: the reverse of --install-font, for every build of the font. Returns the exit code."""
    if install.wtfont._remove_wt_fragment():
        print("[ok] Windows Terminal goes back to its own font the next time it is opened.")
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _FONT_REG_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, _FONT_REG_VALUE)
    except FileNotFoundError:
        pass
    except OSError as e:
        print(f"[!!] Could not remove the font's registration ({e}).")
        return 1
    _font_removed_mark(write=True)  # a file Windows still holds must not bring the font back at the next start
    files = _installed_font_files()
    if not files:
        print(f"[ok] {STAR_FONT_FAMILY} is not installed.")
        return 0
    left = []
    for path in files:
        _announce_font(path, add=False)
        try:
            os.remove(path)
        except OSError as e:
            left.append((path, e))
    if left:
        print(f"[ok] {STAR_FONT_FAMILY} is no longer registered, but its file is still in use ({left[0][1]}).\n"
              "     Close the windows that use it, then delete " + "\n     and ".join(path for path, _ in left))
        return 0
    print(f"[ok] Removed {STAR_FONT_FAMILY}. Windows that still use it keep it until they are closed.\n"
          '     An update installs it again unless config.json in your .eustace folder has  "star": "off".')
    return 0


def _ensure_star_font() -> None:
    """Every start: checks that this version's font is in the user's font folder, registered, the only build
    there, and loaded, and puts right whatever is not. An install from the package index never runs setup.ps1,
    so this is also what installs the font the first time. Left alone when config.json has "star": "off" or the
    user removed the font with --remove-font. Silent, and never stops Eustace from starting; what went wrong is
    written to the log."""
    try:
        if _font_removed_mark():
            return
        src, dest = _star_font_source(), _user_font_path()
        if src is None:
            return
        if (_same_file_bytes(src, dest) and _same_path(_registered_font_path(), dest)
                and len(_installed_font_files()) == 1 and _font_family_loaded()):
            install.wtfont._sync_wt_fragment()
            return
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            code = _install_star_font(brief=True)
        if code != 0:   # "star": "off" is the install's own business: it does nothing then, and says so with 0
            _LOG.warning("The star font could not be installed: %s", " ".join(said.getvalue().split()))
    except Exception as e:
        _LOG.warning("The star font could not be checked: %s: %s", type(e).__name__, e)
