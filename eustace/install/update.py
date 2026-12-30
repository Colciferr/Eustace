"""Self-update (eustace --update) and what runs after an update."""

from datetime import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

import eustace.core.base  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, install

# --- Self-update (eustace --update) ---
# Defined and handled before anything below is configured, so an update still works when the config, the API key
# or a dependency is broken. Nothing here is a model tool.
UPDATE_REPO_URL = "https://github.com/Colciferr/eustace.git"
# The same repository as plain downloads, for a PC with no git or no route to GitHub: GitHub's own archive, then
# the GitLab copy (.github/workflows/mirror.yml pushes every branch and tag there). {ref} is a branch, tag or commit.
UPDATE_ARCHIVES = (("GitHub", "https://github.com/Colciferr/eustace/archive/{ref}.zip"),
                   ("GitLab", "https://gitlab.com/Colciferr/eustace/-/archive/{ref}/archive.zip"))
_DIST_NAME = "eustace"  # the name in pyproject.toml, and on the package index
# "eustace --update 2.4.0" names a release on the package index; any other name is a branch, tag or commit in git
_RELEASE_RE = re.compile(r"\d+\.\d+\.\d+")
# system_prompt.md as installed with this version (pyproject.toml data-files). A persona the user keeps in
# ~/.eustace is theirs; this copy is what a later update compares that one against.


def _in_user_site() -> bool:
    """True when this program was installed with "pip install --user" (into the account's own site-packages,
    with no environment of its own) instead of by pipx or into a virtual environment."""
    import site
    try:
        user_site = os.path.normcase(os.path.realpath(site.getusersitepackages()))
        here = os.path.normcase(os.path.dirname(os.path.realpath(core.base.CLI_FILE)))
    except Exception:
        return False
    return here == user_site


def _share_root() -> str:
    """The folder this install's data files are in (pyproject.toml data-files). pip puts them under the
    environment's folder, or under the account's Python folder for a "pip install --user"."""
    import site
    base = sys.prefix
    if _in_user_site():
        try:
            base = site.getuserbase()
        except Exception:
            pass
    return os.path.join(base, "share", "eustace")


SHIPPED_PROMPT_PATH = os.path.join(_share_root(), "system_prompt.md")
_UPDATE_HOME = os.path.join(os.path.expanduser("~"), ".eustace")
_UPDATE_REF_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")

# What pip is asked to do, the same in the console window and behind the update screen.
_UPDATE_STEPS = r"""pip = [sys.executable, "-P", "-m", "pip", "install", "--disable-pip-version-check"]
if sys.argv[5:6] == ["user"]:
    pip.append("--user")  # without it pip would put a second copy in Python's own folder, behind the old one
if "==" in spec or " @ " in spec:
    # a release from the index: pip's remembered list of releases may be older than the one being asked for.
    # A download of a branch: the copy pip remembers may be the branch as it was
    pip.append("--no-cache-dir")
# 1. The requirement as it is. For a release with another version number that is the whole update. For a commit
#    or a download it brings anything this version newly depends on, while the working install is still in place.
# 2. Eustace itself, forced (and limited to Eustace by --no-deps): pip leaves a package alone when its version
#    number is unchanged, even for a newer commit. Not for a release with another number: step 1 has installed
#    it, and a second download that fails would report an update that worked as one that did not.
steps = [pip + [spec]]
if "==" not in spec or spec.endswith("==" + old_version):
    steps.append(pip + ["--upgrade", "--force-reinstall", "--no-deps", spec])
"""

# Runs in its own console window after this process has exited: Windows will not replace eustace.exe while it
# is running. argv: pid to wait for, pip requirement, old version, hash of the old shipped persona, and "user"
# when this install is a "pip install --user" one (the new version then has to go to the same place).
_UPDATE_HELPER = r"""
import ctypes, datetime, os, subprocess, sys, time
pid, spec, old_version, old_hash = int(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
print("== Eustace update ==")
print("This window installs the update. It can take a few minutes. Leave it open; it says when it is done.")
sys.stdout.flush()
try:
    k32 = ctypes.windll.kernel32
    k32.SetConsoleTitleW("Eustace update")
    handle = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if handle:
        k32.WaitForSingleObject(handle, 60000)
        k32.CloseHandle(handle)
except Exception:
    pass
time.sleep(1)
os.environ.setdefault("PIP_DEFAULT_TIMEOUT", "180")  # the same patience the install block gives slow, scanned networks
os.environ.setdefault("PIP_RETRIES", "10")
print("Installing", spec)
#STEPS#
code = 1
for step in steps:
    for attempt in range(3):
        code = subprocess.call(step)
        if code == 0:
            break
        time.sleep(3)
    if code != 0:
        break
try:
    with open(os.path.join(os.getcwd(), "update.log"), "a", encoding="utf-8") as log:
        log.write("%s %s exit=%d\n" % (datetime.datetime.now().isoformat(timespec="seconds"), spec, code))
except OSError:
    pass
if code == 0:
    subprocess.call([sys.executable, "-P", "-m", "cli", "--post-update", old_version, old_hash])
else:
    try:   # what is installed now, asked of it: a step can fail after an earlier one has changed the install
        now = subprocess.check_output([sys.executable, "-P", "-m", "cli", "--version"], stderr=subprocess.DEVNULL,
                                      stdin=subprocess.DEVNULL, timeout=120).decode("utf-8", "replace").strip().splitlines()[-1:]
    except Exception:
        now = None
    print()
    if now is None:
        print("[!!] The update stopped partway, and Eustace does not answer now.")
        print('     Close every other Eustace window, then open "Fix Eustace" in the Start menu (or run  eustace --fix ).')
    elif now == ["Eustace v" + old_version]:
        print("[!!] The update did not install. Eustace v%s is still in place." % old_version)
    else:
        print("[!!] The update stopped before it had finished. What is installed now: %s" % " ".join(now))
    print("     To try again: close every other Eustace window, start Eustace and choose Update again")
    print("     (or run  eustace --update ).")
    if "--no-cache-dir" not in pip:
        print("     If the error above is a timeout, try again: finished downloads are kept.")
    print("     For a check of this PC and a report to send to whoever helps you:  eustace --fix")
if not os.environ.get("EUSTACE_UPDATE_NO_PAUSE"):
    try:
        if code == 0:
            # The person was in Eustace a minute ago: one key brings it back, in this window, in the folder
            # they were working in. Closing the window leaves it for later.
            input("\nPress Enter to start Eustace again. (To leave it for later, close this window.)")
            folder = os.environ.get("EUSTACE_UPDATE_START_IN", "")
            sys.exit(subprocess.call([sys.executable, "-P", "-m", "eustace", "--window"],
                                     cwd=folder if folder and os.path.isdir(folder) else None))
        input("\nPress Enter to close this window.")
    except (EOFError, KeyboardInterrupt):
        pass
sys.exit(code)
""".replace("#STEPS#\n", _UPDATE_STEPS)


# The update screen. Runs with no console of its own after Eustace has handed its window over: it serves one page
# on 127.0.0.1 (the page Eustace's window is sent to), installs the update with pip while the page shows how far
# it is, and then starts Eustace again, which takes the same window back. argv as for _UPDATE_HELPER. Nothing on
# the page can change anything: it reads the state, and after a failure it can ask for Eustace to be opened.
_UPDATE_PAGE_HELPER = r"""
import ctypes, datetime, http.server, json, os, secrets, subprocess, sys, threading, time
pid, spec, old_version, old_hash = int(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
home, token = os.getcwd(), secrets.token_urlsafe(16)
S = {"stage": "Preparing...", "percent": 3, "failed": "", "detail": "", "go": "", "can_start": False, "over": False,
     "old": old_version, "new": spec.partition("==")[2]}
seen, start_wanted, output, last = [0.0], threading.Event(), [], [0]   # last: where the newest try of pip begins in output
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def do_GET(self):
        what = self.path[len(token) + 2:] if self.path.startswith("/" + token + "/") else None
        if not self.headers.get("Host", "").startswith("127.0.0.1:") or what not in ("", "state", "start"):
            self.send_error(404)
            return
        if what == "state":
            seen[0] = time.monotonic()
        elif what == "start":
            start_wanted.set()
        body = PAGE.encode("utf-8") if what == "" else json.dumps(S).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8" if what == "" else "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

def page_is_open():
    return time.monotonic() - seen[0] < 3

def run(step):
    # pip's own lines say how far it is: what it fetches, then what it installs
    last[0] = len(output)
    try:
        done = subprocess.Popen(step, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                encoding="utf-8", errors="replace", creationflags=HIDDEN)
    except OSError as e:
        output.append("pip could not be started: %s" % e)
        return 1
    for line in done.stdout:
        output.append(line.rstrip())
        if line.startswith(("Collecting", "Downloading", "  Downloading")) and S["percent"] < 60:
            S.update(stage="Downloading update...", percent=round(S["percent"] + (60 - S["percent"]) * 0.2))
        elif line.startswith("Installing collected packages"):
            S.update(stage="Installing update...", percent=max(S["percent"], 70))
        elif line.startswith("Successfully installed"):
            S.update(percent=max(S["percent"], 85))
    return done.wait()

def start_eustace():
    # Eustace starts with a console of its own, which it hides once its page is up. While this page is open it
    # is told to leave its address here and not to open a window: the page goes there, so the window stays one.
    S.update(stage="Restarting Eustace...", percent=97, failed="", detail="")
    note = os.path.join(home, "update-window.txt")
    env = dict(os.environ)
    try:
        os.remove(note)
    except OSError:
        pass
    if page_is_open():
        env["EUSTACE_WINDOW_HANDOFF"] = note
    folder, info = os.environ.get("EUSTACE_UPDATE_START_IN", ""), None
    if hasattr(subprocess, "STARTUPINFO"):
        info = subprocess.STARTUPINFO()
        info.dwFlags, info.wShowWindow = subprocess.STARTF_USESHOWWINDOW, 7   # minimized, and not brought to the front
    try:
        subprocess.Popen([sys.executable, "-P", "-m", "eustace", "--window"], env=env, startupinfo=info, close_fds=True,
                         cwd=folder if folder and os.path.isdir(folder) else None,
                         creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
    except OSError as e:
        S.update(failed="Eustace could not be restarted (%s)." % e, detail="Open Eustace from the Start menu or its desktop shortcut.", can_start=False)
        return
    for _ in range(240 if "EUSTACE_WINDOW_HANDOFF" in env else 0):
        try:
            with open(note, encoding="utf-8") as f:
                there = f.read().strip()
        except OSError:
            there = ""
        if there.startswith("http://127.0.0.1:"):
            S["go"] = there
            break
        time.sleep(0.25)
    S["over"] = True   # the page has gone to Eustace, or Eustace opened a window of its own
    try:
        os.remove(note)
    except OSError:
        pass

PAGE = '''__PAGE__'''
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = "http://127.0.0.1:%d/%s/" % (server.server_address[1], token)
print(url)
sys.stdout.flush()
sys.stdout = sys.stderr = open(os.devnull, "w")   # the Eustace that read the address is about to end
try:
    k32 = ctypes.windll.kernel32
    handle = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if handle:
        k32.WaitForSingleObject(handle, 60000)
        k32.CloseHandle(handle)
except Exception:
    pass
time.sleep(1)
os.environ.setdefault("PIP_DEFAULT_TIMEOUT", "180")
os.environ.setdefault("PIP_RETRIES", "10")
#STEPS#
S.update(stage="Downloading update...", percent=8)
code = 1
for step in steps:
    for attempt in range(3):
        code = run(step)
        if code == 0:
            break
        time.sleep(3)
    if code != 0:
        break
if code == 0:
    S.update(stage="Finishing up...", percent=92)
    try:
        output.append(subprocess.run([sys.executable, "-P", "-m", "cli", "--post-update", old_version, old_hash], stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                                     creationflags=HIDDEN, timeout=300).stdout)
    except Exception as e:
        output.append("--post-update: %s" % e)
try:
    with open(os.path.join(home, "update.log"), "a", encoding="utf-8") as log:
        log.write("%s %s exit=%d\n" % (datetime.datetime.now().isoformat(timespec="seconds"), spec, code))
    with open(os.path.join(home, "update-output.txt"), "w", encoding="utf-8") as log:   # what pip said, for --fix and for whoever helps
        log.write("\n".join(output) + "\n")
except OSError:
    pass
if code == 0:
    start_eustace()
else:
    try:   # what is installed now, asked of it: a step can fail after an earlier one has changed the install
        now = subprocess.check_output([sys.executable, "-P", "-m", "cli", "--version"], stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                      creationflags=HIDDEN, timeout=120).decode("utf-8", "replace").strip().splitlines()[-1:]
    except Exception:
        now = None
    if now is None:
        failed = 'The update was interrupted and Eustace may not start. Run "Fix Eustace" from the Start menu to repair it.'
    elif now == ["Eustace v" + old_version]:
        failed = "The update could not be installed. Eustace %s is still installed." % old_version
    else:
        failed = "The update did not complete. Installed version: %s" % " ".join(now).replace("Eustace v", "")
    S.update(failed=failed, can_start=now is not None, stage="", detail="\n".join([line for line in output[last[0]:] if line.strip()][-12:]))
    edge = os.environ.get("EUSTACE_UPDATE_EDGE", "")
    if not page_is_open() and edge:   # the window was closed meanwhile: what went wrong is still said
        try:
            subprocess.Popen([edge, "--app=" + url, "--window-size=640,520"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass
    grace, until = time.monotonic() + 20, time.monotonic() + 1800
    while time.monotonic() < until and (page_is_open() or time.monotonic() < grace):
        if start_wanted.wait(0.5):
            start_eustace()
            break
time.sleep(4)   # the page reads where to go
sys.exit(code)
"""

_UPDATE_PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Eustace</title>
<style>
:root{--ground:#1e2024;--panel:#272a2f;--line:#3b3f47;--text:#c8cad1;--strong:#e6e7eb;--dim:#989ba6;--blue:#7fb2dc;--red:#e08c8c;--on-blue:#12212d;color-scheme:dark}
@media (prefers-color-scheme:light){:root{--ground:#f7f6f3;--panel:#eceae4;--line:#cdcac2;--text:#33333a;--strong:#111114;--dim:#63636c;--blue:#1d6fb3;--red:#c0392b;--on-blue:#ffffff;color-scheme:light}}
*{box-sizing:border-box}
html,body{height:100%;margin:0}
body{background:var(--ground);color:var(--text);font-family:"Segoe UI Variable Text","Segoe UI",system-ui,-apple-system,sans-serif;font-size:15px;display:grid;place-items:center}
main{width:min(520px,calc(100vw - 48px));background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:28px 30px 26px}
h1{margin:0 0 4px;font-size:22px;font-weight:600;color:var(--strong)}
#versions{margin:0 0 22px;color:var(--dim)}
#bar{height:10px;border-radius:5px;background:var(--line);overflow:hidden}
#fill{height:100%;width:0;border-radius:5px;background:var(--blue);transition:width .5s ease}
#row{display:flex;justify-content:space-between;margin:10px 0 0;color:var(--strong)}
#percent{color:var(--dim);font-variant-numeric:tabular-nums}
#note{margin:18px 0 0;color:var(--dim)}
#failed{margin:0 0 12px;color:var(--strong)}
#detail{margin:0 0 14px;padding:10px 12px;max-height:190px;overflow:auto;border:1px solid var(--line);border-radius:8px;background:var(--ground);
font-family:"Cascadia Mono",Consolas,ui-monospace,monospace;font-size:12.5px;white-space:pre-wrap;overflow-wrap:anywhere}
button{font:inherit;padding:6px 16px;border-radius:8px;border:1px solid var(--blue);background:var(--blue);color:var(--on-blue);cursor:pointer}
button:focus-visible{outline:2px solid var(--strong);outline-offset:2px}
[hidden]{display:none!important}
@media (prefers-reduced-motion:reduce){#fill{transition:none}}
</style></head><body><main>
<h1 id="title">Updating Eustace</h1>
<p id="versions"></p>
<div id="working">
<div id="bar" role="progressbar" aria-labelledby="title" aria-valuemin="0" aria-valuemax="100"><div id="fill"></div></div>
<div id="row"><span id="stage"></span><span id="percent"></span></div>
<p id="note">Eustace will restart after updating. This may take a few minutes.</p>
</div>
<div id="problem" hidden>
<p id="failed"></p>
<pre id="detail" hidden></pre>
<button id="start" type="button" hidden>Open Eustace</button>
<p id="note2" hidden>You can close this window.</p>
</div>
</main>
<script>
const $ = id => document.getElementById(id);
let misses = 0;
function draw(s) {
  $("versions").textContent = s.new ? "Version " + s.old + " \u2192 " + s.new : "";
  const failed = !!s.failed;
  $("title").textContent = failed ? "Update failed" : s.over && !s.go ? "Update complete" : "Updating Eustace";
  $("working").hidden = failed;
  $("problem").hidden = !failed;
  $("fill").style.width = s.percent + "%";
  $("bar").setAttribute("aria-valuenow", s.percent);
  $("stage").textContent = s.over && !s.go ? "Eustace has restarted in a new window. You can close this window." : s.stage;
  $("percent").textContent = s.over ? "" : s.percent + "%";
  $("note").hidden = !!s.over;
  $("failed").textContent = s.failed;
  $("detail").textContent = s.detail;
  $("detail").hidden = !s.detail;
  $("start").hidden = !s.can_start;
  $("note2").hidden = !!s.can_start;
}
async function look() {
  try {
    const s = await (await fetch("state", {cache: "no-store"})).json();
    misses = 0;
    if (s.go) { location.replace(s.go); return; }
    draw(s);
  } catch (e) {
    misses += 1;
    if (misses > 10) { $("note").textContent = "You can close this window."; $("start").hidden = true; return; }
  }
  setTimeout(look, 400);
}
$("start").addEventListener("click", () => { $("start").disabled = true; fetch("start", {cache: "no-store"}); });
look();
</script></body></html>
"""

_UPDATE_PAGE_HELPER = _UPDATE_PAGE_HELPER.replace("#STEPS#\n", _UPDATE_STEPS).replace("__PAGE__", _UPDATE_PAGE)


# --- An install made by the installer (Eustace-X.Y.Z.msi) ---
# The installer lays down a Python of Eustace's own with every library and Eustace already in it, and leaves this
# record beside the other shipped files. Windows Installer owns every file of such an install, so it is never
# changed with pip: an update is the next release's installer, and the uninstall is Windows' own.
INSTALLER_RECORD = "installer.json"
INSTALLER_URL = "https://github.com/Colciferr/eustace/releases/download/v{version}/Eustace-{version}.msi"
INSTALLER_PAGE = "https://github.com/Colciferr/eustace/releases"
_PRODUCT_RE = re.compile(r"\{[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\}")


def _installer_record() -> dict:
    """What the installer wrote about this install ({"product": the code Windows Installer knows it by}); {} for
    an install made any other way."""
    try:
        with open(os.path.join(_share_root(), INSTALLER_RECORD), encoding="utf-8") as f:
            record = json.load(f)
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) and _PRODUCT_RE.fullmatch(str(record.get("product", ""))) else {}


def _install_source() -> tuple[str, str]:
    """Where this install came from: ("installer", "") for one the installer made, ("index", "") for a release
    from the package index, ("git", commit) for a commit of the repository, ("folder", "") for a folder
    ("pipx install .") or a source checkout. pip records a direct install's origin in direct_url.json; a release
    from the index has none."""
    import importlib.metadata
    if _installer_record():
        return "installer", ""
    here = os.path.normcase(os.path.realpath(core.base.CLI_FILE))
    try:
        dist = importlib.metadata.distribution(_DIST_NAME)
        # the record must be this program's own: a source checkout can hold a build's leftover eustace.egg-info
        if os.path.normcase(os.path.realpath(str(dist.locate_file("cli.py")))) != here:
            return "folder", ""
    except Exception:
        return "folder", ""  # not installed: run from a checkout
    try:
        text = dist.read_text("direct_url.json")
        if not text:
            return "index", ""
        commit = str(json.loads(text).get("vcs_info", {}).get("commit_id") or "")
    except Exception:
        return "folder", ""
    return ("git", commit) if commit else ("folder", "")


def _installed_commit() -> str:
    """The git commit this install was built from, or "" (a release from the index, a folder, or a checkout)."""
    source, commit = _install_source()
    return commit if source == "git" else ""


def _release_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version)[:3])


def _index_releases() -> list[str]:
    """The releases of Eustace on the package index, newest first, as this install's pip sees them (so a pip.ini
    pointing at a mirror is honored). RuntimeError with a message for the user when the index cannot be read."""
    try:
        # --no-cache-dir: pip keeps the index's list of releases for ten minutes, so an update asked for just
        # after an earlier look would be offered the release before the newest one
        out = subprocess.run([sys.executable, "-m", "pip", "index", "versions", _DIST_NAME,
                              "--disable-pip-version-check", "--no-cache-dir"],
                             capture_output=True, text=True, timeout=120, cwd=_quiet_cwd(),
                             stdin=subprocess.DEVNULL, env=dict(os.environ, PIP_DEFAULT_TIMEOUT=os.environ.get(
                                 "PIP_DEFAULT_TIMEOUT", "60")))
    except subprocess.TimeoutExpired:
        raise RuntimeError("the package index did not answer within 2 minutes.")
    except OSError as e:
        raise RuntimeError(f"pip could not be started ({e}).")
    if out.returncode != 0:
        detail = (out.stderr or out.stdout or "").strip()
        if "no matching distribution" in detail.lower():
            raise RuntimeError(f"there is no release of {_DIST_NAME} on the package index yet.")
        last = detail.splitlines()[-1:] or ["no details"]
        raise RuntimeError(f"could not read the package index ({last[0]}).")
    listed = re.search(r"^Available versions:\s*(.+)$", out.stdout, re.M)
    releases = [v.strip() for v in listed.group(1).split(",")] if listed else []
    if not releases:
        newest = re.search(rf"^{re.escape(_DIST_NAME)} \(([^)]+)\)", out.stdout, re.M | re.I)
        releases = [newest.group(1)] if newest else []
    releases = [v for v in releases if _RELEASE_RE.fullmatch(v)]
    if not releases:
        raise RuntimeError("the package index answered, but listed no release.")
    return sorted(releases, key=_release_key, reverse=True)


def _quiet_cwd() -> str:
    """A folder to run pip and git in that is not the user's project: Windows starts a program named without a
    path from the current folder first."""
    try:
        os.makedirs(_UPDATE_HOME, exist_ok=True)
        return _UPDATE_HOME
    except OSError:
        return tempfile.gettempdir()


def _git_exe() -> str | None:
    """git.exe from an absolute PATH folder. Windows looks in the current folder before PATH when a program is
    started by bare name, and the current folder is whatever project Eustace was opened in."""
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip().strip('"')
        if folder and os.path.isabs(folder):
            for name in ("git.exe", "git"):
                candidate = os.path.join(folder, name)
                if os.path.isfile(candidate):
                    return candidate
    return None


class _NoSuchRef(RuntimeError):
    """The repository was asked and has no such branch or tag, or the name could never be one."""


def _resolve_update_ref(ref: str) -> tuple[str, str]:
    """(commit, description) for a branch, tag or full commit hash in the Eustace repository; RuntimeError
    with a message for the user otherwise (_NoSuchRef when asking somewhere else would not help)."""
    if not _UPDATE_REF_RE.fullmatch(ref) or ".." in ref:
        raise _NoSuchRef(f"'{ref}' is not a branch, tag or commit name.")
    git = _git_exe()
    if not git:
        raise RuntimeError("git was not found on PATH.")
    try:
        out = subprocess.run([git, "ls-remote", UPDATE_REPO_URL, f"refs/heads/{ref}", f"refs/tags/{ref}",
                              f"refs/tags/{ref}^{{}}"], capture_output=True, text=True, timeout=60,
                             cwd=os.path.dirname(git), stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{UPDATE_REPO_URL} did not answer within 60 seconds.")
    except OSError as e:
        raise RuntimeError(f"git could not be started ({e}).")
    if out.returncode != 0:
        reason = (out.stderr or "").strip().splitlines()[-1:] or ["no details"]
        raise RuntimeError(f"could not reach {UPDATE_REPO_URL} ({reason[0]}).")
    found = {}
    for line in out.stdout.splitlines():
        commit, _, name = line.partition("\t")
        if re.fullmatch(r"[0-9a-f]{40}", commit) and name:
            found[name.strip()] = commit
    # an annotated tag lists its own object and, with ^{}, the commit it points at: the commit is the one to use
    for name, kind in ((f"refs/heads/{ref}", "branch"), (f"refs/tags/{ref}^{{}}", "tag"), (f"refs/tags/{ref}", "tag")):
        if name in found:
            return found[name], f"{kind} {ref}"
    if re.fullmatch(r"[0-9a-f]{40}", ref):
        return ref, "commit"
    raise _NoSuchRef(f"there is no branch or tag named '{ref}' in {UPDATE_REPO_URL}.")


def _persona_text(path: str) -> str | None:
    """A persona file's text with line endings and the BOM normalized, or None when it cannot be read."""
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return "\n".join(f.read().splitlines()).strip()
    except (OSError, UnicodeDecodeError):
        return None


def _persona_hash(text: str | None) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text is not None else "-"


def _describe_install(source: str, commit: str) -> str:
    return {"index": f"Eustace v{core.base.VERSION} (a release from the package index)",
            "installer": f"Eustace v{core.base.VERSION} (from the installer)",
            "git": f"Eustace v{core.base.VERSION} (commit {commit[:7]})"}.get(
        source, f"Eustace v{core.base.VERSION} (installed from a folder; commit unknown)")


def _download(url: str, path: str, say=print) -> str:
    """Saves what is at url to path and returns its SHA-256. say(line) is told how far it is, every tenth."""
    digest, done, said = hashlib.sha256(), 0, 0
    request = urllib.request.Request(url, headers={"User-Agent": "eustace"})
    with urllib.request.urlopen(request, timeout=60) as answer, open(path, "wb") as f:
        total = int(answer.headers.get("Content-Length") or 0)
        while True:
            block = answer.read(1 << 16)
            if not block:
                break
            f.write(block)
            digest.update(block)
            done += len(block)
            if total and done * 10 // total > said:
                said = done * 10 // total
                say(f"  {said * 10}% of {total / 1e6:.0f} MB")
    return digest.hexdigest()


# Runs in its own console window after this process has exited. It cannot be this install's Python: the installer
# replaces that. {wait}: seconds to give this Eustace to end. msiexec is started with "start /wait" because cmd
# does not wait for a program that has a window of its own. 3010 means installed, with a restart of Windows owed.
_INSTALLER_UPDATE_CMD = (
    "@echo off\r\n"
    "title Eustace update\r\n"
    "echo == Eustace update ==\r\n"
    "echo Installing Eustace v{release}. Close any other Eustace windows.\r\n"
    '"%SystemRoot%\\System32\\ping.exe" -n {wait} 127.0.0.1 >nul\r\n'
    'start "" /wait "%SystemRoot%\\System32\\msiexec.exe" /i "{msi}" /passive /norestart\r\n'
    "set code=%errorlevel%\r\n"
    'if "%code%"=="3010" set code=0\r\n'
    '>>"{log}" echo %date% %time% {release} exit=%code%\r\n'
    'if not "%code%"=="0" goto failed\r\n'
    'del "{msi}" >nul 2>&1\r\n'
    '"{python}" -P -m cli --post-update {old} {old_hash}\r\n'
    "goto done\r\n"
    ":failed\r\n"
    "echo.\r\n"
    "echo [!!] The update did not install (Windows Installer said %code%). Eustace v{old} is still in place.\r\n"
    "echo      Close every other Eustace window and run  eustace --update  again,\r\n"
    "echo      or double-click the installer: {msi}\r\n"
    ":done\r\n"
    "if not defined EUSTACE_UPDATE_NO_PAUSE pause\r\n")


def _start_installer_update(release: str, say=print) -> int:
    """Updates an install the installer made: downloads that release's installer, checks it against the hash
    published beside it, and hands it to Windows Installer in a new window once this Eustace has ended. Returns
    the exit code. say(line) tells the user."""
    url = os.environ.get("EUSTACE_INSTALLER_URL", INSTALLER_URL).format(version=release)   # tests set it
    by_hand = f"The installers are at {INSTALLER_PAGE} : download Eustace-{release}.msi there and double-click it."
    why = _url_answers(url)
    if why:
        say(f"Update failed: the installer for v{release} could not be reached ({why}).\n{by_hand}")
        return 1
    folder = os.path.join(_UPDATE_HOME, "update")
    msi, script = os.path.join(folder, f"Eustace-{release}.msi"), os.path.join(folder, "update.cmd")
    say(f"Downloading the installer for v{release}...")
    try:
        os.makedirs(folder, exist_ok=True)
        with urllib.request.urlopen(urllib.request.Request(url + ".sha256", headers={"User-Agent": "eustace"}),
                                    timeout=60) as answer:
            want = answer.read(200).decode("ascii", "replace").split()[:1]
        have = _download(url, msi, say)
        if want != [have]:
            os.remove(msi)
            say(f"Update failed: the download does not match the hash published with it, so it was deleted.\n{by_hand}")
            return 1
        spell = lambda path: path.replace("%", "%%")   # a % in a path would be read as the start of a variable
        text = _INSTALLER_UPDATE_CMD.format(
            release=release, wait=4, msi=spell(msi), log=spell(os.path.join(_UPDATE_HOME, "update.log")),
            python=spell(sys.executable), old=core.base.VERSION,
            old_hash=_persona_hash(_persona_text(SHIPPED_PROMPT_PATH)))
        with open(script, "wb") as f:
            f.write(text.encode("oem" if os.name == "nt" else "ascii"))
        cmd = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe")
        subprocess.Popen([cmd, "/c", script], cwd=_UPDATE_HOME,
                         creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0), close_fds=True)
    except Exception as e:   # the network, the disk, a path cmd cannot spell
        say(f"Update failed: {type(e).__name__}: {e}\n{by_hand}")
        return 1
    say("Updating in a new window. Close any other Eustace windows, and start Eustace again when it finishes.")
    return 0


def _start_update_page(spec: str, edge: str = "") -> str:
    """Starts the update screen for a pip requirement, with no console window. Returns the address of its page,
    which Eustace's window is then sent to; "" when it did not come up, and the console window is used."""
    os.makedirs(_UPDATE_HOME, exist_ok=True)
    try:
        helper = subprocess.Popen(
            [sys.executable, "-c", _UPDATE_PAGE_HELPER, str(os.getpid()), spec, core.base.VERSION,
             _persona_hash(_persona_text(SHIPPED_PROMPT_PATH))] + (["user"] if _in_user_site() else []),
            cwd=_UPDATE_HOME, env=dict(os.environ, EUSTACE_UPDATE_START_IN=os.getcwd(), EUSTACE_UPDATE_EDGE=edge),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), close_fds=True)
    except OSError:
        return ""
    said: list[str] = []
    reader = threading.Thread(target=lambda: said.append(helper.stdout.readline().strip()), daemon=True)
    reader.start()
    reader.join(15)
    if said and said[0].startswith("http://127.0.0.1:"):
        return said[0]
    try:
        helper.kill()   # it said nothing: it must not go on to install behind the console window's back
    except OSError:
        pass
    return ""


WINDOW: tuple | None = None   # (what sends Eustace's own window to a page, where Edge is), while a view has such a window up


def _start_update_window(spec: str, say=print) -> int:
    """Starts the update for a pip requirement. Returns the exit code. say(line) tells the user. With Eustace's
    own window up (WINDOW) that window becomes the update screen and Eustace comes back in it by itself;
    anywhere else a console window installs and asks for Enter. An install the installer made takes the
    release's installer instead of the requirement."""
    if _installer_record():
        if not spec.startswith(f"{_DIST_NAME}=="):
            say("Update failed: this Eustace came from the installer, which holds releases only. A branch or commit "
                "needs an install made with pip (see the README).")
            return 1
        return _start_installer_update(spec.partition("==")[2], say)
    page = _start_update_page(spec, WINDOW[1]) if WINDOW else ""
    if page:
        WINDOW[0](page)
        return 0
    os.makedirs(_UPDATE_HOME, exist_ok=True)
    try:
        subprocess.Popen(
            [sys.executable, "-c", _UPDATE_HELPER, str(os.getpid()), spec, core.base.VERSION,
             _persona_hash(_persona_text(SHIPPED_PROMPT_PATH))] + (["user"] if _in_user_site() else []),
            cwd=_UPDATE_HOME,  # not the project folder: pip starts git by bare name (see _git_exe)
            env=dict(os.environ, EUSTACE_UPDATE_START_IN=os.getcwd()),   # where the window starts Eustace again
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0), close_fds=True)
    except OSError as e:
        say(f"Update failed: the installer could not be started ({e}).")
        return 1
    say("Updating in a new window. Close any other Eustace windows. When it has finished, Enter in that window "
        "starts Eustace again.")
    return 0


# A plain "eustace --update", and the notice that an update is there, take the newest release as soon as the index
# lists it. "update_min_days" in config.json makes both wait until a release has been out that many days.
UPDATE_MIN_DAYS = 0
_RELEASE_FACTS_URL = f"https://pypi.org/pypi/{_DIST_NAME}/json"


def _update_min_days() -> int:
    """How many days a release has to have been out before a plain --update takes it: config.json's
    "update_min_days", else UPDATE_MIN_DAYS."""
    try:
        with open(os.path.join(_UPDATE_HOME, "config.json"), encoding="utf-8") as f:
            value = json.load(f).get("update_min_days")
    except (OSError, ValueError, AttributeError):
        value = None
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 365 else UPDATE_MIN_DAYS


def _release_dates() -> dict[str, float]:
    """release -> when it was uploaded to PyPI (seconds since 1970), from PyPI's own record. {} when that
    cannot be read (no route to pypi.org, or the index in use is a mirror): the caller then cannot tell how
    long a release has been out, and says so."""
    try:
        with urllib.request.urlopen(_RELEASE_FACTS_URL, timeout=30) as answer:
            releases = json.loads(answer.read(4_000_000)).get("releases")
        dates = {}
        for release, files in releases.items():
            times = [datetime.fromisoformat(f["upload_time_iso_8601"].replace("Z", "+00:00")).timestamp()
                     for f in files if not f.get("yanked")]
            if times:
                dates[release] = min(times)
        return dates
    except Exception:
        return {}


def _settled_release(releases: list[str], days: int, dates: dict[str, float], now: float) -> str:
    """The newest of these releases (newest first) that has been out for at least this many days; "" when none
    has, or when a release's date is not known."""
    for release in releases:
        if release in dates and now - dates[release] >= days * 86400:
            return release
    return ""


def _offered_release(releases: list[str]) -> tuple[str, bool]:
    """(what a plain "eustace --update" takes of these releases, newest first; whether that could be worked out).
    The newest, or with "update_min_days" set, the newest that has been out that long ("" when none has). When
    pypi.org cannot say when each came out, the newest is taken as it is and the second part is False."""
    days = _update_min_days()
    dates = _release_dates() if days else {}
    if not dates:
        return releases[0], not days
    return _settled_release(releases, days, dates, time.time()), True


def _update_from_index(release: str) -> int:
    """eustace --update [X.Y.Z | latest]: installs the newest release on the package index (with "update_min_days"
    set, the newest that has been out that long), the newest of all ("latest"), or the one named."""
    source, commit = _install_source()
    released = source in ("index", "installer")   # this install is a release, so the same release is nothing new
    newest_wanted, release = release == "latest", "" if release == "latest" else release
    try:
        releases = _index_releases()
    except RuntimeError as e:
        print(f"Update failed: {e}")
        if source not in ("index", "installer"):
            print("To install a commit from GitHub instead, name a branch:  eustace --update main")
        return 1
    if release and release not in releases:
        print(f"Update failed: there is no release {release} on the package index. Releases: "
              + ", ".join(releases[:10]) + (", ..." if len(releases) > 10 else ""))
        return 1
    target, which = release or releases[0], "" if release else " (the newest release)"
    days = 0 if release or newest_wanted else _update_min_days()
    if days and target != core.base.VERSION:
        settled, known = _offered_release(releases)
        waited = f"out for {days} day{'s' if days != 1 else ''}"
        if not known:
            print("Could not read from pypi.org when each release came out, so the newest is taken as it is.")
        elif settled != target:
            print(f"Newest:    v{target}, which has not been {waited} yet. To take it now:  eustace --update latest")
            if not settled or (released and _release_key(settled) <= _release_key(core.base.VERSION)):
                print("Installed: " + _describe_install(source, commit))
                print(f"Nothing to install: this is the newest release that has been {waited}."
                      if released else f"No release has been {waited} yet.")
                return 0
            target, which = settled, f" (the newest release {waited})"
    print("Installed: " + _describe_install(source, commit))
    print(f"Available: v{target} on the package index{which}")
    if released and target == core.base.VERSION:
        print("Already up to date.")
        return 0
    if not release and _release_key(target) < _release_key(core.base.VERSION):
        # also for an install of a branch or commit: someone given a fix that way keeps it until a release has it
        print(f"This install is newer than the newest release. To go back to v{target}:  eustace --update {target}")
        return 0
    # a commit or folder install at the same version number is still replaced: the release is what was asked for
    return _start_update_window(f"{_DIST_NAME}=={target}")


# --- The notice that an update is there ---
# Once a day a start of Eustace asks the index, in the background, what a plain "eustace --update" would install,
# and keeps the answer in update-check.json. Only the list of releases is asked for, the way --update asks.
# Nothing is installed from here: the notice names the release, and /update (or the window's button) installs it.
_CHECK_EVERY, _CHECK_AGAIN_AFTER_FAILURE = 86400, 3600
NOTICE = {"version": "", "said": False}   # the release this run offers ("" for none); whether a console view has said so


def _check_path() -> str:
    return os.path.join(_UPDATE_HOME, "update-check.json")


def _read_check() -> dict:
    """update-check.json: {"checked": when the index was last asked, "newest": what it offered, "later": the
    release the user put off}. {} when it is missing or is not that."""
    try:
        with open(_check_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_check(**changes) -> None:
    try:
        core.config._write_json_atomic(_check_path(), {**_read_check(), **changes})
    except Exception:
        pass   # a folder that cannot be written: the next start asks again


def _update_check_wanted() -> bool:
    """config.json "update_check": false (or /update off) stops the daily look and the notice."""
    return core.config._read_config().get("update_check", True) is not False


def _offer(check: dict) -> str:
    """The release to tell the user about from what the last look found: newer than this one, and not one they
    put off with Later. "" for none."""
    newest = check.get("newest")
    if not isinstance(newest, str) or not _RELEASE_RE.fullmatch(newest) or newest == check.get("later"):
        return ""
    return newest if _release_key(newest) > _release_key(core.base.VERSION) else ""


def _look_for_update() -> str | None:
    """Asks the index now and records the answer. Returns the release a plain --update would install ("" when
    "update_min_days" leaves none); None when the index could not be asked, after which the next look is an hour
    away, not a day."""
    now = time.time()
    try:
        newest = _offered_release(_index_releases())[0]
    except Exception:
        _write_check(checked=now - _CHECK_EVERY + _CHECK_AGAIN_AFTER_FAILURE)
        return None
    _write_check(checked=now, newest=newest)
    return newest


def start_update_check(changed=lambda: None) -> threading.Thread | None:
    """Sets NOTICE from the last look at once, and looks again in the background when that was a day ago or more,
    so a slow or blocked index never delays the first prompt and never shows an error. changed() is called when
    the look changes what NOTICE says. None when the check is switched off or not due."""
    if not _update_check_wanted():
        return None
    check = _read_check()
    NOTICE["version"] = _offer(check)
    checked = check.get("checked")
    if isinstance(checked, (int, float)) and not isinstance(checked, bool) and 0 <= time.time() - checked < _CHECK_EVERY:
        return None

    def work():
        try:
            _look_for_update()
            offer = _offer(_read_check()) if _update_check_wanted() else ""
            if offer != NOTICE["version"]:
                NOTICE.update(version=offer, said=False)
                changed()
        except Exception:   # never let the check take Eustace down
            pass

    thread = threading.Thread(target=work, name="eustace-update-check", daemon=True)
    thread.start()
    return thread


def _put_off_update() -> None:
    """Later: the release on offer is not mentioned again. The next release is."""
    if NOTICE["version"]:
        _write_check(later=NOTICE["version"])
        NOTICE["version"] = ""


def _url_answers(url: str, method: str = "HEAD", timeout: int = 20) -> str:
    """"" when the address answers this PC with the thing asked for, else why not, in a few words. A redirect is
    followed; Windows' own proxy settings and certificate store are used, as pip uses them."""
    import socket
    import ssl
    import urllib.error
    try:
        request = urllib.request.Request(url, method=method, headers={"User-Agent": "eustace"})
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            answer.read(1)
        return ""
    except urllib.error.HTTPError as e:
        return {404: "it is not there (404)", 407: "the proxy on this network asks for a sign-in (407)",
                429: "the site says it was asked too often; try again in a minute (429)"}.get(e.code, f"the site answered {e.code}")
    except Exception as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, ssl.SSLCertVerificationError):
            return "this network checks secure connections with a certificate Python here does not trust"
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return f"no answer within {timeout} seconds"
        if isinstance(reason, socket.gaierror):
            return "this PC could not find the site's address (DNS)"
        if isinstance(reason, ConnectionError):
            return "the connection was refused or cut off"
        return " ".join(f"{type(reason).__name__}: {reason}".split())[:200]


def _archive_spec(ref: str) -> tuple[str, str, list[str]]:
    """(pip requirement, where it comes from, what was tried) for a branch, tag or commit as a plain download:
    the first of UPDATE_ARCHIVES that answers this PC. The requirement is "" when none does. Asked before pip is,
    because pip waits minutes on an address that never answers."""
    tried = []
    for name, pattern in UPDATE_ARCHIVES:
        url = pattern.format(ref=ref)
        why = _url_answers(url)
        if not why:
            return f"{_DIST_NAME} @ {url}", name, tried
        tried.append(f"{name}: {why}")
    return "", "", tried


def _self_update(args: list[str]) -> int:
    """eustace --update [X.Y.Z | branch | tag | commit]: with no name or a release number, a release from the
    package index; with any other name, that commit of the repository. With git and a route to GitHub the exact
    commit is installed; without either, the same branch is downloaded as an archive from GitHub or, when GitHub
    does not answer, from the GitLab copy. Returns the exit code."""
    ref = args[0] if args else ""
    if not ref or ref == "latest" or _RELEASE_RE.fullmatch(ref):
        return _update_from_index(ref)
    if _installer_record():
        return _start_update_window(ref)   # says why not
    have = _installed_commit()
    installed = "Installed: " + _describe_install(*(("git", have) if have else (_install_source()[0], "")))
    try:
        commit, what = _resolve_update_ref(ref)
    except _NoSuchRef as e:
        print(f"Update failed: {e}")
        return 1
    except RuntimeError as e:
        print(f"Could not look {ref} up with git: {e}\nTrying a plain download instead...")
        spec, name, tried = _archive_spec(ref)
        for line in tried:
            print(f"  {line}")
        if not spec:
            print("Update failed: the repository does not answer this PC from either place.\n"
                  "The newest release on the package index needs neither:  eustace --update latest\n"
                  "For a check of this PC and a report to send to whoever helps you:  eustace --fix")
            return 1
        print(installed)
        print(f"Available: {ref}, as a download from {name}")
        return _start_update_window(spec)
    print(installed)
    print(f"Available: {what} at commit {commit[:7]}" if what != "commit" else f"Available: commit {commit[:7]}")
    if have == commit:
        print("Already up to date.")
        return 0
    return _start_update_window(f"git+{UPDATE_REPO_URL}@{commit}")


def _post_update(args: list[str]) -> int:
    """Run by the update window with the new version: reports it, and looks at system_prompt.md when this
    version ships a different one. The user's copy in ~/.eustace is replaced only when it is the previous
    version's copy with no changes of the user's own; a changed one is kept, with the new one put beside it.
    Nothing is asked."""
    old_version, old_shipped_hash = (list(args) + ["", "-"])[:2]
    commit = _installed_commit()
    at = f" (commit {commit[:7]})" if commit else ""
    if old_version and old_version != core.base.VERSION:
        print(f"\n[ok] Eustace updated: v{old_version} -> v{core.base.VERSION}{at}")
    elif commit:
        print(f"\n[ok] Eustace v{core.base.VERSION} is now at commit {commit[:7]}")
    else:
        print(f"\n[ok] Eustace v{core.base.VERSION} is installed.")
    print("     Next time, start Eustace from its icon on your Desktop or in the Start menu, or by typing  eustace .")
    try:
        install.font._install_star_font(brief=True)  # the font travels with every version; an update keeps it current
    except Exception as e:
        print(f"[!!] Could not check Eustace's font ({e}).")

    mine_path = os.path.join(_UPDATE_HOME, "system_prompt.md")
    mine, shipped = _persona_text(mine_path), _persona_text(SHIPPED_PROMPT_PATH)
    if mine is None or shipped is None or mine == shipped or _persona_hash(shipped) == old_shipped_hash:
        return 0  # no persona of the user's, nothing shipped, already the same, or unchanged by this update

    def replace() -> bool:
        try:
            shutil.copyfile(SHIPPED_PROMPT_PATH, mine_path)
            return True
        except OSError as e:
            print(f"[!!] Could not write {mine_path} ({e}).")
            return False

    if _persona_hash(mine) == old_shipped_hash:
        if replace():
            print(f"[ok] system_prompt.md updated to this version's (yours had no changes of your own): {mine_path}")
        return 0

    # The person changed their copy. An update is no place for a page of differences and a question about a
    # file most people have never opened: theirs stays, the new one is put beside it, and one line says so.
    beside = os.path.join(_UPDATE_HOME, "system_prompt.new.md")
    try:
        shutil.copyfile(SHIPPED_PROMPT_PATH, beside)
        print(f"[..] Your own instructions file (system_prompt.md) is kept as it is. This version's is beside it, "
              f"as {beside}, should you want to compare them.")
    except OSError:
        print(f"[..] Your own instructions file (system_prompt.md) is kept as it is. This version's is at {SHIPPED_PROMPT_PATH}")
    return 0
