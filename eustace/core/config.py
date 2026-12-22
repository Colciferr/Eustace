"""config.json: reading it and changing it."""

import json
import os

import eustace.core.backend  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core


def _write_atomic(path: str, write) -> None:
    """Writes a whole text file through a temp file beside it and os.replace, so a write that is interrupted (a
    crash, a full disk, the power) leaves the file as it was: never empty, never half written. write(f) puts
    the content into the open file."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            write(f)
            f.flush()
            os.fsync(f.fileno())   # on the disk before it takes the old file's place
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _write_json_atomic(path: str, data) -> None:
    """Writes JSON that way, so a crash mid-write cannot leave a truncated file."""
    _write_atomic(path, lambda f: json.dump(data, f, ensure_ascii=False, indent=2))


def _read_config() -> dict:
    """<EUSTACE_HOME>/config.json as a dict ({} when missing or unreadable)."""
    try:
        with open(core.env.CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _update_config(**changes) -> None:
    """Merges the given keys into config.json; a failed write is not fatal (the setting just does not persist)."""
    try:
        _write_json_atomic(core.env.CONFIG_PATH, {**_read_config(), **changes})
    except OSError:
        pass
