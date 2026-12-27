"""The star font in Windows Terminal: its settings fragment and whether the font applies."""

import ctypes
from ctypes import wintypes
import json
import os

import eustace.install.font  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import install

# --- The star in Windows Terminal ---
# Windows Terminal draws its own tabs, so a program inside one can neither switch the font nor read it. What an
# app may do is leave a settings file ("fragment") in the user's own folder, and Terminal takes the font for its
# PowerShell profiles from it the next time it is opened. Eustace leaves that file when it runs in Windows
# Terminal with the font installed, and removes it with the font.
# The star is then switched on only when everything says the tab is drawn with the font: the tab's profile is one
# the file names, the user's own Terminal settings do not give it another font, and every Windows Terminal that is
# running was opened after the file was written. Anything unknown counts as no, because a star drawn in another
# font is an empty box.
WT_FRAGMENT_APP = "Eustace"
WT_FRAGMENT_FILE = "eustace.json"
WT_PROFILES = {"61c54bbd-c2c6-5271-96e7-009a87ff44bf": "Windows PowerShell",   # the ids Windows Terminal gives them
               "574e775e-4f2a-5b96-ac1e-a2962a402336": "PowerShell"}
_WT_PACKAGES = ("Microsoft.WindowsTerminal_8wekyb3d8bbwe", "Microsoft.WindowsTerminalPreview_8wekyb3d8bbwe")
_WT_EXE = "WindowsTerminal.exe"
WT_FONT_NOTE = (f"[dim]Windows Terminal will draw its PowerShell tabs in {install.font.STAR_FONT_FAMILY} from the next time it is opened, "
                "so the bow tie can show while Eustace works. To undo it:  eustace --remove-font[/dim]")
_WT_STAR: dict = {}   # what _wt_star_reason found; a tab's terminal cannot change while Eustace runs in it


def _local_appdata() -> str:
    return os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")


def _in_windows_terminal() -> bool:
    return bool(os.environ.get("WT_SESSION"))


def _wt_profile() -> str:
    """The id of the Windows Terminal profile this tab was opened with ("" when it is not known), written the
    way WT_PROFILES writes ids."""
    return (os.environ.get("WT_PROFILE_ID") or "").strip().strip("{}").lower() if _in_windows_terminal() else ""


def _wt_fragment_path() -> str:
    return os.path.join(_local_appdata(), "Microsoft", "Windows Terminal", "Fragments", WT_FRAGMENT_APP, WT_FRAGMENT_FILE)


def _wt_fragment_text() -> str:
    profiles = [{"updates": "{" + guid + "}", "font": {"face": install.font.STAR_FONT_FAMILY}} for guid in WT_PROFILES]
    return json.dumps({"profiles": profiles}, indent=2) + "\n"


def _wt_fragment_in_place() -> bool:
    try:
        with open(_wt_fragment_path(), encoding="utf-8") as f:
            return f.read() == _wt_fragment_text()
    except (OSError, ValueError):
        return False


def _sync_wt_fragment() -> bool:
    """Leaves the settings file for Windows Terminal when Eustace runs in one and the font is installed. A file
    that is already right is not written again: its date is how the star knows which windows have read it.
    Returns whether the file is in place. Never raises."""
    try:
        if not _in_windows_terminal() or install.font._star_opted_out() or install.font._font_removed_mark() or not os.path.isfile(install.font._user_font_path()):
            return False
        if _wt_fragment_in_place():
            return True
        path = _wt_fragment_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".part", "w", encoding="utf-8", newline="\n") as f:
            f.write(_wt_fragment_text())
        os.replace(path + ".part", path)
        _WT_STAR["wrote"] = True   # said once, when the window opens (_session)
        install.font._LOG.info("Wrote %s: Windows Terminal uses %s for its PowerShell profiles the next time it is opened.",
                  path, install.font.STAR_FONT_FAMILY)
        return True
    except Exception as e:
        install.font._LOG.warning("The font could not be set for Windows Terminal: %s: %s", type(e).__name__, e)
        return False


def _remove_wt_fragment() -> bool:
    """Deletes the settings file and its folder (Eustace's own; the Fragments folder above it is shared with
    other apps and stays). Returns whether there was one. Windows Terminal would otherwise go on asking for a
    font that is gone."""
    path = _wt_fragment_path()
    try:
        there = os.path.isfile(path)
        for leftover in (path, path + ".part"):
            if os.path.isfile(leftover):
                os.remove(leftover)
        if os.path.isdir(os.path.dirname(path)) and not os.listdir(os.path.dirname(path)):
            os.rmdir(os.path.dirname(path))
        return there
    except OSError as e:
        install.font._LOG.warning("Could not remove %s: %s", path, e)
        return False


def _json_with_comments(text: str):
    """Windows Terminal's settings.json as data. It may hold // and /* */ comments and a comma before a closing
    bracket, neither of which json reads. None when it still cannot be read."""
    kept: list[str] = []   # whole strings, and single characters from outside them
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            kept.append(text[i:j + 1])
            i = j + 1
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            if c in "]}":
                k = len(kept) - 1
                while k >= 0 and kept[k].isspace():
                    k -= 1
                if k >= 0 and kept[k] == ",":
                    del kept[k]
            kept.append(c)
            i += 1
    try:
        return json.loads("".join(kept))
    except ValueError:
        return None


def _wt_settings_files() -> list[str]:
    """The settings.json of every Windows Terminal this user has (the Store app, its Preview, and a copy that
    was unpacked rather than installed). Which of them draws this tab cannot be told, so all are read."""
    local = _local_appdata()
    paths = [os.path.join(local, "Packages", package, "LocalState", "settings.json") for package in _WT_PACKAGES]
    paths.append(os.path.join(local, "Microsoft", "Windows Terminal", "settings.json"))
    return [p for p in paths if os.path.isfile(p)]


def _wt_user_font(settings, guid: str) -> tuple[str | None, bool]:
    """(the font face the user's own settings give this profile, whether they switched Eustace's file off).
    The face is "" when the settings leave the font alone, and None when they cannot be made sense of."""
    if not isinstance(settings, dict):
        return None, False
    disabled = settings.get("disabledProfileSources")
    off = isinstance(disabled, list) and any(isinstance(d, str) and d.lower() == WT_FRAGMENT_APP.lower() for d in disabled)
    profiles = settings.get("profiles", {})
    if isinstance(profiles, list):
        defaults, entries = {}, profiles
    elif isinstance(profiles, dict):
        defaults, entries = profiles.get("defaults", {}), profiles.get("list", [])
    else:
        return None, off
    if not isinstance(defaults, dict) or not isinstance(entries, list):
        return None, off

    def face(entry: dict) -> str | None:
        font = entry.get("font", {})
        if not isinstance(font, dict):
            return None
        value = font.get("face") or entry.get("fontFace") or ""
        return value.strip() if isinstance(value, str) else None

    mine = [e for e in entries if isinstance(e, dict) and str(e.get("guid", "")).strip().strip("{}").lower() == guid]
    for entry in mine + [defaults]:   # a profile's own font comes before the one for all profiles
        found = face(entry)
        if found is None or found:
            return found, off
    return "", off


class _ProcessEntry32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260)]


def _process_starts(exe: str) -> list[float] | None:
    """When each running process of that program in this logon session was started, in seconds as file dates
    are counted. None when that could not be found out for every one of them."""
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry32W)]
        k32.Process32FirstW.restype = k32.Process32NextW.restype = wintypes.BOOL
        k32.OpenProcess.argtypes, k32.OpenProcess.restype = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE
        k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k32.GetProcessTimes.restype = wintypes.BOOL
        k32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        k32.ProcessIdToSessionId.restype = wintypes.BOOL
        k32.CloseHandle.argtypes, k32.CloseHandle.restype = [wintypes.HANDLE], wintypes.BOOL

        def session(pid: int) -> int | None:
            found = wintypes.DWORD(0)
            return found.value if k32.ProcessIdToSessionId(pid, ctypes.byref(found)) else None

        here = session(os.getpid())
        snapshot = k32.CreateToolhelp32Snapshot(0x2, 0)   # TH32CS_SNAPPROCESS
        if here is None or not snapshot or snapshot == wintypes.HANDLE(-1).value:   # INVALID_HANDLE_VALUE
            return None
        starts: list[float] = []
        try:
            entry = _ProcessEntry32W()
            entry.dwSize = ctypes.sizeof(entry)
            more = k32.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                if entry.szExeFile.lower() == exe.lower() and session(entry.th32ProcessID) == here:
                    handle = k32.OpenProcess(0x1000, False, entry.th32ProcessID)   # PROCESS_QUERY_LIMITED_INFORMATION
                    if not handle:
                        return None
                    try:
                        made, ended, kernel, user = (wintypes.FILETIME() for _ in range(4))
                        if not k32.GetProcessTimes(handle, *(ctypes.byref(t) for t in (made, ended, kernel, user))):
                            return None
                        ticks = (made.dwHighDateTime << 32) | made.dwLowDateTime   # 100 ns steps since 1601
                        starts.append(ticks / 1e7 - 11644473600)
                    finally:
                        k32.CloseHandle(handle)
                more = k32.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snapshot)
        return starts
    except Exception:
        return None


def _wt_star_reason() -> tuple[bool, str]:
    """(whether this Windows Terminal tab is drawn with the star's font, why), found out once per run."""
    if "found" not in _WT_STAR:
        try:
            _WT_STAR["found"] = _wt_font_applies()
        except Exception as e:
            _WT_STAR["found"] = (False, f"Windows Terminal's font could not be checked ({type(e).__name__})")
    return _WT_STAR["found"]


def _wt_font_applies() -> tuple[bool, str]:
    by_hand = f'set its font to {install.font.STAR_FONT_FAMILY} and add "star": "on" to config.json'
    guid = _wt_profile()
    if not guid:
        return False, f"this terminal's font cannot be checked; {by_hand}"
    if not os.path.isfile(install.font._user_font_path()) or not install.font._same_path(install.font._registered_font_path(), install.font._user_font_path()):
        return False, f"{install.font.STAR_FONT_FAMILY} is not installed; run  eustace --install-font  and open Windows Terminal again"
    files = _wt_settings_files()
    if not files:
        return False, f"Windows Terminal's settings were not found; {by_hand}"
    faces = []
    for path in files:
        try:
            with open(path, encoding="utf-8-sig") as f:
                face, off = _wt_user_font(_json_with_comments(f.read()), guid)
        except (OSError, ValueError):
            face, off = None, False
        if face is None:
            return False, f"Windows Terminal's settings could not be read; {by_hand}"
        if face and face.lower() != install.font.STAR_FONT_FAMILY.lower():
            return False, (f"your Windows Terminal settings give this profile the font {face}; change it to "
                           f"{install.font.STAR_FONT_FAMILY} there to see the bow tie")
        if off and not face:
            return False, f"Eustace's font setting is switched off in Windows Terminal's settings; {by_hand}"
        faces.append(face)
    if all(faces):
        return True, f"your Windows Terminal settings give this profile the font {install.font.STAR_FONT_FAMILY}"
    if guid not in WT_PROFILES:
        return False, f"Eustace sets the font for Windows Terminal's PowerShell profiles only; for this one, {by_hand}"
    reopen = "close every Windows Terminal window and open it again to see the bow tie"
    if not _wt_fragment_in_place():
        return False, f"the font is not set for Windows Terminal yet; start Eustace again, then {reopen}"
    try:
        written = os.stat(_wt_fragment_path()).st_mtime
    except OSError:
        return False, f"the font is not set for Windows Terminal yet; {reopen}"
    starts = _process_starts(_WT_EXE)
    if not starts:
        return False, f"it could not be told when Windows Terminal was opened; {by_hand}"
    if min(starts) <= written + 2:
        return False, f"Windows Terminal was open before the font was set for it; {reopen}"
    return True, f"Windows Terminal draws {WT_PROFILES[guid]} tabs with {install.font.STAR_FONT_FAMILY}"
