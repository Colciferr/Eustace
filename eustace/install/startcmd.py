"""The start command: making the typed word "eustace" reach this install (eustace --fix-start)."""

import ctypes
from ctypes import wintypes
from datetime import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import winreg

import eustace.install.uninstall  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, install

# --- The start command (eustace --fix-start, and "python -m eustace") ---
# pip makes eustace.exe, a small program nobody has signed that starts Python with this code, and pipx.exe is
# made the same way. Application control on some PCs refuses to run such a program while Python itself, which its
# makers sign, runs; a PC that ran it yesterday can refuse it today; and every refusal is an error on the screen
# and a line in the PC's security log. So Eustace never starts one, not even to see whether it would run, and the
# typed word "eustace" never rests on one. A PC can also hold something older that answers to the same name (a
# function in a PowerShell profile from an earlier install). The code here makes the typed word reach this
# install through Python on every PC, keeping a way only after a new PowerShell process has shown that it works:
#   1. eustace.cmd in <settings folder>\bin, which runs "python -P -m eustace"; that folder goes first on the
#      PATH, ahead of the folder eustace.exe is in. A pipx install gets pipx.cmd beside it ("python -m pipx").
#   2. a function named eustace in the account's PowerShell profile, which runs "python -P -m eustace"
# Nothing here needs admin rights, and "eustace --uninstall" takes all of it away again.
_START_RECORD = "start.json"   # in the settings folder: what was set up, and for which Python
_START_LOG = "start.log"       # what the last check found and did, for sending to whoever helps with Eustace
_START_BLOCK_BEGIN = "# >>> eustace >>>"
_START_BLOCK_END = "# <<< eustace <<<"
_PROBE_TAG = "EUSTACE-PROBE "
# Run by a new PowerShell process, profile loaded as in a window the user opens. One line and no double quotes,
# so it survives being passed as a command-line argument. It says what "eustace" is there, then runs it, unless
# it is an .exe: that is a starter program pip made (see above), which is named and never started.
_START_PROBE = (
    "$c = Get-Command eustace -ErrorAction SilentlyContinue | Select-Object -First 1; "
    "if (-not $c) { 'EUSTACE-PROBE kind=none' } else { "
    "'EUSTACE-PROBE kind=' + $c.CommandType; "
    "'EUSTACE-PROBE source=' + ($c.Definition -replace '\\s+', ' '); "
    "if ($c.ScriptBlock) { 'EUSTACE-PROBE file=' + $c.ScriptBlock.File }; "
    "if ($c.CommandType -eq 'Application' -and $c.Definition -like '*.exe') { 'EUSTACE-PROBE launcher=yes' } else { "
    "try { & eustace --version 2>&1 | ForEach-Object { 'EUSTACE-PROBE out=' + $_ } } "
    "catch { 'EUSTACE-PROBE error=' + ($_.Exception.Message -replace '\\s+', ' ') }; "
    "'EUSTACE-PROBE exit=' + $LASTEXITCODE } }"
)
_PATH_KINDS = ("none", "Application", "ExternalScript")  # what a change to the PATH can fix
# Windows PowerShell ends an error's message with where in the script it happened ("At line:1 char:310 ..."),
# which here is a place in the check's own text and says nothing to the user
_PS_POSITION_RE = re.compile(r"\s*At (?:line|\S+\.ps1):\d+ char:\d+.*", re.S)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_WM_SETTINGCHANGE = 0x001A


def _started_by_exe(argv0: str) -> bool:
    """True when this process was started by eustace.exe, which passes its own path as the script's name
    (pip's launcher drops the .exe from it once this module is imported)."""
    return os.path.basename(argv0 or "").lower() in ("eustace.exe", "eustace")


_STARTED_BY_EXE = _started_by_exe(sys.argv[0] if sys.argv else "")


def _on_windows() -> bool:
    return os.name == "nt"


def _is_installed() -> bool:
    """True for an install (pipx, pip), False for a folder of source code that is run where it lies. Such a
    folder can hold a record that names this very file (building the package leaves eustace.egg-info beside
    cli.py), so the record must also be one pip wrote when it installed: only those list the installed files."""
    import importlib.metadata
    here = os.path.normcase(os.path.realpath(core.base.CLI_FILE))
    try:
        dist = importlib.metadata.distribution(install.update._DIST_NAME)
        return bool(os.path.normcase(os.path.realpath(str(dist.locate_file("cli.py")))) == here
                    and dist.read_text("RECORD"))
    except Exception:
        return False


def _start_command_line() -> str:
    """What starts this install from PowerShell on any PC where Python runs. -P keeps the folder Eustace is
    started in off Python's module path: "python -m" would otherwise import a cli.py or json.py lying in the
    user's working folder ahead of the real one. eustace.exe never looks there, and neither may this."""
    return "& '" + sys.executable.replace("'", "''") + "' -P -m eustace"


_ENV_KEYS = {"machine": ("HKEY_LOCAL_MACHINE", r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
             "user": ("HKEY_CURRENT_USER", "Environment")}


def _read_env_path(scope: str) -> tuple[str, int]:
    """(the PATH as stored for the machine or the account, its registry type). A PATH that was never set is "";
    any other problem reading it is raised, so a caller never mistakes an unreadable PATH for an empty one."""
    root, sub = _ENV_KEYS[scope]
    try:
        with winreg.OpenKey(getattr(winreg, root), sub, 0, winreg.KEY_QUERY_VALUE) as key:
            value, kind = winreg.QueryValueEx(key, "Path")
    except FileNotFoundError:
        return "", winreg.REG_EXPAND_SZ
    if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
        raise OSError(f"the {scope} PATH is stored as an unexpected type ({kind})")
    return str(value), kind


def _new_window_path() -> str:
    """The PATH a newly opened window gets: the machine's, then the account's, as stored now. This process's own
    PATH is the one it was started with, which can be older."""
    parts = []
    for scope in ("machine", "user"):
        try:
            parts.append(winreg.ExpandEnvironmentStrings(_read_env_path(scope)[0]).strip(";"))
        except OSError:
            continue
    return ";".join(p for p in parts if p)


def _announce_environment() -> None:
    """Tells running programs (Explorer above all) that the environment changed, so windows opened from now on
    get the new PATH without signing out."""
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPCWSTR,
                                               wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
        user32.SendMessageTimeoutW(install.font._HWND_BROADCAST, _WM_SETTINGCHANGE, 0, "Environment", install.font._SMTO_ABORTIFHUNG, 5000, None)
    except Exception as e:
        install.font._LOG.warning("could not announce the PATH change: %s", e)


def _user_path_set(folder: str, where: str) -> bool:
    """Puts a folder at the "front" or the "end" of the account's PATH, or takes it out ("gone"). Every other
    entry is kept as it is, in its order. A folder already on the PATH is not moved by "end". Returns True when
    the PATH changed. Raises OSError when the PATH cannot be read or written; it is then left untouched."""
    if not os.path.isabs(folder) or ";" in folder:
        raise OSError(f"not a folder that can go on the PATH: {folder}")
    raw, kind = _read_env_path("user")
    entries = [e.strip() for e in raw.split(";") if e.strip()]
    others = [e for e in entries if not install.font._same_path(winreg.ExpandEnvironmentStrings(e.strip('"')), folder)]
    if where == "gone":
        new = others
    elif where == "front":
        new = [folder] + others
    else:
        new = entries if len(others) != len(entries) else entries + [folder]
    if new == entries:
        return False
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "Path", 0, kind, ";".join(new))
    _announce_environment()
    return True


def _decode_console(data: bytes) -> str:
    """Text a console program wrote to a pipe: UTF-8 when it is that, else the console's own code page."""
    for encoding in ("utf-8", "oem"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "replace")


def _runs_this_version(argv: list[str]) -> bool:
    """True when the command, given --version, answers as this install does. A program that is blocked, missing,
    broken, or another version's is all the same here: it is not a way to start this install."""
    try:
        done = subprocess.run(argv + ["--version"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=120, cwd=install.update._quiet_cwd(), creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return False
    return f"Eustace v{core.base.VERSION}" in [line.strip() for line in _decode_console(done.stdout or b"").splitlines()]


def _probe_start(shell: str) -> dict:
    """What typing "eustace" does in a new window of the given PowerShell: kind is PowerShell's own word for what
    answers to the name (Application, Function, Alias, ExternalScript), "none" when nothing does, or "" when the
    check itself could not run. launcher is True when the name leads to an .exe, which is then not started.
    works is True only when it printed this install's version."""
    found = {"kind": "", "source": "", "file": "", "out": [], "error": "", "exit": "", "launcher": False, "works": False}
    env = dict(os.environ)
    path = _new_window_path()
    if path:
        env["PATH"] = path
    try:
        done = subprocess.run([shell, "-NoLogo", "-NonInteractive", "-Command", _START_PROBE], env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=180, cwd=install.update._quiet_cwd(), creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        found["error"] = f"{type(e).__name__}: {e}"
        return found
    for line in _decode_console(done.stdout or b"").splitlines():
        if not line.startswith(_PROBE_TAG):
            continue
        key, _, value = line[len(_PROBE_TAG):].partition("=")
        if key == "out":
            found["out"].append(value.strip())
        elif key == "launcher":
            found["launcher"] = True
        elif key in ("kind", "source", "file", "error", "exit"):
            found[key] = _PS_POSITION_RE.sub("", value).strip() if key == "error" else value.strip()
    if not found["kind"]:
        said = " ".join(_decode_console(done.stderr or b"").split())
        found["error"] = said[:300] or f"PowerShell said nothing (exit code {done.returncode})"
    found["works"] = f"Eustace v{core.base.VERSION}" in found["out"]
    return found


def _documents_dir() -> str:
    """The account's Documents folder, wherever it is kept (often inside OneDrive), or "" when Windows won't say."""
    try:
        buffer = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buffer) == 0:  # 5: CSIDL_PERSONAL
            return buffer.value
    except Exception:
        pass
    return ""


def _start_shells() -> list[tuple[str, str, str]]:
    """(name, program, profile file) for each PowerShell on this PC, the one every PC has first. The profile is
    the one a console window loads last, so a function defined there is the one that counts."""
    docs = _documents_dir()
    shells = []
    for name, exe, folder in (
            ("Windows PowerShell", os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                                                "WindowsPowerShell", "v1.0", "powershell.exe"), "WindowsPowerShell"),
            ("PowerShell 7", os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "PowerShell", "7",
                                          "pwsh.exe"), "PowerShell")):
        if os.path.isfile(exe):
            shells.append((name, exe, os.path.join(docs, folder, "Microsoft.PowerShell_profile.ps1") if docs else ""))
    return shells


def _exe_candidates() -> list[str]:
    """The eustace.exe files this install may have in folders that are meant to be on a PATH: pipx's folder of
    commands for a pipx install; Python's own Scripts folders otherwise. Only named, for the report of
    "eustace --fix"; never started (see the top of this file)."""
    import sysconfig
    folders = []
    if os.path.isfile(os.path.join(sys.prefix, "pipx_metadata.json")):
        folders.append(os.environ.get("PIPX_BIN_DIR") or os.path.join(os.path.expanduser("~"), ".local", "bin"))
    elif sys.prefix == sys.base_prefix:
        for scheme in ("nt_user", None):
            try:
                folders.append(sysconfig.get_path("scripts", scheme) if scheme else sysconfig.get_path("scripts"))
            except Exception:
                continue
    found = []
    for folder in folders:
        exe = os.path.join(folder or "", "eustace.exe")
        if folder and os.path.isfile(exe) and not any(install.font._same_path(exe, f) for f in found):
            found.append(exe)
    return found


_STARTS_EUSTACE_RE = re.compile(r"""["'](.+?)["'] -P -m eustace""")


def _another_installs(text: str) -> bool:
    """Whether these lines (eustace.cmd, fix.cmd, the function in a profile) start another copy of Eustace that
    is still on this PC: they name a Python that is there and is not this one. Two copies can share one settings
    folder (an older one from pip beside a new one), and what belongs to the other copy is not this one's to
    take away. Lines that name this Python, or one that is gone, are this copy's to remove."""
    return any(_another_python(found.group(1).replace("%%", "%").replace("''", "'"))
               for found in _STARTS_EUSTACE_RE.finditer(text))


def _another_python(python) -> bool:
    """Whether this is the Python of another copy of Eustace that is still on this PC: a file that is there, in
    another folder than this Python's. The folder is compared, not the file: the installer's removal runs under
    pythonw.exe, and what python.exe beside it starts is this same copy."""
    return (isinstance(python, str) and os.path.isfile(python)
            and not install.font._same_path(os.path.dirname(python), os.path.dirname(sys.executable)))


def _file_is_another_installs(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return _another_installs(_decode_console(f.read()))
    except OSError:
        return False


def _shim_dir() -> str:
    return os.path.join(install.update._UPDATE_HOME, "bin")


def _shim_bytes() -> bytes:
    """What eustace.cmd holds, as cmd.exe reads it (in the console's code page). Raises UnicodeError or
    LookupError when the path of Python cannot be spelled that way."""
    text = '@echo off\r\n"%s" -P -m eustace %%*\r\n' % sys.executable.replace("%", "%%")
    return text.encode("oem" if _on_windows() else "ascii")


def _pipx_python() -> str:
    """The Python that pipx runs under, when this install is a pipx environment and that Python can load pipx;
    else "". It is the Python the environment was made from, which is where the install scripts put pipx."""
    if not os.path.isfile(os.path.join(sys.prefix, "pipx_metadata.json")):
        return ""
    base = getattr(sys, "_base_executable", None) or ""
    if not base or install.font._same_path(base, sys.executable) or not os.path.isfile(base):
        return ""
    try:
        done = subprocess.run([base, "-c", "import pipx"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=60, cwd=install.update._quiet_cwd(), creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return ""
    return base if done.returncode == 0 else ""


def _pipx_shim_bytes(python: str) -> bytes:
    """What pipx.cmd holds: pipx through the Python it runs under, in place of pipx.exe (see the top of this file)."""
    return ('@echo off\r\n"%s" -m pipx %%*\r\n' % python.replace("%", "%%")).encode("oem" if _on_windows() else "ascii")


def _write_shim() -> str | None:
    """Writes eustace.cmd, which starts this install through Python, and for a pipx install pipx.cmd beside it,
    which is not essential. Returns the path of eustace.cmd, or None when it cannot be written or the path of
    Python cannot be spelled in a .cmd file."""
    path = os.path.join(_shim_dir(), "eustace.cmd")
    try:
        data = _shim_bytes()
        os.makedirs(_shim_dir(), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
    except (OSError, UnicodeError, LookupError):
        return None
    try:
        pipx = _pipx_python()
        if pipx:
            with open(os.path.join(_shim_dir(), "pipx.cmd"), "wb") as f:
                f.write(_pipx_shim_bytes(pipx))
    except (OSError, UnicodeError, LookupError) as e:
        install.font._LOG.warning("could not write pipx.cmd: %s", e)
    return path


def _remove_shim(later: list | None = None) -> bool:
    """Deletes eustace.cmd and pipx.cmd, their folder when that leaves it empty, and the folder's PATH entry.
    True if any of it was there. Given a list, the file is left where it is and its path is added to the list instead: cmd.exe
    goes back to a .cmd file after each line of it, and complains when the file it is running has gone."""
    was = False
    shim = os.path.join(_shim_dir(), "eustace.cmd")
    if _file_is_another_installs(shim):
        return False   # another copy's way in, with its folder on the PATH: left as it is
    try:
        if later is not None and os.path.isfile(shim):
            later.append(shim)
        else:
            os.remove(shim)
        was = True
    except OSError:
        pass
    for path, remove in ((os.path.join(_shim_dir(), "pipx.cmd"), os.remove), (_shim_dir(), os.rmdir)):
        try:
            remove(path)
        except OSError:
            pass
    try:
        was = _user_path_set(_shim_dir(), "gone") or was
    except OSError as e:
        install.font._LOG.warning("could not take %s off the PATH: %s", _shim_dir(), e)
    return was


# --- Commands that Eustace's own shell commands start ---
# A command Eustace runs gets this Python's folder first on its PATH, so that "python" is this Python
# (toolset.textio._shell_env). In an environment that folder also holds a starter .exe for every command a package
# brings: pip.exe (where the environment has its own pip), eustace.exe and more, made on this PC and signed by nobody. A folder of .cmd files with the same
# names goes ahead of it, each reaching the same command through Python, so a command that says "pip" never
# starts pip.exe.
_SHELL_SHIMS = {"done": False}
_SHIM_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _shell_shim_dir() -> str:
    return os.path.join(install.update._UPDATE_HOME, "shell-bin")


def _shell_shim_bytes(name: str) -> bytes:
    """A .cmd file that runs one of this Python's packaged commands, by name, with no .exe. -P: the folder the
    command runs in is the user's project, and nothing in it may be imported in place of the real thing."""
    code = ("import sys, importlib.metadata as m; sys.argv[0] = '%s'; "
            "found = [e for g in ('console_scripts', 'gui_scripts') for e in m.entry_points(group=g, name='%s')]; "
            "sys.exit(found[0].load()())" % (name, name))
    text = '@echo off\r\n"%s" -P -c "%s" %%*\r\n' % (sys.executable.replace("%", "%%"), code)
    return text.encode("oem" if _on_windows() else "ascii")


def _launcher_names(folder: str) -> list[str]:
    """The packaged commands of this Python that have a starter .exe in the folder."""
    import importlib.metadata
    names = set()
    for group in ("console_scripts", "gui_scripts"):
        for entry in importlib.metadata.entry_points(group=group):
            if _SHIM_NAME_RE.fullmatch(entry.name) and os.path.isfile(os.path.join(folder, entry.name + ".exe")):
                names.add(entry.name)
    return sorted(names, key=str.lower)


def _ensure_shell_shims() -> str:
    """The folder to put ahead of this Python's folder on the PATH of a command Eustace runs, or "" when there
    is nothing to put there (no environment, or the folder cannot be written). Made once per start; a file that
    is already right is left alone, and one for a command that is gone is deleted."""
    if sys.prefix == sys.base_prefix:
        return ""   # not an environment: Python's own folder holds no starter programs
    folder = _shell_shim_dir()
    if _SHELL_SHIMS["done"]:
        return folder if os.path.isdir(folder) else ""
    _SHELL_SHIMS["done"] = True
    try:
        wanted = {name + ".cmd": _shell_shim_bytes(name) for name in _launcher_names(os.path.dirname(sys.executable))}
        if not wanted:
            return ""
        os.makedirs(folder, exist_ok=True)
        for stale in os.listdir(folder):
            if stale.lower().endswith(".cmd") and stale not in wanted:
                os.remove(os.path.join(folder, stale))
        for name, data in wanted.items():
            path = os.path.join(folder, name)
            try:
                with open(path, "rb") as f:
                    if f.read() == data:
                        continue
            except OSError:
                pass
            with open(path, "wb") as f:
                f.write(data)
    except Exception as e:   # never a reason for a command not to run
        install.font._LOG.warning("could not write %s: %s: %s", folder, type(e).__name__, e)
        return ""
    return folder


def _start_block() -> str:
    return (f'{_START_BLOCK_BEGIN} Added by Eustace so that typing "eustace" starts it. '
            f'"eustace --uninstall" removes these three lines.\r\n'
            f"function eustace {{ {_start_command_line()} @args }}\r\n"
            f"{_START_BLOCK_END}\r\n")


def _without_start_block(text: str) -> str:
    """The text with every block of ours taken out. A begin line with no end line after it is left alone: better
    a stale line in a profile than a profile cut short."""
    lines, out, i = text.splitlines(keepends=True), [], 0
    while i < len(lines):
        if lines[i].lstrip().startswith(_START_BLOCK_BEGIN):
            end = next((j for j in range(i + 1, len(lines)) if lines[j].lstrip().startswith(_START_BLOCK_END)), None)
            if end is not None:
                i = end + 1
                continue
        out.append(lines[i])
        i += 1
    return "".join(out)


def _read_profile(path: str) -> tuple[str, str]:
    """(text, encoding) of a PowerShell profile; ("", "ascii") when there is none. Windows PowerShell reads a
    file with no byte-order mark in the PC's ANSI code page, so that is how such a file is read here too."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except FileNotFoundError:
        return "", "ascii"
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8"), "utf-8-sig"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16"), "utf-16"
    try:
        return data.decode("ascii"), "ascii"
    except UnicodeDecodeError:
        pass
    for encoding in ("utf-8", "mbcs"):
        try:
            return data.decode(encoding), encoding
        except (UnicodeDecodeError, LookupError):
            continue
    raise OSError(f"{path} is in an encoding that could not be read")


def _save_profile(path: str, text: str, encoding: str) -> None:
    if encoding == "ascii" and not text.isascii():
        encoding = "utf-8-sig"  # both PowerShells read a file with this mark the same way
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".eustace-tmp"
    with open(tmp, "wb") as f:
        f.write(text.encode(encoding))
    os.replace(tmp, path)


def _has_start_block(path: str) -> bool:
    try:
        text = _read_profile(path)[0]
    except (OSError, UnicodeError):
        return False
    return _without_start_block(text) != text


def _write_start_block(path: str) -> None:
    """Puts the function at the end of the profile (replacing an earlier one of ours), where it is defined after
    anything else in the file with the same name."""
    text, encoding = _read_profile(path)
    text = _without_start_block(text)
    if text and not text.endswith(("\n", "\r")):
        text += "\r\n"
    _save_profile(path, text + _start_block(), encoding)


def _start_blocks(text: str) -> list[str]:
    """The lines of every block of ours in the text."""
    lines, inside, out = text.splitlines(keepends=True), False, []
    for line in lines:
        if line.lstrip().startswith(_START_BLOCK_BEGIN):
            inside = True
        if inside:
            out.append(line)
        if line.lstrip().startswith(_START_BLOCK_END):
            inside = False
    return out


def _remove_start_block(path: str, ours_only: bool = False) -> bool:
    """Takes our lines out of a profile. A profile that then holds nothing is deleted. True if they were there.
    ours_only (the uninstall): lines that start another copy of Eustace still on this PC are left."""
    try:
        text, encoding = _read_profile(path)
    except (OSError, UnicodeError):
        return False
    rest = _without_start_block(text)
    if rest == text or (ours_only and _another_installs("".join(_start_blocks(text)))):
        return False
    if rest.strip():
        _save_profile(path, rest, encoding)
    else:
        os.remove(path)
    return True


def _read_start_record() -> dict:
    try:
        with open(os.path.join(install.update._UPDATE_HOME, _START_RECORD), encoding="utf-8") as f:
            record = json.load(f)
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def _write_start_record(record: dict) -> None:
    try:
        os.makedirs(install.update._UPDATE_HOME, exist_ok=True)
        tmp = os.path.join(install.update._UPDATE_HOME, _START_RECORD + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(record, f, indent=2)
        os.replace(tmp, os.path.join(install.update._UPDATE_HOME, _START_RECORD))
    except OSError as e:
        install.font._LOG.warning("could not write %s: %s", _START_RECORD, e)


def _describe_probe(name: str, state: dict) -> str:
    """One line on what typing "eustace" does in that PowerShell."""
    kind, source = state["kind"], state["source"]
    if state["works"]:
        how = {"Function": "through a function in your PowerShell profile",
               "Alias": "through an alias"}.get(kind, f"through {source}" if source else "")
        return f'[ok] {name}: typing "eustace" starts this install' + (f" ({how})." if how else ".")
    if not kind:
        return f"[!!] {name}: could not check what \"eustace\" does there ({state['error'] or 'no answer'})."
    if kind == "none":
        return f'[..] {name}: "eustace" is not a command in a new window.'
    if state.get("launcher"):
        return (f'[..] {name}: typing "eustace" leads to {source}, a starter program that the install made and nobody '
                "has signed. Some PCs refuse to run such a program, so Eustace does not use it.")
    what = {"Function": "a function" + (f" defined in {state['file']}" if state["file"] else "") + f": {source}",
            "Alias": f"an alias for {source}"}.get(kind, source or kind)
    other = next((line for line in state["out"] if line.startswith("Eustace v")), "")
    if other:
        return f'[..] {name}: typing "eustace" runs {what}. That is another copy of Eustace ({other[8:]}), not this one (v{core.base.VERSION}).'
    # the last line a failing program prints is the one that says why (a Python traceback ends with the error)
    said = state["error"] or next((line for line in reversed(state["out"]) if line), "") or "it printed nothing"
    return f'[..] {name}: typing "eustace" runs {what}. It does not start this install: {said[:400]}'


def _ask_yes_no(question: str) -> bool:
    try:
        return input(question + " [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _fix_start(ask=None) -> dict:
    """Checks what typing "eustace" does in a new PowerShell window and, when that does not start this install,
    sets up the least intrusive way that does. ask(question) -> bool is how to put a yes-or-no question to the
    user, or None when nobody is there to answer; the only question is whether to override a command of the
    user's own with the same name. Returns {"works", "changed", "kind", "notes"}: notes are lines for the user,
    each starting with [ok], [..] or [!!]."""
    notes: list[str] = []
    shells = _start_shells()
    profiles = {p for p in _read_start_record().get("profiles") or [] if isinstance(p, str)}
    changed = False

    def probe() -> dict:
        return {name: _probe_start(exe) for name, exe, _ in shells}

    def failing(kinds: tuple = ()) -> list[tuple[str, str, str]]:
        return [s for s in shells if not states[s[0]]["works"] and (not kinds or states[s[0]]["kind"] in kinds)]

    states = probe()
    notes.extend(_describe_probe(name, states[name]) for name, _, _ in shells)
    if not shells:
        notes.append("[!!] No PowerShell was found on this PC, so the typed command could not be checked.")

    # 1. eustace.cmd, in a folder of its own at the front of the PATH (ahead of the folder eustace.exe is in)
    if failing(_PATH_KINDS):
        shim = _write_shim()
        helped = False
        if shim and _runs_this_version([os.environ.get("ComSpec") or "cmd.exe", "/d", "/c", shim]):
            try:
                _user_path_set(_shim_dir(), "front")
                states = probe()
                helped = any(s["works"] and s["kind"] == "Application" and s["source"].lower().endswith("eustace.cmd")
                             for s in states.values())
            except OSError as e:
                notes.append(f"[..] Could not add {_shim_dir()} to your PATH ({e}).")
        elif shim:
            notes.append(f"[..] {shim} does not run on this PC.")
        if helped:
            changed = True
            notes.append(f"[ok] Made {shim}, which starts Eustace through Python, and put its folder first on your PATH.")
        else:
            if _remove_shim():
                states = probe()

    # 2. a function in the PowerShell profile
    wrote = []
    for name, _, profile in failing():
        state = states[name]
        if not state["kind"] or not profile:
            continue
        if state["kind"] == "Alias":
            notes.append(f'[!!] {name}: remove the alias named "eustace" from your PowerShell profile; Eustace does not '
                         "change an alias of yours.")
            continue
        if state["kind"] == "Function" and not _has_start_block(profile):
            if ask is None:
                notes.append(f'[!!] {name}: a function of your own named "eustace" is in the way. To have Eustace put its '
                             f"own after it, run:  {_start_command_line()} --fix-start")
                continue
            where = state["file"] or "your PowerShell profile"
            if not ask(f'\n{name} has its own "eustace" (a function in {where}):\n  {state["source"][:300]}\n'
                       f"It runs instead of this install. Add three lines to {profile} so that typing "
                       f'"eustace" starts this install? Your function stays in its file; it is only no longer used.'):
                notes.append(f"[..] {name}: left as it is.")
                continue
        try:
            _write_start_block(profile)
        except (OSError, UnicodeError) as e:
            notes.append(f"[..] Could not write {profile} ({e}).")
            continue
        wrote.append((name, profile))
    if wrote:
        states = probe()
        for name, profile in wrote:
            profiles.add(profile)  # the record keeps only those that still hold our lines (see below)
            if states[name]["works"]:
                changed = True
                notes.append(f'[ok] {name}: added a function named "eustace" to {profile}; it starts Eustace through Python.')
            else:
                # a profile PowerShell will not load (its policy on scripts) is no place to leave lines behind
                try:
                    _remove_start_block(profile)
                except OSError as e:
                    notes.append(f"[..] Could not take the lines out of {profile} again ({e}).")
                said = states[name]["error"] or next((line for line in reversed(states[name]["out"]) if line), "")
                notes.append(f"[..] {name}: a function in {profile} did not work either ({said[:300] or 'no output'}).")

    works = bool(shells) and states[shells[0][0]]["works"]
    kind = "none"
    if works:
        first = states[shells[0][0]]
        # "other": something of the user's own that starts this install (an alias, a script)
        kind = ("function" if first["kind"] == "Function" else
                "cmd" if first["source"].lower().endswith((".cmd", ".bat")) else "other")
    for name, _, _ in shells[1:]:
        if works and not states[name]["works"]:
            notes.append(f"[..] {name} is not set up; Windows PowerShell is.")
    if works and changed:
        notes.append("[ok] From now on: open a new PowerShell window and type  eustace")
    elif works:
        notes.append(f"[ok] Typing  eustace  in a new PowerShell window starts Eustace v{core.base.VERSION}. Nothing needed changing.")
    else:
        notes.append('[!!] Typing "eustace" does not start Eustace on this PC yet. This line always does:\n'
                     f"       {_start_command_line()}\n"
                     f"     What was checked is in {os.path.join(install.update._UPDATE_HOME, _START_LOG)}")
    _write_start_record({"python": sys.executable, "version": core.base.VERSION, "kind": kind,
                         "profiles": sorted(p for p in profiles if _has_start_block(p))})
    try:
        os.makedirs(install.update._UPDATE_HOME, exist_ok=True)
        with open(os.path.join(install.update._UPDATE_HOME, _START_LOG), "w", encoding="utf-8") as log:
            log.write(f"{datetime.now().isoformat(timespec='seconds')} Eustace v{core.base.VERSION}\nPython: {sys.executable}\n"
                      f"Started by eustace.exe: {_STARTED_BY_EXE}\nPATH for a new window: {_new_window_path()}\n\n")
            log.write("\n".join(notes) + "\n\n")
            for name, _, profile in shells:
                log.write(f"{name} (profile: {profile or 'unknown'}):\n{json.dumps(states[name], indent=2)}\n")
    except OSError as e:
        install.font._LOG.warning("could not write %s: %s", _START_LOG, e)
    return {"works": works, "changed": changed, "kind": kind, "notes": notes}


def _fix_start_command() -> int:
    """eustace --fix-start. Returns the exit code: 0 when typing "eustace" starts this install."""
    if not _on_windows():
        print("--fix-start sets up the typed command on Windows; there is nothing for it to do here.")
        return 1
    if not _is_installed():
        print("This copy of Eustace is a folder of source code that is run where it lies, not an install, so "
              "there is no typed command to set up.")
        return 1
    print('Checking what typing "eustace" does in a new PowerShell window (this starts PowerShell, so it can take a '
          "little while)...")
    result = _fix_start(ask=_ask_yes_no if sys.stdin is not None and sys.stdin.isatty() else None)
    print("\n".join(result["notes"]))
    return 0 if result["works"] else 1


def _without_comments(text: str) -> str:
    """A PowerShell file's text without the lines that are comments."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def _start_went_bad(record: dict) -> bool:
    """Whether the way typing "eustace" was last seen to work has stopped working since, or rests on eustace.exe.
    A PC changes after an install: a profile is replaced, a folder is cleaned out. Looked at without starting
    anything: the file a .cmd start rests on, the lines a profile start rests on. Only that this install's
    Python is still named is asked of a file: one a person tidied by hand still works, and is not a reason to
    check at every start. A record of kind "exe" was written by a version before 3.10.0, which let the typed
    word rest on eustace.exe where that ran; a PC's rules can start refusing it any day, so it is moved off it."""
    kind = record.get("kind")
    try:
        if kind == "cmd":
            with open(os.path.join(_shim_dir(), "eustace.cmd"), "rb") as f:
                return _shim_bytes().splitlines()[1].removesuffix(b" %*") not in f.read()
        if kind == "function":
            profiles = [p for p in record.get("profiles") or [] if isinstance(p, str)]
            return not any(_start_command_line() in _without_comments(_read_profile(p)[0]) for p in profiles)
        if kind == "exe":
            return True
    except (OSError, UnicodeError, LookupError):
        return True
    return False


_BACKGROUND_CHECK = {"thread": None}   # the check a start from the icon left running, for a test to wait for


def _check_quietly() -> None:
    """The check with nobody asked and nothing said: what it found is in the start log, where --fix shows it."""
    try:
        _fix_start(ask=None)
    except Exception as e:  # never a reason not to start
        install.font._LOG.warning("the start command check failed: %s: %s", type(e).__name__, e)
        _write_start_record({"python": sys.executable, "version": core.base.VERSION, "kind": "none", "profiles": []})


def _check_start_command() -> None:
    """At every start of an install, however it was started: makes sure the short command the user types next
    time does not rest on eustace.exe. The whole check runs once per install, again when the way that was set
    up has stopped working (_start_went_bad), and again after an update when no way could be set up before.

    Someone who started Eustace from its icon (--window) typed nothing and is waiting for a window: for them
    the check runs in the background, says nothing and waits for nothing. Someone who typed a command is told
    what was set up before the screen is taken over."""
    if not _on_windows() or not _is_installed():
        return
    record = _read_start_record()
    again = install.font._same_path(record.get("python"), sys.executable)
    if again and not _start_went_bad(record) and not (record.get("kind") == "none" and record.get("version") != core.base.VERSION):
        return
    if "--window" in sys.argv[1:]:
        _BACKGROUND_CHECK["thread"] = threading.Thread(target=_check_quietly, name="eustace-start-check", daemon=True)
        _BACKGROUND_CHECK["thread"].start()
        return
    if again:
        print('Checking that typing "eustace" still starts Eustace on this PC, and setting it up again if not (it can '
              "take a little while)...")
    else:
        print('Checking that typing "eustace" will start Eustace on this PC (once; it can take a little while)...')
    try:
        result = _fix_start(ask=_ask_yes_no if sys.stdin is not None and sys.stdin.isatty() else None)
    except Exception as e:  # never a reason not to start
        install.font._LOG.warning("the start command check failed: %s: %s", type(e).__name__, e)
        _write_start_record({"python": sys.executable, "version": core.base.VERSION, "kind": "none", "profiles": []})
        return
    if result["works"] and not result["changed"]:
        return  # the short command already works; nothing to tell
    if result["works"]:
        print("\n".join(n for n in result["notes"] if not n.startswith("[..]")))   # only what was set up
    else:
        # Eustace is installed and is about to start: this is not a failed install, and must not read as one.
        # What each PowerShell answered is in the log, for whoever helps; the person needs the way that works.
        print('[..] The typed word "eustace" could not be set up on this PC. Eustace itself is installed and works.\n'
              "     Start it from the Eustace icon on your Desktop or in the Start menu.\n"
              f"     What was tried is in {os.path.join(install.update._UPDATE_HOME, _START_LOG)}")
    try:
        input("\nPress Enter to start Eustace.")
    except EOFError:
        pass


def _remove_start_command(later: list | None = None) -> list[str]:
    """For --uninstall: takes away what _fix_start set up. Returns lines saying what was removed. Given a list,
    eustace.cmd is left for the caller to delete once this process has ended (see _remove_shim)."""
    removed = []
    record = _read_start_record()
    candidates = {p for p in record.get("profiles") or [] if isinstance(p, str)}
    candidates.update(profile for _, _, profile in _start_shells() if profile)
    for profile in sorted(candidates):
        try:
            if _remove_start_block(profile, ours_only=True):
                removed.append(f'[ok] Removed the "eustace" function from {profile}')
        except OSError as e:
            removed.append(f'[!!] Could not remove the "eustace" function from {profile} ({e}); delete the lines '
                           f"between {_START_BLOCK_BEGIN} and {_START_BLOCK_END} yourself.")
    if _remove_shim(later):
        removed.append(f"[ok] Removed {os.path.join(_shim_dir(), 'eustace.cmd')} and its PATH entry")
    other = record.get("python")
    if _another_python(other):
        return removed   # the record and the command folder are another copy's, which started last
    shutil.rmtree(_shell_shim_dir(), ignore_errors=True)
    try:
        os.remove(os.path.join(install.update._UPDATE_HOME, _START_RECORD))
    except OSError:
        pass
    return removed
