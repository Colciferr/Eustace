"""The version, and what has to be in place before anything else loads."""

import os
import sys

# The flags that mend, update or remove an install are handled before the rest of Eustace loads, and they are
# for the day a library is missing. So this one, the only library needed that early, may be missing here:
# cli.py refuses to start the program itself without it.
try:
    import truststore
except ImportError as _error:
    truststore, TRUSTSTORE_ERROR = None, _error
# A start of an install that cannot load the rest of Eustace says so in plain words (cli.py). The check's
# second Python switches this off: it wants the error itself, to say what is missing and fetch it.
PLAIN_START_ERRORS = True

# cli.py, the file Eustace is started through, lies beside this package. Code that asks where Eustace is
# installed, or what lies beside it in a source checkout, asks about that file.
CLI_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "cli.py")

if truststore is not None:
    truststore.inject_into_ssl()

VERSION = "3.25.12"

# When output is redirected to a file or pipe, Windows uses the ANSI code page, which cannot encode the symbols
# printed here; degrade to "?" instead of crashing mid-turn.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except Exception:
        pass
