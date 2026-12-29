"""The check of an install (eustace --fix): what is wrong, what could be fixed, and a report for whoever helps."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
import re
import subprocess
import sys
from urllib.parse import urlsplit

import eustace.install.handover  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, install

# --- The check of an install (eustace --fix) ---
# A PC's rules change under an install that worked: application control starts refusing eustace.exe, a network
# stops answering, a part's compiled code is no longer let through. The person at that PC is rarely the one who
# can read a traceback, and the one who can is somewhere else. So one command looks at everything an install
# rests on, repairs what an account without admin rights can repair, says the rest in plain words, and leaves a
# report with nothing private in it. The report stays on the PC: a file, and the clipboard when something is
# wrong. Sending it is the person's own act, through whatever they use to reach whoever helps them.
# It has to be reachable when "eustace" is not. Three ways lead to it, none through eustace.exe:
#   eustace --fix             when typing "eustace" still works
#   ~\.eustace\fix            a file every start keeps current (fix.cmd); short enough to type from a phone call
#   "Fix Eustace"             in the Start menu, beside Eustace's own shortcut (install.shortcut)
# It is handled as core.flags loads, with nothing but the install group and the standard library, so a broken
# setting, key or dependency cannot stop it. Whether the whole program starts is asked of a second process.
RESCUE_NAME = "fix.cmd"
REPORT_PREFIX = "eustace-report-"
REPORTS_KEPT = 5
SUPPORT_LOG_LINES = 80
_LOG_LINE_MAX = 2000
_SECRET = re.compile(r"(?<![A-Za-z0-9+/_-])(?=[A-Za-z0-9+/_-]*\d)(?=[A-Za-z0-9+/_-]*[A-Za-z])[A-Za-z0-9+/_-]{28,}={0,2}")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_MARK = "EUSTACE-CHECK "
# The libraries a kind of work rests on. Each is imported only when a tool needs it (toolset.files._need), so one
# that will not load takes that kind of work away and nothing else; the check says which.
_PARTS = (("openpyxl", "Excel files"), ("docx", "Word files"), ("pptx", "PowerPoint files"), ("pypdf", "PDF files"),
          ("win32com.client", "Outlook, and saving emails and documents as PDF"),
          ("textual", "the full-screen view in the terminal"))
# Run by a second Python: loads the whole program as a start does, then says what only the whole program knows.
# argv: the folder cli.py is in (already on the path in an install; a source folder needs it named).
_WHOLE_PROGRAM = r"""
import json, sys
folder, modules = sys.argv[1], sys.argv[2:]
sys.argv = sys.argv[:1]   # what is left is read as Eustace's own command line
sys.path.insert(0, folder)
import eustace.core.base
eustace.core.base.PLAIN_START_ERRORS = False   # the error itself, not the words a person is shown
import cli
from urllib.parse import urlsplit
from eustace import core, program
parts = {}
for module in modules:
    try:
        __import__(module)
        parts[module] = ""
    except BaseException as e:
        parts[module] = "%s: %s" % (type(e).__name__, e)
print("EUSTACE-CHECK " + json.dumps({"service": urlsplit(core.backend.BACKEND_BASE_URL).hostname or "",
                                    "parts": parts, "support": program.support._support_report()}))
"""


def _redact(text: str) -> str:
    """The text with this account's folder, the account and PC names, email addresses and anything shaped like
    a key or token replaced by a label."""
    home = os.path.expanduser("~")
    for value, label in ((home, "~"), (home.replace("\\", "/"), "~"), (home.replace("\\", "\\\\"), "~")):
        if len(value) > 3:
            text = re.sub(re.escape(value), lambda m: label, text, flags=re.I)
    text = _EMAIL.sub("<email>", text)
    text = _SECRET.sub("<redacted>", text)
    for value, label in ((os.environ.get("USERNAME") or os.environ.get("USER") or "", "<user>"),
                         (os.environ.get("COMPUTERNAME") or "", "<pc>")):
        if len(value) > 2:
            text = re.sub(rf"(?<![A-Za-z0-9]){re.escape(value)}(?![A-Za-z0-9])", lambda m: label, text, flags=re.I)
    return text


def _tail(path: str) -> list[str]:
    """The last lines of a log, each cut to a sane length; a line saying so when it is empty or not there."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return [line.rstrip("\n")[:_LOG_LINE_MAX] for line in f.readlines()[-SUPPORT_LOG_LINES:]] or ["(empty)"]
    except OSError:
        return ["(not there)"]


def _install_logs() -> list[tuple[str, list[str]]]:
    """(title, last lines) for each log the install group writes in the settings folder."""
    return [(f"End of {name}", _tail(os.path.join(install.update._UPDATE_HOME, name)))
            for name in (install.startcmd._START_LOG, "update.log", "install.log", "uninstall.log")]


# --- The rescue file ---

def _rescue_path() -> str:
    return os.path.join(install.update._UPDATE_HOME, RESCUE_NAME)


def _rescue_bytes() -> bytes:
    """What fix.cmd holds: the check, started through this install's Python by its full path, so neither the PATH
    nor eustace.exe is needed; and one plain line for the day that Python is gone."""
    python = sys.executable.replace("%", "%%")
    text = ("@echo off\r\n"
            f'if not exist "{python}" goto gone\r\n'
            f'"{python}" -P -m eustace --fix %*\r\n'
            "goto :eof\r\n"
            ":gone\r\n"
            f"echo The Python that Eustace was installed with is no longer at {python}\r\n"
            "echo Install Eustace again with the lines you were first sent, or ask whoever sent them.\r\n")
    return text.encode("oem" if install.startcmd._on_windows() else "ascii")


def _ensure_rescue() -> bool:
    """Every start of an install: keeps fix.cmd in the settings folder pointed at this install. True when the
    file is there and current afterwards. Silent, and never a reason not to start."""
    try:
        if not install.startcmd._on_windows() or not install.startcmd._is_installed():
            return False
        data, path = _rescue_bytes(), _rescue_path()
        try:
            with open(path, "rb") as f:
                if f.read() == data:
                    return True
        except OSError:
            pass
        os.makedirs(install.update._UPDATE_HOME, exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return True
    except Exception as e:
        install.font._LOG.warning("could not write %s: %s: %s", RESCUE_NAME, type(e).__name__, e)
        return False


def _remove_rescue() -> bool:
    """For --uninstall. True when the file was there and was this install's to remove: one that starts another
    copy of Eustace still on this PC stays."""
    if install.startcmd._file_is_another_installs(_rescue_path()):
        return False
    try:
        os.remove(_rescue_path())
        return True
    except OSError:
        return False


def _rescue_words() -> str:
    """How to reach the check when typing "eustace" does nothing, as typed in PowerShell."""
    return "~\\.eustace\\" + RESCUE_NAME[:-4]


# --- What is looked at ---

def _why_in_plain_words(error: str) -> str:
    """What a failure to load or start means for the person at the PC, and what, if anything, puts it right."""
    if re.search(r"Application Control|blocked this file|DLL load failed|WinError 4551|0xc0e90002", error, re.I):
        return ("This PC's security rules refuse to load it. Nothing done from this account changes that; the "
                "report says which part, for whoever looks after Eustace.")
    if re.search(r"No module named|ModuleNotFoundError|cannot import name", error):
        return "A part of the install is missing. " + _install_again_words()
    if re.search(r"PermissionError|Access is denied|WinError 5\b", error):
        return "Windows would not let a file be read. Close every Eustace window and run the check again."
    return ""


def _install_again_words() -> str:
    """What puts back an install that the check could not mend. Installing over it keeps the settings folder."""
    if install.update._installer_record():
        return f"Run the Eustace installer again to put it back; your settings are kept. It is at {install.update.INSTALLER_PAGE}"
    return ("Install Eustace again with the file or the lines you were first sent to put it back; "
            "your settings are kept.")


def _is_missing(error: str) -> bool:
    """True when what would not load is not there at all (and so can be fetched), as opposed to refused or broken."""
    return bool(re.search(r"No module named|ModuleNotFoundError", error))


def _put_back() -> str:
    """Has pip install whatever this install's own record says Eustace needs and this Python does not have.
    Eustace itself is not touched, and neither is a library that is there. "" when pip finished, else why not.
    Never for an install the installer made: that folder holds exactly what was built into it."""
    try:
        from importlib import metadata
        needs = [need for need in metadata.requires(install.update._DIST_NAME) or [] if "extra ==" not in need]
    except Exception as e:
        return f"what Eustace needs could not be read from the install ({type(e).__name__}: {e})"
    if not needs:
        return "the install does not say what Eustace needs"
    pip = ([sys.executable, "-P", "-m", "pip", "install", "--disable-pip-version-check"]
           + (["--user"] if install.update._in_user_site() else []) + needs)
    try:
        done = subprocess.run(pip, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=900,
                              cwd=install.update._quiet_cwd(), creationflags=install.startcmd._NO_WINDOW,
                              env=dict(os.environ, PIP_DEFAULT_TIMEOUT=os.environ.get("PIP_DEFAULT_TIMEOUT", "180"),
                                       PIP_RETRIES=os.environ.get("PIP_RETRIES", "10")))
    except (OSError, subprocess.SubprocessError) as e:
        return " ".join(f"{type(e).__name__}: {e}".split())[:300]
    said = [line.strip() for line in (done.stdout or b"").decode("utf-8", "replace").splitlines() if line.strip()]
    install.font._LOG.info("put back missing libraries: exit=%s %s", done.returncode, " | ".join(said[-3:])[:600])
    return "" if done.returncode == 0 else (said[-1][:300] if said else f"pip ended with exit code {done.returncode}")


def _cannot_start(error: BaseException, wait: bool) -> int:
    """A start of an install that could not load all of Eustace: says so in plain words and names the check,
    which runs without the missing part. wait (the shortcut's --window) keeps the window open to be read.
    Returns the exit code."""
    python = sys.executable
    print(f"Eustace cannot start: a part of it is missing or this PC would not load it.\n"
          f"  ({type(error).__name__}: {error})\n\n"
          "To have it checked and repaired:\n"
          '  - open "Fix Eustace" in the Start menu, or\n'
          f"  - type this in PowerShell:  {_rescue_words()}\n"
          f'    (the same thing in full:  & "{python}" -P -m eustace --fix )', file=sys.stderr)
    if wait:
        try:
            input("\nPress Enter to close this window.")
        except (EOFError, KeyboardInterrupt):
            pass
    return 1


def _whole_program() -> dict:
    """Starts a second Python that loads all of Eustace, as a start does. {"error": ""} with "service" (the AI
    service's host), "parts" (module -> why it would not load, "" when it did) and "support" (the support file's
    text) when it loaded; {"error": the last lines it said} when it did not."""
    folder = os.path.dirname(os.path.realpath(core.base.CLI_FILE))
    try:
        done = subprocess.run([sys.executable, "-P", "-c", _WHOLE_PROGRAM, folder] + [module for module, _ in _PARTS],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300,
                              cwd=install.update._quiet_cwd(), creationflags=install.startcmd._NO_WINDOW,
                              env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    except (OSError, subprocess.SubprocessError) as e:
        return {"error": " ".join(f"{type(e).__name__}: {e}".split())[:600]}
    for line in (done.stdout or b"").decode("utf-8", "replace").splitlines():
        if line.startswith(_MARK):
            try:
                found = json.loads(line[len(_MARK):])
                return {"error": "", "service": str(found.get("service") or ""), "parts": dict(found.get("parts") or {}),
                        "support": str(found.get("support") or "")}
            except ValueError:
                break
    said = [line.rstrip() for line in (done.stderr or b"").decode("utf-8", "replace").splitlines() if line.strip()]
    return {"error": "\n".join(said[-12:]) or f"it ended with exit code {done.returncode} and said nothing"}


def _network(service: str) -> list[tuple[str, str, str]]:
    """(what, host, why it does not answer or "") for each place Eustace reaches over the network, asked all at
    once. The AI service counts as reached when it answers at all: without a key its answer is a refusal."""
    places = [("The package index, where releases come from", install.update._RELEASE_FACTS_URL, "GET", False)]
    places += [(f"{name}, {'where the newest code is' if not i else 'the second copy of the code'}",
                pattern.format(ref="main"), "HEAD", False) for i, (name, pattern) in enumerate(install.update.UPDATE_ARCHIVES)]
    if service:
        places.append(("The AI service", f"https://{service}/", "GET", True))

    def ask(place):
        what, url, method, any_answer = place
        why = install.update._url_answers(url, method, timeout=15)
        if any_answer and why.startswith(("the site answered", "it is not there")):
            why = ""
        return what, urlsplit(url).hostname or url, why
    with ThreadPoolExecutor(max_workers=len(places)) as pool:
        return list(pool.map(ask, places))


def _newest_release() -> str:
    """The newest release on PyPI, or "" when its record cannot be read."""
    releases = [r for r in install.update._release_dates() if install.update._RELEASE_RE.fullmatch(r)]
    return max(releases, key=install.update._release_key, default="")


def _last_update_failed() -> str:
    """The last line of update.log when the newest update on record did not install, else ""."""
    last = [line for line in _tail(os.path.join(install.update._UPDATE_HOME, "update.log")) if "exit=" in line][-1:]
    return last[0] if last and not last[0].rstrip().endswith("exit=0") else ""


# --- The check itself ---

def _examine(ask=None, say=print) -> tuple[list[tuple[str, str, str]], str]:
    """Looks at everything and repairs what it can. Returns (findings, the support file's text): each finding is
    (section, mark, text), mark being "ok", ".." (worth knowing, nothing to do) or "!!" (wrong, and still wrong);
    the text is "" when Eustace did not load far enough to write it. say(line) shows progress, since some of this
    takes a while. ask is passed on to the typed command's check (install.startcmd._fix_start)."""
    found: list[tuple[str, str, str]] = []

    def note(section: str, mark: str, text: str) -> None:
        found.append((section, mark, text))

    installed = install.startcmd._on_windows() and install.startcmd._is_installed()
    source, commit = install.update._install_source()
    note("This install", "ok", f"{install.update._describe_install(source, commit)}, Python {sys.version.split()[0]} at {sys.executable}")

    say('Looking at what typing "eustace" does...')
    if installed:
        try:
            for line in install.startcmd._fix_start(ask=ask)["notes"]:
                mark, _, text = line.partition("] ")
                note("The typed command", mark.strip("[") if mark.strip("[") in ("ok", "..", "!!") else "..", text or line)
        except Exception as e:
            note("The typed command", "!!", f"The check of the typed command broke ({type(e).__name__}: {e}).")
        # named for whoever reads the report, and never started: starting one a PC refuses is an error of its own
        for exe in install.startcmd._exe_candidates():
            note("The typed command", "ok", f"{exe} is not used: nobody has signed it, and some PCs refuse to run such a "
                                            "program. Eustace is started through Python, which is signed.")
        try:   # shortcuts that are still there follow the install, as at every start
            for line in install.shortcut._make_shortcuts(only_existing=True)[1] if install.shortcut._mark() else []:
                note("The typed command", "..", f"Shortcut: {line}")
        except Exception as e:
            note("The typed command", "..", f"The shortcuts could not be looked at ({type(e).__name__}: {e}).")
        if _ensure_rescue():
            note("The typed command", "ok", f"If typing eustace ever does nothing, this runs the same check:  {_rescue_words()}")
    else:
        note("The typed command", "..", "Not looked at: this copy is a folder of source code or is not on Windows, "
                                        "so there is no typed command to set up.")

    say("Starting a second copy to see that all of Eustace loads...")
    whole = _whole_program()
    # A library that is not there (an update that stopped partway, a cleanup that took too much) is fetched
    # again, once, and the look is repeated. An install the installer made is left as built.
    absent = sorted(module for module, why in whole.get("parts", {}).items() if _is_missing(why)
                    and not (module == "win32com.client" and install.startcmd._on_windows()))
    if installed and not install.update._installer_record() and (_is_missing(whole["error"]) or absent):
        say("A part of Eustace is missing. Fetching it again (this can take a few minutes)...")
        why_not = _put_back()
        if why_not:
            note("The program", "..", f"A missing part could not be fetched again: {why_not}")
        else:
            before, whole = whole, _whole_program()
            mended = not whole["error"] and not any(_is_missing(whole["parts"].get(module, "")) for module in absent)
            if mended:
                gone = before["error"].splitlines()[-1][:200] if before["error"] else ", ".join(absent) + " was missing"
                note("The program", "ok", f"A part of Eustace was missing and has been put back ({gone}).")
    if whole["error"]:
        last = whole["error"].splitlines()[-1]
        note("The program", "!!", f"Eustace does not start: {last[:400]}" + (f"\n{advice}" if (advice := _why_in_plain_words(whole["error"])) else ""))
    else:
        note("The program", "ok", f"All of Eustace v{core.base.VERSION} loads.")
        for module, feature in _PARTS:
            why = whole["parts"].get(module, "")
            if why and module == "win32com.client" and install.startcmd._on_windows():
                # the one library with a way round it: Windows' own interface, through the signed Python (toolset.com)
                note("The program", "..", f"{module} does not load on this PC ({why[:300]}). {feature[:1].upper() + feature[1:]} "
                                          "go through Windows itself instead, which needs no such library.")
            elif why:
                advice = _why_in_plain_words(why)
                note("The program", "!!", f"{feature[:1].upper() + feature[1:]} will not work: {module} does not load ({why[:300]})."
                     + (f"\n{advice}" if advice else ""))
    failed = _last_update_failed()
    if failed:
        note("The program", "..", f"The last update did not install ({failed.strip()}). The version from before it is still in place.")

    say("Asking the network...")
    reached = {}
    for what, host, why in _network(whole.get("service", "")):
        reached[what.split(",")[0]] = not why
        note("The network", "!!" if why and what == "The AI service" else ".." if why else "ok",
             f"{what} ({host}) " + (f"does not answer this PC: {why}." if why else "answers."))
    if reached.get("The package index"):
        newest = _newest_release()
        if newest and install.update._release_key(newest) > install.update._release_key(core.base.VERSION):
            note("Updates", "..", f"v{newest} is the newest release; this is v{core.base.VERSION}. To get it:  eustace --update latest")
        elif newest:
            note("Updates", "ok", f"This is v{core.base.VERSION}; the newest release is v{newest}, so there is nothing newer to get.")
    elif source == "installer":
        note("Updates", "..", "The list of releases cannot be reached from this PC, so Eustace cannot say whether there is a newer "
                              f"one. The installers are at {install.update.INSTALLER_PAGE}")
    elif reached.get("GitHub") or reached.get("GitLab"):
        note("Updates", "..", "Releases cannot be reached from this PC, but the code can:  eustace --update main")
    else:
        note("Updates", "!!", "Neither releases nor the code can be reached from this PC, so Eustace cannot update here until "
                              "the network lets one of them through.")
    return found, whole.get("support", "")


def _findings_text(found: list[tuple[str, str, str]]) -> str:
    """The findings as the person reads them: a heading for each section, a mark before each line."""
    lines, section = [], None
    for name, mark, text in found:
        if name != section:
            lines.append(("\n" if lines else "") + name)
            section = name
        lines.append(f"  [{mark}] " + text.replace("\n", "\n       "))
    return "\n".join(lines)


def _report_text(found: list[tuple[str, str, str]], support: str) -> str:
    """The whole report, with nothing private in it: the findings, then the support file when all of Eustace
    loaded (it holds the settings and the ends of every log), or the install's own logs when it did not."""
    wrong = sum(1 for _, mark, _ in found if mark == "!!")
    body = (f"== What the check found ({wrong} thing(s) still wrong) ==\n{_findings_text(found)}\n\n"
            + (support or "\n\n".join(f"== {title} ==\n" + "\n".join(rows) for title, rows in _install_logs())))
    return (f"Eustace problem report, written {datetime.now():%Y-%m-%d %H:%M}\n"
            "Left out: the API key, account and PC names, email addresses, and everything typed or read.\n\n"
            + _redact(body) + "\n")


def _write_report(text: str) -> str:
    """Writes the report next to the logs, keeps the newest few of its kind, and returns its path ("" when it
    could not be written)."""
    home = install.update._UPDATE_HOME
    path = os.path.join(home, f"{REPORT_PREFIX}{datetime.now():%Y%m%d-%H%M%S}.txt")
    try:
        os.makedirs(home, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        stamps = sorted({name[len(REPORT_PREFIX):].split(".")[0] for name in os.listdir(home) if name.startswith(REPORT_PREFIX)})
        for name in os.listdir(home):
            if name.startswith(REPORT_PREFIX) and name[len(REPORT_PREFIX):].split(".")[0] in stamps[:-REPORTS_KEPT]:
                os.remove(os.path.join(home, name))
    except OSError:
        return path if os.path.isfile(path) else ""
    return path


def _fix_command(args: list[str]) -> int:
    """eustace --fix: checks this install, repairs what it can, says what is left, and writes the report. With
    something still wrong the report also goes on the clipboard, for the person to paste into a message to
    whoever helps them. Nothing is sent, and no other program is opened. --window (the Start menu's "Fix
    Eustace") waits for Enter at the end, so the window can be read. Returns 0 when nothing is wrong any more."""
    someone = sys.stdin is not None and sys.stdin.isatty()
    print(f"Checking Eustace v{core.base.VERSION} on this PC. This takes a minute or two.\n")
    found, support = _examine(ask=install.startcmd._ask_yes_no if someone else None, say=lambda line: print(f"  {line}", flush=True))
    wrong = sum(1 for _, mark, _ in found if mark == "!!")
    print("\n" + _findings_text(found) + "\n")
    report = _report_text(found, support)
    path = _write_report(report)
    if not wrong:
        print("Nothing is wrong that this check knows of." + (f" What it found is in {path}, should someone ask for it." if path else ""))
    else:
        # the clipboard is the person's own: it is taken only when there is something for them to send
        copied = install.handover._to_clipboard(report.replace("\n", "\r\n"))
        print(f"{wrong} thing(s) are still wrong (the lines marked [!!]).")
        where = " and ".join(([f"in {path}"] if path else []) + (["on your clipboard"] if copied else []))
        if where:
            print(f"The report is {where}.\n"
                  "It leaves out the API key, your name, this PC's name and everything you typed or Eustace read.\n"
                  "Nothing was sent. To send it, " + ("paste it" if copied else "attach that file or paste its text")
                  + " into a message to whoever helps you with Eustace.")
        else:
            print("The report could not be written or copied; send what is shown above.")
    if "--window" in args:
        try:
            input("\nPress Enter to close this window.")
        except (EOFError, KeyboardInterrupt):
            pass
    return 0 if not wrong else 1
