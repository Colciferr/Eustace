"""Install-Eustace.cmd: the install block (install-block.ps1) as one file to double-click.

    python installer/install_file.py OUT

Some PCs let no .msi run at all ("The system administrator has set policies to prevent this installation"), and
not everyone will open PowerShell and paste. This file is for them. It is a few lines of batch file, then a line
that says ::BLOCK, then install-block.ps1 exactly as it is in the repository. The batch lines start the Windows
PowerShell that is part of Windows and have it read this same file, take what follows the ::BLOCK line and run
it, the way pasted lines run: as a command, not as a script file, so the PC's rule about script files (the
execution policy) is not asked. Nothing is unpacked or written beside the file, and no program is started that
Windows did not come with, until the block has found or fetched a signed Python.

What the batch lines may hold is narrow on purpose: no step of the install lives there, so the pasted block and
this file cannot come to differ. tests/test_install_file.py reads the result back; the "handover" and
"constrained-language" jobs in .github/workflows/test.yml double-click it, as far as a test can.
"""

import os
import sys

NAME = "Install-Eustace.cmd"
MARK = "::BLOCK"
HERE = "EUSTACE_INSTALL_FILE"   # the file's own path, for PowerShell to read it; the block reads the name too
BLOCK_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "install-block.ps1")

# cmd.exe reads this part. Inside the quoted command nothing is special to it: no percent sign, no caret, no
# double quote. PowerShell gets the path from the environment, never from the command line, so a folder name
# with a quote mark, a space or an ampersand in it changes nothing. The window waits for a key at the end:
# a double-clicked window that closes takes what the install said with it.
HEAD = f"""@echo off
rem Installs Eustace for your account and starts it. Double-click this file. No admin rights needed.
rem Safe to run again. The lines below the {MARK} line are install-block.ps1, which can also be pasted
rem into PowerShell; the lines before it only hand those lines to the PowerShell that is part of Windows.
title Install Eustace
set "{HERE}=%~f0"
"%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -NoLogo -NoProfile -Command "Invoke-Expression ((Get-Content -LiteralPath $env:{HERE} -Raw) -split '\\r?\\n{MARK}\\r?\\n', 2)[1]"
echo.
echo You can close this window.
pause >nul
exit /b 0
{MARK}
"""


def text(block: str) -> str:
    """The file's text for this install block, with Windows line ends throughout: cmd.exe misreads a batch
    file that has none."""
    block = block.replace("\r\n", "\n")
    if not block.isascii():
        raise ValueError("the install block must be ASCII: Windows PowerShell reads this file in the PC's own code page")
    if f"\n{MARK}\n" in block or block.startswith(f"{MARK}\n"):
        raise ValueError(f"the install block has a line that says {MARK}; PowerShell would start in the wrong place")
    return (HEAD + block).replace("\n", "\r\n")


def write(out: str) -> str:
    with open(BLOCK_FILE, encoding="ascii", newline="") as f:
        made = text(f.read())
    folder = os.path.dirname(os.path.abspath(out))
    os.makedirs(folder, exist_ok=True)
    with open(out, "w", encoding="ascii", newline="") as f:
        f.write(made)
    return out


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print(write(sys.argv[1]))
