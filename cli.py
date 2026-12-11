"""Eustace's front door. The program itself is the eustace package beside this file.

"eustace" on the command line is cli:main, "python -m cli" and "python cli.py" run this file, and an update made
by an earlier version starts the new one with "python -m cli --post-update". Importing this file loads the whole
program; flags such as --version and --update are handled on the way, before anything else is set up.
"""
import eustace.program.main as _program  # the last module: importing it loads all the others, in order


def main():
    """Starts Eustace: what the "eustace" command runs."""
    return _program.main()


if __name__ == "__main__":
    main()
