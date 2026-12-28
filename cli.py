"""Eustace's front door. The program itself is the eustace package beside this file.

"eustace" on the command line is cli:main, "python -m cli" and "python cli.py" run this file, and an update made
by an earlier version starts the new one with "python -m cli --post-update". Importing this file loads the whole
program; flags such as --version and --update are handled on the way, before anything else is set up.

The flags are loaded by themselves first. They need Python and nothing else, so  --fix ,  --update  and
--uninstall  still run on the day a library the rest of Eustace needs is missing or will not load, which is the
day they are needed.
"""
import sys as _sys

import eustace.core.flags as _flags  # handles a flag that does one thing and exits; needs no library

try:
    if _flags.core.base.truststore is None:
        raise _flags.core.base.TRUSTSTORE_ERROR
    import eustace.program.main as _program  # the last module: importing it loads all the others, in order
except ImportError as _error:
    if not _flags.core.base.PLAIN_START_ERRORS or not _flags.install.startcmd._is_installed():
        raise   # the check's own look, or a folder of source code: both want the error itself
    raise SystemExit(_flags.install.doctor._cannot_start(_error, "--window" in _sys.argv[1:]))


def main():
    """Starts Eustace: what the "eustace" command runs."""
    return _program.main()


if __name__ == "__main__":
    main()
