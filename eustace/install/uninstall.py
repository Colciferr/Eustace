"""Uninstall (eustace --uninstall), and whether this copy is an install at all."""

import json
import os
import subprocess
import sys

import eustace.install.wtfont  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, install

# --- Uninstall (eustace --uninstall) ---
# Runs in its own console window after this process has exited, under the Python Eustace's environment was made
# from: neither eustace.exe nor the environment's own python.exe can be deleted while it is running.
# argv: pid to wait for, the uninstall command as JSON, the font files to delete (joined with "|", "" for none),
# what to tell the user if the command fails, then any files to delete without a word, each with its folder when
# that leaves the folder empty (eustace.cmd: it may be what started the process this one waits for).
_UNINSTALL_HELPER = r"""
import ctypes, datetime, json, os, subprocess, sys, time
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
    print("[ok] Eustace is uninstalled. Your settings folder was kept:", os.getcwd())
else:
    print("[!!] The uninstall command failed. " + hint)
if not os.environ.get("EUSTACE_UPDATE_NO_PAUSE"):
    try:
        input("\nPress Enter to close this window.")
    except EOFError:
        pass
sys.exit(code)
"""


def _uninstall_command() -> tuple[list[str], str]:
    """(the command that removes this install, what to tell the user if it fails). An install made by the install
    block is a pipx environment and is removed whole, with its eustace.exe; any other install is removed with pip.
    pipx finds an environment by its folder's name, so that name is the one passed."""
    if os.path.isfile(os.path.join(sys.prefix, "pipx_metadata.json")):
        base = getattr(sys, "_base_executable", None) or sys.executable
        venv = os.path.basename(os.path.normpath(sys.prefix)) or install.update._DIST_NAME
        return ([base, "-m", "pipx", "uninstall", venv],
                f"Close every Eustace window and run:  & '{base}' -m pipx uninstall {venv}")
    return ([sys.executable, "-m", "pip", "uninstall", "-y", install.update._DIST_NAME],
            f"Close every Eustace window and run:  python -m pip uninstall {install.update._DIST_NAME}")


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
            for line in install.shortcut._remove_shortcuts():
                print(line)
    except Exception as e:
        print(f"[!!] Could not remove the shortcut ({e}); carrying on with the program.")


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


def _uninstall(args: list[str]) -> int:
    """eustace --uninstall [--yes]: removes the star font and the program. The settings folder (API key, config,
    saved sessions, audit log) is never deleted. Returns the exit code."""
    if "--yes" not in args:
        try:
            answer = input(f"Uninstall Eustace v{core.base.VERSION} and its font? Your settings folder is kept\n"
                           f"({install.update._UPDATE_HOME}: API key, config, saved sessions, audit log). [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Nothing was changed.")
            return 0
    record = install.update._installer_record()
    if record:
        return _uninstall_by_installer(record)
    fonts = "|".join(install.font._installed_font_files())
    leftovers: list[str] = []  # deleted by the uninstall window, once this process is gone
    _remove_outside_the_program(leftovers)
    command, hint = _uninstall_command()
    os.makedirs(install.update._UPDATE_HOME, exist_ok=True)
    try:
        subprocess.Popen(
            [command[0], "-c", _UNINSTALL_HELPER, str(os.getpid()), json.dumps(command), fonts, hint] + leftovers,
            cwd=install.update._UPDATE_HOME, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0), close_fds=True)
    except OSError as e:
        print(f"Uninstall failed: the uninstaller could not be started ({e}). {hint}")
        return 1
    print("Uninstalling in a new window. Close any other Eustace windows.\n"
          f"Your settings folder is kept: {install.update._UPDATE_HOME}")
    return 0
