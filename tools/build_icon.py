"""Builds fonts/eustace.ico, the icon of the shortcuts and of the installer: the tuxedo cat. The head is
drawn for 16, 24, 32 and 48 pixels and the sitting cat for 64 and 256, each from the grids in
eustace/ui/logo.py, which also writes the file. Nothing is scaled except by whole numbers.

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
