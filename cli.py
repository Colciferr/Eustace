"""Eustace's front door. The program itself is the eustace package beside this file.

"eustace" on the command line is cli:main, "python -m cli" and "python cli.py" run this file, and an update made
by an earlier version starts the new one with "python -m cli --post-update". Importing this file loads the whole
program; flags such as --version and --update are handled on the way, before anything else is set up.

Every name in the program can also be read and replaced through this module (cli.console, cli.MODEL), wherever
it now lives. That is how the tests reach it.
"""
import sys as _sys
import types as _types

import eustace as _eustace
import eustace.program.main as _program  # the last module: importing it loads all the others, in order

_MODULES = [_sys.modules["eustace." + name] for name in _eustace.MODULES]


def main():
    """Starts Eustace: what the "eustace" command runs."""
    return _program.main()


class _FrontDoor(_types.ModuleType):
    """This module, with every name of the program behind it."""
    _gone: set = set()     # names a test's patch has taken away for a moment (mock deletes, then puts back)

    def __getattr__(self, name):
        if name not in _FrontDoor._gone:
            for module in _MODULES:
                if name in vars(module):
                    return vars(module)[name]
        raise AttributeError(f"Eustace has no name {name!r}")

    def __setattr__(self, name, value):
        _FrontDoor._gone.discard(name)
        homes = [] if name in vars(self) else [m for m in _MODULES if name in vars(m)]
        if not homes:
            return super().__setattr__(name, value)
        for module in homes:      # a name of the program has one home; a library's name (os, time) has several
            setattr(module, name, value)

    def __delattr__(self, name):
        if name in vars(self):
            return super().__delattr__(name)
        _FrontDoor._gone.add(name)

    def __dir__(self):
        return sorted(set(super().__dir__()) | {name for m in _MODULES for name in vars(m)})


_sys.modules[__name__].__class__ = _FrontDoor

if __name__ == "__main__":
    main()
