"""The install block (eustace --handover)."""

import os
import subprocess
import sys

import eustace.install.startcmd  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, install

# --- The install block (eustace --handover) ---
# install-block.ps1 is what a new user is sent: a block of PowerShell to paste, which finds Python (or says that
# it is missing), installs Eustace with pipx, says in plain words why a step failed, keeps a log the person can
# send back, and starts Eustace through Python. It has to be pasted text because on a PC with no Python, nothing
# of Eustace's can run yet. It ships with the program so that the copy handed over is the installed version's.
INSTALL_BLOCK_FILE = "install-block.ps1"


def _install_block_text() -> str | None:
    """The block as shipped with this install, or the one beside this file in a source folder."""
    for path in (os.path.join(install.update._share_root(), INSTALL_BLOCK_FILE),
                 os.path.join(os.path.dirname(os.path.realpath(core.base.CLI_FILE)), INSTALL_BLOCK_FILE)):
        try:
            with open(path, encoding="ascii") as f:
                return f.read()
        except (OSError, UnicodeError):
            continue
    return None


def _to_clipboard(text: str) -> bool:
    """Puts text on the Windows clipboard through clip.exe, named by its full path. True when that worked."""
    if not install.startcmd._on_windows():
        return False
    clip = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "clip.exe")
    try:
        # UTF-16 with its mark is the one encoding clip.exe reads the same on every PC
        done = subprocess.run([clip], input=text.encode("utf-16"), stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=30, creationflags=install.startcmd._NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def _handover_command() -> int:
    """eustace --handover: prints the install block and puts it on the clipboard. The block alone goes to
    standard output, so it can be sent to a file; what to do with it is said beside it."""
    text = _install_block_text()
    if text is None:
        print(f"{INSTALL_BLOCK_FILE} is missing from this install. Run  eustace --update  and try again.", file=sys.stderr)
        return 1
    sys.stdout.write(text if text.endswith("\n") else text + "\n")
    sys.stdout.flush()
    copied = _to_clipboard(text.replace("\n", "\r\n"))  # Windows line ends: what a console expects of pasted text
    print(("\nThat block is on your clipboard. " if copied else "\nCopy the block above, from  & {  to the last  }. ")
          + "Paste it into a message as it is. The person who gets it pastes it into PowerShell and presses "
          "Enter: it installs Eustace for their account, or says what is missing.", file=sys.stderr)
    return 0
