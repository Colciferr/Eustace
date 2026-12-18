"""How Eustace was started (dev mode, -p) and where its settings folder is."""

import os
import sys
from dotenv import load_dotenv

import eustace.core.policy  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core

DEV_MODE = "--devmode" in core.flags._ARGS
if DEV_MODE and core.policy._devmode_refusal(core.policy._domain_joined()):
    print(core.policy._devmode_refusal(core.policy._domain_joined()), file=sys.stderr)
    raise SystemExit(2)
START_IN_AUTO_MODE = "--auto" in core.flags._ARGS
# -p: one request with no window and nobody to ask (see HEADLESS, near the end). HEADLESS_ALLOW holds the kinds
# of request --allow lets through for that run.
HEADLESS = any(flag in core.flags._ARGS for flag in core.flags._PRINT_FLAGS)
HEADLESS_ALLOW: set[str] = set()
if "--allow" in core.flags._ARGS:
    _words = [w.strip().lower() for w in (core.flags._flag_value(core.flags._ARGS, "--allow") or "").split(",") if w.strip()]
    _bad = [w for w in _words if w not in core.flags.HEADLESS_ALLOWABLE]
    if not HEADLESS or not _words or _bad:
        print("--allow goes with -p and takes a list such as outlook,web: any of " + ", ".join(core.flags.HEADLESS_ALLOWABLE) + "."
              + (f' It does not know "{_bad[0]}".' if _bad else ""), file=sys.stderr)
        raise SystemExit(2)
    HEADLESS_ALLOW = {kind for word in _words for kind in core.flags.HEADLESS_ALLOWABLE[word]}

# Look for .env in C:\Users\<Username>\.eustace\.env  (dev mode: ~\.eustace-dev\.env)
EUSTACE_HOME = os.path.join(os.path.expanduser("~"), ".eustace-dev" if DEV_MODE else ".eustace")
global_env_path = os.path.join(EUSTACE_HOME, ".env")
if os.path.exists(global_env_path):
    load_dotenv(global_env_path)
else:
    # Fallback to the .env beside cli.py, and only that one: a search up through the folders above it would
    # take the service's address and the key from a file anyone who can write there put in place
    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"))

CONFIG_PATH = os.path.join(EUSTACE_HOME, "config.json")
