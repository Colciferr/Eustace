"""The log: what libraries report, kept off the screen."""

import io
import logging
import os
import threading

import eustace.core.env  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, install

# --- The log: what libraries report, kept off the screen ---
# Python writes a library's warning to the console when nobody has said where warnings go. pypdf alone reports
# dozens of lines for one ordinary PDF, and in the full-screen view they landed on top of the conversation and
# the input box. Everything reported through logging or warnings goes to this file instead, and so does
# anything written to sys.stderr while the full-screen view is up.
LOG_NAME = "eustace.log"
LOG_MAX_BYTES = 1_000_000
LOG_LINE_MAX = 2000
_LOG_STATE: dict = {"warnings": 0, "handler": None}


def _log_path() -> str:
    return os.path.join(core.env.EUSTACE_HOME, LOG_NAME)


class _LogFile(logging.Handler):
    """Appends each record to the log. The file is opened for each record and closed again, so two Eustace
    windows share one log and a failure to write is never reported on the console."""

    def emit(self, record):
        try:
            if record.levelno >= logging.WARNING:
                _LOG_STATE["warnings"] += 1
            line = " ".join(self.format(record).split())
            if len(line) > LOG_LINE_MAX:
                line = line[:LOG_LINE_MAX] + " [cut]"
            os.makedirs(core.env.EUSTACE_HOME, exist_ok=True)
            with open(_log_path(), "a", encoding="utf-8", errors="replace") as f:
                f.write(line + "\n")
        except Exception:
            pass


def _trim_log(path: str = "", most: int = LOG_MAX_BYTES) -> None:
    """Keeps the newer half of a log (the library log, or the one named) that has grown past `most` bytes."""
    try:
        path = path or _log_path()
        if os.path.getsize(path) <= most:
            return
        with open(path, "rb") as f:
            f.seek(-most // 2, os.SEEK_END)
            kept = f.read()
        with open(path, "wb") as f:
            f.write(kept[kept.find(b"\n") + 1:])
    except OSError:
        pass


def _setup_logging() -> None:
    """Sends everything reported through logging and warnings to the log file. Called once at startup; calling
    it again changes nothing."""
    if _LOG_STATE["handler"] is None:
        _LOG_STATE["handler"] = _LogFile()
        _LOG_STATE["handler"].setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    if _LOG_STATE["handler"] not in root.handlers:
        root.addHandler(_LOG_STATE["handler"])
    logging.captureWarnings(True)
    _trim_log()


class _LogStream(io.TextIOBase):
    """Stands in for sys.stderr while the full-screen view is up: whole lines go to the log."""

    def __init__(self):
        self._pending = ""
        self._lock = threading.Lock()

    def writable(self) -> bool:
        return True

    def isatty(self) -> bool:
        return False

    def write(self, text) -> int:
        text = str(text)
        with self._lock:
            *lines, self._pending = (self._pending + text).split("\n")
        for line in lines:
            if line.strip():
                install.font._LOG.warning("stderr: %s", line.rstrip())
        return len(text)

    def flush(self) -> None:
        with self._lock:
            line, self._pending = self._pending, ""
        if line.strip():
            install.font._LOG.warning("stderr: %s", line.rstrip())
