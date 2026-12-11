"""Run by the checks, with the Python that has Eustace installed: python tests/startup_guard.py

Fails when starting Eustace loads a compiled file from outside Python itself. On a PC whose application control
loads only signed code, each such file is refused ("An Application Control policy has blocked this file") and
Eustace does not start; Python's own compiled files are signed by the Python Software Foundation and load. Also
fails when the installed Eustace asks for the OpenAI SDK or its compiled parts again."""
import importlib.metadata
import os
import re
import sys

COMPILED = (".pyd", ".dll", ".so", ".dylib")
NOT_WANTED = {"openai", "pydantic", "pydantic-core", "jiter", "httpx"}


def name_of(requirement: str) -> str:
    return re.split(r"[\s;<>=!~\[(]", requirement.strip(), maxsplit=1)[0].lower().replace("_", "-")


def main() -> int:
    sys.argv = sys.argv[:1]
    import cli  # noqa: F401  (everything Eustace loads to start)
    import eustace
    own = [os.path.normcase(os.path.realpath(p)) for p in {sys.base_prefix, sys.base_exec_prefix}]
    packages = os.sep + "site-packages" + os.sep
    loaded = []
    for name, module in sorted(sys.modules.items()):
        path = getattr(module, "__file__", None) or ""
        if not path.lower().endswith(COMPILED):
            continue
        real = os.path.normcase(os.path.realpath(path))
        if packages in real or not any(real.startswith(base + os.sep) for base in own):
            loaded.append(f"{name}: {path}")
    try:
        asked = sorted(NOT_WANTED & {name_of(r) for r in importlib.metadata.requires("eustace") or []})
    except importlib.metadata.PackageNotFoundError:
        print("Eustace is not installed in this Python, so what it asks for cannot be read.")
        return 1
    for line in loaded:
        print("compiled file loaded at startup:", line)
    for name in asked:
        print("the package asks for:", name)
    if loaded or asked:
        return 1
    print(f"Eustace {eustace.core.base.VERSION} starts with no compiled file from outside Python, and does not ask for the OpenAI SDK.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
