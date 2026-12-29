"""A shortcut to Eustace on the desktop and in the Start menu (eustace --shortcut, eustace --remove-shortcut)."""

import ctypes
from ctypes import wintypes
import os
import sys

import eustace.install.startcmd  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, install

# --- The shortcut ---
# Someone who does not live in PowerShell should not have to open it and type a word to get Eustace. The shortcut
# starts this install through its own Python (python.exe -P -m eustace), never through eustace.exe, which some
# PCs refuse to run, and it starts in the Eustace folder in Documents. --window says the console window is Eustace's own, so
# a start that fails waits for Enter before the window, and what it said, is gone. It is made by Windows' own shell-link object, reached
# with ctypes: no PowerShell (whose restricted language mode on a managed PC cannot make COM objects) and no
# compiled package. The first start of an install makes it, once; after that it is the user's to keep or delete.
SHORTCUT_NAME = "Eustace.lnk"
SHORTCUT_ARGUMENTS = "-P -m eustace --window"
SHORTCUT_ABOUT = "Eustace: an AI agent for office work"
# Beside the Start menu's Eustace goes "Fix Eustace": the check of this install (eustace --fix), for the day typing
# "eustace" or the shortcut itself stops working. It runs the same Python, so no rule against eustace.exe stops it.
FIX_SHORTCUT_NAME = "Fix Eustace.lnk"
FIX_SHORTCUT_ARGUMENTS = "-P -m eustace --fix --window"
FIX_SHORTCUT_ABOUT = "Check this PC's Eustace, fix what can be fixed, and write a report"
ICON_FILE = "eustace.ico"
_SHORTCUT_MARK = "shortcut-made"    # in the settings folder: a shortcut was made (or taken away) on purpose once
_CSIDL_PROGRAMS, _CSIDL_DESKTOP = 0x0002, 0x0010   # the account's Start menu programs, the account's desktop
_CLSID_SHELL_LINK = "{00021401-0000-0000-C000-000000000046}"
_IID_SHELL_LINK = "{000214F9-0000-0000-C000-000000000046}"
_IID_PERSIST_FILE = "{0000010B-0000-0000-C000-000000000046}"
# Where each method is in its interface's table, after the three every COM object starts with
_RELEASE, _GET_PATH, _SET_DESCRIPTION, _GET_FOLDER, _SET_FOLDER, _GET_ARGUMENTS, _SET_ARGUMENTS = 2, 3, 7, 8, 9, 10, 11
_SET_ICON, _SET_PATH, _LOAD, _SAVE = 17, 20, 5, 6
NOTICE = {"text": ""}   # what the start screen says, once, after a start made the shortcut


class _Guid(ctypes.Structure):
    _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]


def _guid(text: str) -> _Guid:
    guid = _Guid()
    ole32 = ctypes.windll.ole32
    ole32.CLSIDFromString.argtypes, ole32.CLSIDFromString.restype = [wintypes.LPCWSTR, ctypes.POINTER(_Guid)], ctypes.HRESULT
    ole32.CLSIDFromString(text, ctypes.byref(guid))
    return guid


def _method(pointer, index: int, *argtypes):
    """A method of a COM object, by its place in the object's table. A failure raises OSError."""
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    function = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *argtypes)(table[index])
    return lambda *args: function(pointer, *args)


def _release(pointer) -> None:
    if pointer:
        table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(table[_RELEASE])(pointer)


class _ShellLink:
    """Windows' shell-link object and its file interface, for one "with" block."""

    def __enter__(self):
        ole32 = ctypes.windll.ole32
        ole32.CoInitialize.argtypes, ole32.CoInitialize.restype = [ctypes.c_void_p], ctypes.c_long
        ole32.CoCreateInstance.argtypes = [ctypes.POINTER(_Guid), ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Guid),
                                           ctypes.POINTER(ctypes.c_void_p)]
        ole32.CoCreateInstance.restype = ctypes.HRESULT
        self._initialized = ole32.CoInitialize(None) >= 0   # 1: this thread already had COM, which is as good
        self.link, self.file = ctypes.c_void_p(), ctypes.c_void_p()
        try:
            ole32.CoCreateInstance(ctypes.byref(_guid(_CLSID_SHELL_LINK)), None, 1, ctypes.byref(_guid(_IID_SHELL_LINK)),
                                   ctypes.byref(self.link))   # 1: an object inside this process
            query = _method(self.link, 0, ctypes.POINTER(_Guid), ctypes.POINTER(ctypes.c_void_p))
            query(ctypes.byref(_guid(_IID_PERSIST_FILE)), ctypes.byref(self.file))
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc) -> None:
        _release(self.file)
        _release(self.link)
        self.file = self.link = None
        if self._initialized:
            ctypes.windll.ole32.CoUninitialize()
            self._initialized = False


def _write_link(path: str, program: str, arguments: str, folder: str, icon: str = "", about: str = "") -> None:
    """Writes a shortcut file at path that runs program with arguments, starting in folder. Raises OSError."""
    with _ShellLink() as shell:
        _method(shell.link, _SET_PATH, wintypes.LPCWSTR)(program)
        _method(shell.link, _SET_ARGUMENTS, wintypes.LPCWSTR)(arguments)
        _method(shell.link, _SET_FOLDER, wintypes.LPCWSTR)(folder)
        if about:
            _method(shell.link, _SET_DESCRIPTION, wintypes.LPCWSTR)(about)
        if icon:
            _method(shell.link, _SET_ICON, wintypes.LPCWSTR, ctypes.c_int)(icon, 0)
        _method(shell.file, _SAVE, wintypes.LPCWSTR, wintypes.BOOL)(path, True)


def _read_link(path: str) -> dict:
    """{"program", "arguments", "folder"} of the shortcut file at path. Raises OSError when it cannot be read."""
    with _ShellLink() as shell:
        _method(shell.file, _LOAD, wintypes.LPCWSTR, wintypes.DWORD)(path, 0)
        found = {}
        for name, index, extra, more in (("program", _GET_PATH, (ctypes.c_void_p, wintypes.DWORD), (None, 0)),
                                         ("arguments", _GET_ARGUMENTS, (), ()), ("folder", _GET_FOLDER, (), ())):
            buffer = ctypes.create_unicode_buffer(1024)
            _method(shell.link, index, wintypes.LPWSTR, ctypes.c_int, *extra)(buffer, 1024, *more)
            found[name] = buffer.value
        return found


def _known_folder(csidl: int) -> str:
    """One of the account's own folders, wherever it is kept (the desktop is often inside OneDrive); "" when
    Windows won't say."""
    try:
        buffer = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buffer) == 0:
            return buffer.value
    except Exception:
        pass
    return ""


def _tell_windows() -> None:
    """Has the desktop and the Start menu drawn again after a shortcut was written or removed. Without it a new
    icon can show the picture Windows remembers for an older one, and a removed one can stay until a refresh."""
    try:
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)   # SHCNE_ASSOCCHANGED: icons are read again
    except Exception:
        pass


def _shortcut_paths() -> list[tuple[str, str]]:
    """(where in words, the shortcut's file) for each place a shortcut goes."""
    places = (("your desktop", _known_folder(_CSIDL_DESKTOP)), ("the Start menu", _known_folder(_CSIDL_PROGRAMS)))
    return [(where, os.path.join(folder, SHORTCUT_NAME)) for where, folder in places if folder and os.path.isdir(folder)]


def _icon_path() -> str:
    """The icon that came with this install, or the one in a source folder; "" when there is none (the shortcut
    then shows Python's)."""
    for path in (os.path.join(install.update._share_root(), ICON_FILE),
                 os.path.join(os.path.dirname(os.path.abspath(core.base.CLI_FILE)), "fonts", ICON_FILE)):
        if os.path.isfile(path):
            return path
    return ""


START_FOLDER_NAME = "Eustace"


def _start_folder() -> str:
    """Where a start from the shortcut works: a folder named Eustace in Documents, made here when it is not
    there. All of Documents is often the whole of someone's OneDrive, which is more than a first request should
    reach over. Documents itself when the folder cannot be made, and the account's own folder without Documents."""
    documents = install.startcmd._documents_dir()
    if not documents or not os.path.isdir(documents):
        return os.path.expanduser("~")
    folder = os.path.join(documents, START_FOLDER_NAME)
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        return documents
    return folder if os.path.isdir(folder) else documents


def _is_ours(path: str) -> bool:
    """Whether the shortcut file at path is one Eustace made: a file of the same name that starts something else
    is the user's own and is left alone."""
    try:
        return _read_link(path)["arguments"].strip() in (SHORTCUT_ARGUMENTS, FIX_SHORTCUT_ARGUMENTS)
    except Exception:
        return False


def _is_another_installs(path: str) -> bool:
    """Whether one of Eustace's shortcuts starts another copy of Eustace that is still on this PC. Such a
    shortcut is that copy's: an uninstall of this one leaves it."""
    try:
        return install.startcmd._another_python(_read_link(path)["program"])
    except Exception:
        return False


def _mark(write: bool = False, forget: bool = False) -> bool:
    """Whether a shortcut was made or taken away on purpose before. write=True records that now. forget=True
    (the uninstall) takes the record away: Eustace installed again is a first start again, and makes its shortcut."""
    mark = os.path.join(install.update._UPDATE_HOME, _SHORTCUT_MARK)
    if forget:
        try:
            os.remove(mark)
        except OSError:
            pass
    elif write:
        try:
            os.makedirs(install.update._UPDATE_HOME, exist_ok=True)
            with open(mark, "w", encoding="utf-8") as f:
                f.write(core.base.VERSION + "\n")
        except OSError:
            pass
    return os.path.isfile(mark)


def _make_shortcuts(only_existing: bool = False) -> tuple[list[str], list[str]]:
    """Writes the shortcut in each place, over one of Eustace's own that is there. Returns (where one was written,
    what went wrong). only_existing: the ones that are there are pointed at this install; none is added."""
    made, problems = [], []
    for where, path in _shortcut_paths():
        exists = os.path.lexists(path)
        if (only_existing and not exists) or (exists and not _is_ours(path)):
            if exists and not only_existing:
                problems.append(f"{path} is a shortcut of your own with the same name, so it was left as it is.")
            continue
        try:
            if only_existing and install.font._same_path(_read_link(path)["program"], sys.executable):
                continue   # it starts this install already
            # one that is there keeps the folder it starts in: that is where the person's work has been
            before = (_read_link(path).get("folder") or "") if exists else ""
            _write_link(path, sys.executable, SHORTCUT_ARGUMENTS, before if before and os.path.isdir(before) else _start_folder(),
                        _icon_path(), SHORTCUT_ABOUT)
            made.append(where)
        except Exception as e:
            problems.append(f"Could not write {path} ({type(e).__name__}: {e}).")
    problems.extend(_make_fix_shortcut())
    if made:
        _tell_windows()
    return made, problems


def _fix_shortcut_path() -> str:
    """Where "Fix Eustace" goes: the Start menu, beside Eustace's own shortcut. "" when Windows won't say where."""
    folder = _known_folder(_CSIDL_PROGRAMS)
    return os.path.join(folder, FIX_SHORTCUT_NAME) if folder and os.path.isdir(folder) else ""


def _make_fix_shortcut() -> list[str]:
    """Keeps "Fix Eustace" in the Start menu for as long as Eustace's own shortcut is there, pointed at this
    install. Someone who took Eustace out of their Start menu does not get this one either. Returns what went
    wrong."""
    path = _fix_shortcut_path()
    if not path or not _is_ours(os.path.join(os.path.dirname(path), SHORTCUT_NAME)):
        return []
    try:
        if os.path.lexists(path):
            if not _is_ours(path) or install.font._same_path(_read_link(path)["program"], sys.executable):
                return []   # the user's own file of that name, or ours and current
        _write_link(path, sys.executable, FIX_SHORTCUT_ARGUMENTS, os.path.expanduser("~"), _icon_path(), FIX_SHORTCUT_ABOUT)
    except Exception as e:
        return [f"Could not write {path} ({type(e).__name__}: {e})."]
    return []


def _shortcut_command() -> int:
    """eustace --shortcut. Returns the exit code."""
    if not install.startcmd._on_windows():
        print("--shortcut makes a Windows shortcut; there is nothing for it to do here.")
        return 1
    made, problems = _make_shortcuts()
    _mark(write=True)
    for line in problems:
        print(f"[!!] {line}")
    if made:
        print(f"[ok] Eustace is now on {' and in '.join(made)}. A double click starts it in the Eustace folder in your Documents.\n"
              '     "Fix Eustace" in the Start menu checks this install when something is wrong.\n'
              "     eustace --remove-shortcut takes both away again.")
    elif not problems:
        print("[!!] Windows did not say where your desktop or Start menu is, so no shortcut was made.")
    return 0 if made else 1


def _remove_shortcuts(ours_only: bool = False) -> list[str]:
    """Deletes the shortcuts Eustace made. Returns lines saying what was removed, for --remove-shortcut and
    --uninstall. ours_only (the uninstall): a shortcut that starts another copy of Eustace still on this PC stays."""
    removed = []
    for where, path in _shortcut_paths():
        if os.path.lexists(path) and _is_ours(path) and not (ours_only and _is_another_installs(path)):
            try:
                os.remove(path)
                removed.append(f"[ok] Removed the Eustace shortcut from {where}")
            except OSError as e:
                removed.append(f"[!!] Could not remove {path} ({e}); delete it yourself.")
    fix = _fix_shortcut_path()
    if fix and os.path.lexists(fix) and _is_ours(fix) and not (ours_only and _is_another_installs(fix)):
        try:
            os.remove(fix)
        except OSError as e:
            removed.append(f"[!!] Could not remove {fix} ({e}); delete it yourself.")
    if removed:
        _tell_windows()
    return removed


def _remove_shortcut_command() -> int:
    """eustace --remove-shortcut. Returns the exit code. Eustace does not make the shortcut again by itself."""
    if not install.startcmd._on_windows():
        print("--remove-shortcut removes a Windows shortcut; there is nothing for it to do here.")
        return 1
    lines = _remove_shortcuts()
    _mark(write=True)
    print("\n".join(lines) if lines else "[ok] There was no Eustace shortcut to remove.")
    return 0 if not any(line.startswith("[!!]") for line in lines) else 1


def _ensure_shortcuts() -> None:
    """Every start of an install: the first one makes the shortcut and leaves a line for the start screen; later
    ones only point a shortcut that is still there at this install, should its Python have moved. One the user
    deleted is never made again. Silent, and never stops Eustace from starting; what went wrong is in the log."""
    try:
        if not install.startcmd._on_windows() or not install.startcmd._is_installed():
            return
        first = not _mark()
        made, problems = _make_shortcuts(only_existing=not first)
        if first:
            if made or not problems:   # a first start that could not write one tries again at the next
                _mark(write=True)
            if made:
                NOTICE["text"] = (f"New: Eustace is on {' and in '.join(made)} now, so a double click starts it. "
                                  "eustace --remove-shortcut takes it away.")
        for line in problems:
            install.font._LOG.warning("shortcut: %s", line)
    except Exception as e:
        install.font._LOG.warning("the shortcut check failed: %s: %s", type(e).__name__, e)
