"""Uninstall (eustace --uninstall), and whether this copy is an install at all."""

import json
import os
import re
import subprocess
import sys
import winreg

import eustace.install.wtfont  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, install

# --- Uninstall (eustace --uninstall) ---
# Runs in its own console window after this process has exited, under the Python Eustace's environment was made
# from: neither eustace.exe nor the environment's own python.exe can be deleted while it is running.
# argv: pid to wait for, the uninstall command as JSON, the font files to delete (joined with "|", "" for none),
# what to tell the user if the command fails, then any files to delete without a word, each with its folder when
# that leaves the folder empty (eustace.cmd: it may be what started the process this one waits for).
# Two things reach it through the environment, each "" when it does not apply. EUSTACE_UNINSTALL_VENV is the pipx
# environment: by the time this runs the shortcut and the typed command are gone, so a pipx that fails would leave
# a program nobody can start; the folder, which holds Eustace and nothing else, is then deleted directly.
# EUSTACE_UNINSTALL_PYTHON is the Python the install block fetched, when it is to go too. This script is running
# under that Python, so cmd.exe deletes the folder once the window has closed, however it is closed: it is
# started before the last wait, and tries python.exe, which cannot be deleted while it runs, until that goes.
_UNINSTALL_HELPER = r"""
import ctypes, datetime, json, os, shutil, subprocess, sys, time
pid, command, fonts, hint = int(sys.argv[1]), json.loads(sys.argv[2]), sys.argv[3], sys.argv[4]
try:
    k32 = ctypes.windll.kernel32
    handle = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if handle:
        k32.WaitForSingleObject(handle, 60000)
        k32.CloseHandle(handle)
except Exception:
    pass
time.sleep(1)
print("== Eustace uninstall ==")
code = 1
try:
    code = subprocess.call(command)
except OSError as e:
    print("[!!] Could not start", command[0], "(%s)" % e)
venv = os.environ.get("EUSTACE_UNINSTALL_VENV", "")
if code != 0 and venv and os.path.isfile(os.path.join(venv, "pipx_metadata.json")):
    print("[..] pipx could not remove Eustace. Deleting its program folder instead:", venv)
    shutil.rmtree(venv, ignore_errors=True)
    if not os.path.exists(venv):
        code = 0
fetched = os.environ.get("EUSTACE_UNINSTALL_PYTHON", "")
if not (code == 0 and fetched and os.path.normcase(os.path.dirname(sys.executable)) == os.path.normcase(fetched)):
    fetched = ""
for font in filter(os.path.exists, fonts.split("|")):  # the window that asked may have been the one using it
    try:
        os.remove(font)
    except OSError:
        print("[..] The font file is still in use by an open window. Delete it later:", font)
for extra in sys.argv[5:]:
    for remove, path in ((os.remove, extra), (os.rmdir, os.path.dirname(extra))):
        try:
            remove(path)
        except OSError:
            pass
try:
    with open(os.path.join(os.getcwd(), "uninstall.log"), "a", encoding="utf-8") as log:
        log.write("%s exit=%d\n" % (datetime.datetime.now().isoformat(timespec="seconds"), code))
except OSError:
    pass
print()
if code == 0:
    print("[ok] Eustace is uninstalled.")
    print("     Your settings folder was kept:", os.getcwd())
    print("     It holds your API key and your saved conversations. To remove those too, delete that folder.")
else:
    print("[!!] The uninstall command failed. " + hint)
if fetched:
    system = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    running = os.path.join(fetched, os.path.basename(sys.executable))
    clean = ('"%s" /d /s /c "(for /l %%i in (1,1,3600) do @if exist "%s" (del /f /q "%s" >nul 2>&1 & "%s" -n 3 127.0.0.1 >nul))'
             ' & rmdir /s /q "%s""') % (os.path.join(system, "cmd.exe"), running, running, os.path.join(system, "ping.exe"), fetched)
    try:
        subprocess.Popen(clean, cwd=os.getcwd(), creationflags=0x08000000, close_fds=True)  # no window
        print("     The copy of Python that came with Eustace goes when this window closes:", fetched)
    except OSError as e:
        print("[..] Could not remove", fetched, "(%s). Delete the folder yourself." % e)
if not os.environ.get("EUSTACE_UPDATE_NO_PAUSE"):
    try:
        input("\nPress Enter to close this window.")
    except (EOFError, KeyboardInterrupt):
        pass
sys.exit(code)
"""


def _uninstall_command() -> tuple[list[str], str]:
    """(the command that removes this install, what to tell the user if it fails). An install made by the install
    block is a pipx environment and is removed whole, with its eustace.exe; any other install is removed with pip.
    pipx finds an environment by its folder's name, so that name is the one passed."""
    if _pipx_environment():
        base = getattr(sys, "_base_executable", None) or sys.executable
        venv = os.path.basename(os.path.normpath(sys.prefix)) or install.update._DIST_NAME
        return ([base, "-m", "pipx", "uninstall", venv],
                f"Close every Eustace window and run:  & '{base}' -m pipx uninstall {venv}")
    # the Python by its full path: "python" is not a word every PC knows, and "pip" alone would be pip.exe
    return ([sys.executable, "-m", "pip", "uninstall", "-y", install.update._DIST_NAME],
            f"Close every Eustace window and run:  & '{sys.executable}' -m pip uninstall {install.update._DIST_NAME}")


def _pipx_environment() -> str:
    """The folder of the pipx environment this install is, or "" for any other install."""
    return sys.prefix if os.path.isfile(os.path.join(sys.prefix, "pipx_metadata.json")) else ""


_FETCHED_PYTHON_RE = re.compile(r"Python3\d+-eustace", re.I)   # the folder name install-block.ps1 unpacks Python into


def _fetched_python() -> str:
    """The folder of the Python the install block fetched for Eustace, when this install runs under it and no
    other pipx environment does; otherwise "". Only that folder, by its place and its name, is ever offered for
    removal: a Python the person installed themselves is theirs."""
    venv = _pipx_environment()
    local = os.environ.get("LOCALAPPDATA", "")
    if not venv or not local:
        return ""
    folder = os.path.dirname(os.path.abspath(getattr(sys, "_base_executable", None) or sys.executable))
    if not _FETCHED_PYTHON_RE.fullmatch(os.path.basename(folder)) or not install.font._same_path(
            os.path.dirname(folder), os.path.join(local, "Programs", "Python")):
        return ""
    try:
        others = [name for name in os.listdir(os.path.dirname(venv)) if os.path.normcase(name) != os.path.normcase(os.path.basename(venv))]
    except OSError:
        return ""
    return "" if others else folder


# --- Windows' own list of installed apps ---
# An install the installer made is listed there by Windows Installer. Every other install (pip, pipx, the install
# block) was listed nowhere, so the one way to remove it was to type a command. Eustace lists itself for this
# account: Settings, Apps, Installed apps, Eustace, Uninstall runs "python.exe -P -m eustace --uninstall", the same
# question and the same removal as the typed command, through the Python that is known to run here.
_APPS_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Eustace"


def _apps_entry() -> dict:
    entry = {"DisplayName": "Eustace", "DisplayVersion": core.base.VERSION, "InstallLocation": sys.prefix,
             "UninstallString": f'"{sys.executable}" -P -m eustace --uninstall --window', "NoModify": 1, "NoRepair": 1}
    icon = install.shortcut._icon_path()
    if icon:
        entry["DisplayIcon"] = icon
    return entry


def _listed_entry() -> dict:
    """What the list holds for Eustace now, of the values Eustace writes; {} when it is not listed."""
    found = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _APPS_KEY, 0, winreg.KEY_QUERY_VALUE) as key:
            for name in ("DisplayName", "DisplayVersion", "InstallLocation", "UninstallString", "NoModify", "NoRepair", "DisplayIcon"):
                try:
                    found[name] = winreg.QueryValueEx(key, name)[0]
                except OSError:
                    pass
    except OSError:
        pass
    return found


def _ensure_listed() -> None:
    """Every start of an install the installer did not make: lists it, or brings the entry up to this version and
    this Python. Writes nothing when the entry is already right. Silent, and never stops Eustace from starting."""
    try:
        if not install.startcmd._on_windows() or not install.startcmd._is_installed() or install.update._installer_record():
            return
        entry = _apps_entry()
        if _listed_entry() == entry:
            return
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _APPS_KEY, 0, winreg.KEY_SET_VALUE) as key:
            for name, value in entry.items():
                winreg.SetValueEx(key, name, 0, winreg.REG_DWORD if isinstance(value, int) else winreg.REG_SZ, value)
            if "DisplayIcon" not in entry:
                try:
                    winreg.DeleteValue(key, "DisplayIcon")
                except OSError:
                    pass
    except Exception as e:
        install.font._LOG.warning("could not list Eustace among the installed apps: %s: %s", type(e).__name__, e)


def _unlist() -> bool:
    """For the uninstall: takes the entry away when it is this install's. Another install's (a second copy under
    another Python) stays, and so does anything a person put under that name. True when it was removed."""
    try:
        if _listed_entry().get("UninstallString") != _apps_entry()["UninstallString"]:
            return False
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, _APPS_KEY)
        return True
    except OSError:
        return False


def _remove_outside_the_program(leftovers: list[str]) -> None:
    """Takes away what Eustace put outside its own program folder: the star font, the typed command, fix.cmd and
    the shortcuts. Says what it did. Files that may be in use by whatever started this process are added to
    leftovers, for the caller to delete later. One part failing never stops the others."""
    try:
        install.font._remove_star_font()
    except Exception as e:
        print(f"[!!] Could not remove the font ({e}); carrying on with the program.")
    install.font._font_removed_mark(write=False)  # the font goes with the program; installing Eustace again brings both back
    try:
        if install.startcmd._on_windows():
            for line in install.startcmd._remove_start_command(leftovers):
                print(line)
            install.doctor._remove_rescue()
    except Exception as e:
        print(f"[!!] Could not remove the start command ({e}); carrying on with the program.")
    try:
        if install.startcmd._on_windows():
            for line in install.shortcut._remove_shortcuts(ours_only=True):
                print(line)
            # the record that a shortcut was made once goes too: Eustace installed again makes its shortcut again
            install.shortcut._mark(forget=True)
    except Exception as e:
        print(f"[!!] Could not remove the shortcut ({e}); carrying on with the program.")
    try:
        if install.startcmd._on_windows() and _unlist():
            print("[ok] Removed Eustace from Windows' list of installed apps")
    except Exception as e:
        print(f"[!!] Could not remove Eustace from Windows' list of installed apps ({e}); carrying on with the program.")


def _uninstall_by_installer(record: dict) -> int:
    """The uninstall of an install the installer made: Windows Installer removes it, the same as "Uninstall" in
    Windows' list of installed apps. It runs _installer_removal below before it deletes the program."""
    msiexec = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "msiexec.exe")
    try:
        subprocess.Popen([msiexec, "/x", record["product"], "/qb", "/norestart"], cwd=install.update._quiet_cwd(), close_fds=True)
    except OSError as e:
        print(f"Uninstall failed: Windows Installer could not be started ({e}). "
              "Remove Eustace from Windows' own list instead: Settings, Apps, Installed apps.")
        return 1
    print("Windows is uninstalling Eustace. Close any other Eustace windows.\n"
          f"Your settings folder is kept: {install.update._UPDATE_HOME}")
    return 0


def _installer_removal() -> int:
    """eustace --installer-removal: run by the installer, without a window, just before it deletes the program
    (whether the uninstall was asked for here or in Windows' list of apps). Never run for an update."""
    leftovers: list[str] = []
    _remove_outside_the_program(leftovers)
    for left in leftovers:   # nothing of this process is using them: the installer started it, not eustace.cmd
        for remove, path in ((os.remove, left), (os.rmdir, os.path.dirname(left))):
            try:
                remove(path)
            except OSError:
                pass
    return 0


def _wait_to_be_read() -> None:
    try:
        input("\nPress Enter to close this window.")
    except (EOFError, KeyboardInterrupt):
        pass


def _uninstall(args: list[str]) -> int:
    """eustace --uninstall [--yes]: removes the star font and the program. The settings folder (API key, config,
    saved sessions, audit log) is never deleted. Returns the exit code."""
    if not install.startcmd._is_installed():
        # a folder of source code has nothing to remove, and what is outside it belongs to an install, if there is one
        print("This copy of Eustace is a folder of source code that is run where it lies, not an install, so "
              "there is nothing to uninstall. To remove an installed Eustace, run its own  --uninstall .")
        return 1
    # Windows' list of installed apps starts this in a window that closes with it (--window), so whatever ends
    # it here, before the uninstall window opens, waits to be read.
    wait = _wait_to_be_read if "--window" in args else (lambda: None)
    if "--yes" not in args:
        try:
            answer = input(f"Uninstall Eustace v{core.base.VERSION} and its font? Your settings folder is kept\n"
                           f"({install.update._UPDATE_HOME}: API key, config, saved sessions, audit log). [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Nothing was changed. Eustace is still installed.")
            wait()
            return 0
    record = install.update._installer_record()
    if record:
        return _uninstall_by_installer(record)
    # The copy of Python the install fetched goes too unless the person says no. It is only ever this one folder,
    # which Eustace put there and nothing else uses (_fetched_python), so the answer most people mean is yes.
    fetched = _fetched_python()
    if fetched and "--yes" not in args:
        try:
            answer = input("\nInstalling Eustace also put its own copy of Python on this PC. Nothing else uses it:\n"
                           f"{fetched}\nRemove it as well? (Enter for yes) [Y/n] ")
        except EOFError:
            answer = "n"   # nobody is there to answer: what was not asked about stays
        if answer.strip().lower() not in ("", "y", "yes"):
            fetched = ""
    fonts = "|".join(install.font._installed_font_files())
    leftovers: list[str] = []  # deleted by the uninstall window, once this process is gone
    _remove_outside_the_program(leftovers)
    command, hint = _uninstall_command()
    os.makedirs(install.update._UPDATE_HOME, exist_ok=True)
    try:
        subprocess.Popen(
            [command[0], "-c", _UNINSTALL_HELPER, str(os.getpid()), json.dumps(command), fonts, hint] + leftovers,
            cwd=install.update._UPDATE_HOME, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0), close_fds=True,
            env={**os.environ, "EUSTACE_UNINSTALL_VENV": _pipx_environment(), "EUSTACE_UNINSTALL_PYTHON": fetched})
    except OSError as e:
        print(f"Uninstall failed: the uninstaller could not be started ({e}). {hint}")
        wait()
        return 1
    print("Uninstalling in a new window. Close any other Eustace windows.\n"
          f"Your settings folder is kept: {install.update._UPDATE_HOME}")
    return 0
