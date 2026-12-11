"""The version, and what has to be in place before anything else loads."""

import os
import sys
import truststore

# cli.py, the file Eustace is started through, lies beside this package. Code that asks where Eustace is
# installed, or what lies beside it in a source checkout, asks about that file.
CLI_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "cli.py")

truststore.inject_into_ssl()

VERSION = "2.24.1"

# When output is redirected to a file or pipe, Windows uses the ANSI code page, which cannot encode the symbols
# printed here; degrade to "?" instead of crashing mid-turn.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except Exception:
        pass
