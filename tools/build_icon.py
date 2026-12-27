"""Builds fonts/eustace.ico, the icon of the shortcuts and of the installer: the tuxedo cat. Below 48 pixels
(a title bar, the taskbar) it is the head; from 48 up (the desktop) it is the sitting cat. Every size Windows
asks for has its own picture from the grids in eustace/ui/logo.py, which also writes the file, so Windows never
has to shrink one, and nothing is scaled except by whole numbers.

    python tools/build_icon.py

Run this only when the drawing changes: the built icon is committed, and tests/test_logo.py checks it against
the grids. Nothing needs to be installed for it.
"""
import os
import runpy

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if __name__ == "__main__":
    logo = runpy.run_path(os.path.join(REPO, "eustace", "ui", "logo.py"))   # as a file: it uses nothing of Eustace
    out = os.path.join(REPO, "fonts", "eustace.ico")
    with open(out, "wb") as f:
        f.write(logo["ico"]())
    print("wrote", out)
