"""python -m eustace: starts Eustace with nothing but Python.

pip also makes eustace.exe, a small program that starts Python with this same code. Nobody has signed it, and
some PCs refuse to run such a program (application control), while Python itself runs. This module is the way in
that needs no eustace.exe, and the only one Eustace sets up: the typed word "eustace", the shortcuts and the fix
file all come through here (see eustace/install/startcmd.py).

The program is started through cli.py. Importing it handles flags such as --version and --update, as it does for
the .exe.
"""
import os
import sys

# "python -m" puts the folder it is started in first on the module path. Eustace is started in the folder the
# user works in, and nothing in that folder may be imported in place of Eustace's own code or a library's
# (a file there named cli.py, openai.py or rich.py would be). Take it off again before anything else is imported.
# The commands Eustace sets up pass -P, which keeps it off from the start. A source checkout started from its
# own folder is the one case where that folder is the right one.
if (not sys.flags.safe_path and sys.path
        and os.path.abspath(sys.path[0] or os.getcwd()) == os.path.abspath(os.getcwd())
        and os.path.abspath(os.getcwd()) != os.path.dirname(os.path.dirname(os.path.abspath(__file__)))):
    del sys.path[0]

from cli import main  # noqa: E402

if __name__ == "__main__":
    main()
