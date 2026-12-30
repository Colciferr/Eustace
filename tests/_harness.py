"""Shared test helpers: a scripted streaming client, an approval recorder, and an isolated Eustace home.

Not a test module itself (unittest discovery only picks up test*.py).
"""
import builtins
import contextlib
import copy
import io
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
from types import SimpleNamespace as NS

sys.argv = ["cli"]  # never let unittest flags reach cli's flag parser
# Tests that type keys (keys(), below) and the terminal view's own tests (test_textual.py) make their view directly;
# nothing a test starts may open a window on the machine it runs on.
os.environ["EUSTACE_VIEW"] = "textual"
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
import cli  # noqa: E402, F401  (loads the whole program)
from rich.console import Console  # noqa: E402
from eustace import agent, core, install, security, service, toolset, ui  # noqa: E402
import eustace  # noqa: E402
from unittest import mock  # noqa: E402

MODULES = [sys.modules["eustace." + name] for name in eustace.MODULES]   # importing cli loaded them all


def owner(name: str):
    """The module of the program that holds this name, for a test that goes through a list of names."""
    for module in MODULES:
        if name in vars(module):
            return module
    raise AttributeError(f"no module of Eustace has {name}")


@contextlib.contextmanager
def on_service(url: str = "https://api.genai.mil/v1"):
    """The AI service in use for the length of a test: GenAI.mil, or the one at `url`."""
    was = (core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME)
    core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME = url, core.backend._backend_name(url)
    try:
        yield
    finally:
        core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME = was


@contextlib.contextmanager
def everywhere(name: str, value):
    """Replaces a library that several modules import (winreg) in every one of them."""
    with contextlib.ExitStack() as stack:
        for module in MODULES:
            if name in vars(module):
                stack.enter_context(mock.patch.object(module, name, value))
        yield value


def program_files() -> list[str]:
    """The files the program is made of: every module of the eustace package in the order they load, then cli.py."""
    return [os.path.join(REPO, "eustace", *name.split(".")) + ".py" for name in eustace.MODULES] + [os.path.join(REPO, "cli.py")]


def lazy_files() -> list[str]:
    """The modules that load only when they are needed (eustace.LAZY_MODULES)."""
    return [os.path.join(REPO, "eustace", *name.split(".")) + ".py" for name in eustace.LAZY_MODULES]


def program_source() -> str:
    """The program's whole text, in the order it runs when Eustace starts."""
    parts = []
    for path in program_files():
        with open(path, encoding="utf-8") as f:
            parts.append(f.read())
    return "\n".join(parts)


def text(s: str):
    """One streamed chunk carrying assistant text."""
    return NS(choices=[NS(delta=NS(content=s, tool_calls=None))])


_UNSET = object()


def call(name=None, args=None, id=None, index=_UNSET):
    """One streamed chunk carrying a tool-call delta. Pass index=None to imitate endpoints that omit it."""
    idx = 0 if index is _UNSET else index
    fn = NS(name=name, arguments=args)
    return NS(choices=[NS(delta=NS(content=None, tool_calls=[NS(index=idx, id=id, function=fn)]))])


class ScriptedClient:
    """Stands in for the OpenAI client. Each create() call consumes the next scripted round:
    a list of chunks to stream, an exception to raise, or a callable returning an iterable."""

    def __init__(self, *rounds):
        self.rounds = list(rounds)
        self.requests = []
        self.chat = NS(completions=NS(create=self._create))

    def _create(self, **kwargs):
        self.requests.append(copy.deepcopy(kwargs))
        if not self.rounds:
            raise AssertionError("ScriptedClient ran out of scripted rounds")
        r = self.rounds.pop(0)
        if isinstance(r, BaseException):
            raise r
        return iter(r() if callable(r) else r)


class RecordingApproval:
    """Stand-in for APPROVAL_HANDLER: records every request and answers from a queue (default: deny)."""

    def __init__(self, *answers, default=False):
        self.calls = []
        self.answers = list(answers)
        self.default = default
        self.always_ask = []  # parallel to calls: whether each request was exempt from "approve all"
        self.last_decision = "auto"
        self.current_tool = ""

    def request_approval(self, action_title, detail_text="", diff_text="", always_ask=False):
        self.calls.append((action_title, detail_text, diff_text))
        self.always_ask.append(always_ask)
        ok = self.answers.pop(0) if self.answers else self.default
        self.last_decision = "approved_user" if ok else "denied_user"
        return ok

    def reset_turn(self):
        pass

    def reset_session(self):
        pass


INDEX_RELEASES = install.update._index_releases   # the real one, for the test of what it asks for


def _no_index():
    raise OSError("the tests do not ask the package index")


class TempFolder(tempfile.TemporaryDirectory):
    """A temporary folder whose removal waits a moment on Windows. There, a file that was just written or deleted
    can be held for an instant by another program (a virus scanner reading a new .cmd), and the folder then
    cannot be removed: WinError 145, "The directory is not empty". Removal is tried again for five seconds. When
    a second try was needed, what was in the folder and which threads were running go to stderr, so a writer of
    Eustace's own, if that is what it was, is named in the test log. After five seconds the error stands."""

    def cleanup(self):
        until = time.monotonic() + 5
        while True:
            try:
                return super().cleanup()
            except OSError as e:
                held = []
                for folder, _, files in os.walk(self.name):
                    held += [os.path.relpath(os.path.join(folder, name), self.name) for name in files]
                print(f"\nTempFolder: {e}; in it: {held}; threads: {[t.name for t in threading.enumerate()]}", file=sys.__stderr__)
                if time.monotonic() > until:
                    raise
                time.sleep(0.1)


def _finish_update_looks():
    """Waits for every background look for a newer release that a test's start left running. The look writes
    update-check.json into whatever Eustace's folder is when it ends, which would otherwise be a later test's
    temp folder while that folder is being removed (WinError 145 on Windows)."""
    for thread in threading.enumerate():
        if thread.name == "eustace-update-check" and thread is not threading.current_thread():
            thread.join(30)


@contextlib.contextmanager
def sandbox(client=None, approval=None):
    """Points every Eustace-home path at a temp dir, chdirs into a temp workspace, and swaps in fakes.
    Console output is captured rather than printed. Yields (workspace_dir, home_dir)."""
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="eustace-test-"))
    home, ws = os.path.join(tmp, "home"), os.path.join(tmp, "ws")
    os.makedirs(home)
    os.makedirs(ws)
    names = ("console", "EUSTACE_HOME", "CONFIG_PATH", "AUDIT_LOG_PATH", "DENY_LIST_PATH", "SESSIONS_DIR",
             "GLOBAL_PROMPT_PATH", "client", "APPROVAL_HANDLER", "check_user_abort", "ELEVATED", "PERMISSION_MODE",
             "AGENTS_SKILLS_HOME", "SHIPPED_PROMPT_PATH", "_UPDATE_HOME", "_console_font_face", "_console_is_hosted",
             "_install_star_font", "_read_console_font", "_set_console_font", "BUILTIN_SKILLS_DIRS",
             "_ensure_star_font", "_console_lacks_star_font", "_check_start_command", "_read_console_title",
             "_set_console_title", "_event_log_wanted", "POLICY", "_on_network_drive", "BUSY_WAITS_SECONDS",
             "DEV_BUSY_WAITS_SECONDS", "_index_releases", "_settings_places")
    saved = {n: getattr(owner(n), n) for n in names}
    cwd = os.getcwd()
    core.term.console = core.term.Console(file=io.StringIO(), width=120)  # keep test logs readable; inspect via core.term.console.file
    core.env.EUSTACE_HOME = home
    core.env.CONFIG_PATH = os.path.join(home, "config.json")
    security.guard.AUDIT_LOG_PATH = os.path.join(home, "audit.jsonl")
    security.guard.DENY_LIST_PATH = os.path.join(home, "deny_paths.txt")
    agent.sessions.SESSIONS_DIR = os.path.join(home, "sessions")
    agent.prompt.GLOBAL_PROMPT_PATH = os.path.join(home, "system_prompt.md")
    # an installed Eustace ships a persona under sys.prefix; tests must not see the machine's own copy or home
    install.update.SHIPPED_PROMPT_PATH = os.path.join(home, "shipped", "system_prompt.md")
    install.update._UPDATE_HOME = home
    # a start looks for a newer release in the background; a test never asks the real index (test_update_notice
    # gives its own), and the look is over before this home is gone (see the end of this function)
    install.update._index_releases = _no_index
    # a busy service is asked again after waits of seconds; the tests of that (test_busy.py) set their own
    service.limits.BUSY_WAITS_SECONDS = service.limits.DEV_BUSY_WAITS_SECONDS = ()
    security.paths._event_log_wanted = lambda: False  # the PC's own Application log is not the tests' to write to
    core.policy.POLICY = {"hosts": [], **{field: False for field in core.policy._POLICY_SWITCHES.values()}}  # no policy, whatever this PC has
    security.paths._on_network_drive = lambda path: False  # temp folders on a CI runner can sit on a mapped drive
    security.permissions._settings_places = lambda: []  # the temp folder the tests work in is under AppData on Windows (test_projects_free has the real one)
    security.permissions._UNTRUSTED["sources"] = []
    security.paths._AUDIT_STATE.update(warned=False, event_log=None)
    security.permissions.ELEVATED = False  # CI runners are often elevated; tests opt in to the elevated behavior explicitly
    security.permissions.PERMISSION_MODE = "default"
    # the star depends on the font of the window the tests happen to run in; tests that want it say so (star_font)
    ui.star._console_font_face = lambda: "Consolas"
    ui.star._console_is_hosted = lambda: False
    # Eustace switches its window's font at startup; tests must never do that to the window they run in
    ui.star._read_console_font = lambda: None
    ui.star._set_console_font = lambda info: False
    # ... and it titles its window; the same goes for the title of the window the tests run in
    ui.title._read_console_title = lambda: None
    ui.title._set_console_title = lambda title: False
    install.font._install_star_font = lambda brief=False: 0  # an update installs the font; never on the machine running tests
    install.font._ensure_star_font = lambda: None            # every start checks the font; the same goes for that
    install.startcmd._check_start_command = lambda: None         # a start may set up the typed command; never on this machine
    # the stand-in symbols depend on the window's font too; tests that want them say so (test_screen)
    ui.status._console_lacks_star_font = lambda: False
    ui.star._STAR.update(on=False, plain=False)
    agent.skills.AGENTS_SKILLS_HOME = os.path.join(home, ".agents", "skills")
    service.keystatus.API_STATUS.update(state="unknown", detail="")
    install.update.NOTICE.update(version="", said=False)   # a release an earlier test found
    service.limits.SERVICE.clear()      # what a service said about credits and the key in an earlier test
    core.models.MODEL_INFO.clear()
    model_before = core.models.MODEL   # put back at the end: a test may select another, or leave none selected
    agent.skills.BUILTIN_SKILLS_DIRS = []  # the starter skills beside cli.py would otherwise load in every test
    agent.skills.SKILLS.clear()
    agent.skills._SKILL_SESSION_DENIED.clear()
    agent.skills.SKILL_PROBLEMS.clear()
    toolset.skilltool._SKILL_STOP.update(name="", turn=0)
    security.checkpoints._TURN.pop("stop", None)
    toolset.todo._TODO.update(items=[], before=None, stamp=None, seen=None)   # the user's list is read from this test's home
    toolset.notes._PAD.clear()         # notes an earlier test left on the scratchpad
    ui.preview.reset()                 # ... and the file an earlier test left in the preview pane
    # ... and the conversation file it was writing: its title would otherwise name this test's conversations
    agent.sessions._CARRIED.update(name=agent.sessions.AUTOSAVE_NAME, title="", continues="", written=None)
    ui.tips._TIPS.update(used=None, told=None, given=False)               # ... and so is what the user has been told
    if client is not None:
        core.key.client = client
    if approval is not None:
        security.paths.APPROVAL_HANDLER = approval
    os.chdir(ws)
    try:
        yield ws, home
    finally:
        os.chdir(cwd)
        _finish_update_looks()
        for n, v in saved.items():
            setattr(owner(n), n, v)
        core.models.MODEL = model_before
        agent.skills.SKILLS.clear()
        agent.skills.SKILL_PROBLEMS.clear()
        security.checkpoints._TURN.pop("stop", None)
        toolset.todo._TODO.update(items=[], before=None, stamp=None, seen=None)
        ui.tips._TIPS.update(used=None, told=None, given=False)
        ui.title._TITLE_BEFORE.clear()
        agent.sessions._CARRIED.update(name=agent.sessions.AUTOSAVE_NAME, title="", continues="", written=None)
        ui.star._STAR.update(on=False, plain=False)
        # a test that ran main() switched Eustace's log on; it must not outlive the test's home folder
        if core.log._LOG_STATE["handler"] is not None:
            logging.getLogger().removeHandler(core.log._LOG_STATE["handler"])
        logging.captureWarnings(False)
        shutil.rmtree(tmp, ignore_errors=True)


@contextlib.contextmanager
def typed(*lines):
    """Feeds the given lines to input(), one per call; fails the test if more are requested."""
    queue = list(lines)

    def fake_input(prompt=""):
        if not queue:
            raise AssertionError("input() called more times than the test scripted")
        return queue.pop(0)

    saved = builtins.input
    builtins.input = fake_input
    try:
        yield queue
    finally:
        builtins.input = saved


def output() -> str:
    """Everything printed so far: to the sandboxed console and, while keys() has the full-screen view up, to the
    conversation it shows."""
    said = core.term.console.file.getvalue() if hasattr(core.term.console.file, "getvalue") else ""
    if ui.view.SCREEN is not None:
        said = _KEYS.get("before", "") + ui.view.SCREEN.plain_text()
    return said


_KEYS: dict = {}
# What a console sends for a key, and the name Textual knows that key by. Longest first: Esc starts most of them.
_PRESSES = (("\x1b[5~", "pageup"), ("\x1b[6~", "pagedown"), ("\x1b[A", "up"), ("\x1b[B", "down"), ("\x1b[H", "home"),
            ("\x1b[F", "end"), ("\x1b[Z", "shift+tab"), ("\x1b\r", "alt+enter"), ("\x1b", "escape"), ("\r", "enter"),
            ("\x03", "ctrl+c"), ("\x04", "ctrl+d"), ("\x0f", "ctrl+o"), ("\t", "tab"), (" ", "space"))


def _presses(chunk: str) -> list[str]:
    """A chunk of console input as the keys a person pressed to type it."""
    pressed = []
    while chunk:
        for sent, name in _PRESSES:
            if chunk.startswith(sent):
                pressed.append(name)
                chunk = chunk[len(sent):]
                break
        else:
            first = chunk[0]
            pressed.append(f"ctrl+{chr(ord(first) + 96)}" if 0 < ord(first) < 27 else first)   # Ctrl+J is "\n", Ctrl+V "\x16"
            chunk = chunk[1:]
    return pressed


@contextlib.contextmanager
def keys(*chunks):
    """Runs the test's own code beside a live full-screen view (menus, the line prompt, the input box) that is fed
    scripted keystrokes instead of a console. Each chunk is typed once the view is asking for something, so a
    chunk answers the question the code under test has reached. What the view showed is added to output().
    Useful sequences: Enter "\\r", Down "\\x1b[B", Up "\\x1b[A", Alt+Enter "\\x1b\\r", Ctrl+C "\\x03", Ctrl+D "\\x04".
    If a test's keys never answer a question, a watchdog closes the view so the test fails instead of hanging."""
    import asyncio
    import importlib
    tv = importlib.import_module("eustace.ui.textual_view")

    saved_enabled, plain = ui.widgets._ui_enabled, core.term.console
    over, up = threading.Event(), threading.Event()
    view = tv._TextualView()

    async def asked(pilot, seconds: float, still=lambda: True) -> bool:
        """Waits until the view is asking for something (and still() no longer holds, when given)."""
        end = time.monotonic() + seconds
        while (view.mode == "busy" or not still()) and not over.is_set() and time.monotonic() < end:
            await pilot.pause(0.005)
        return view.mode != "busy" and not over.is_set()

    async def sit():
        try:
            async with view.app.run_test(size=(120, 34)) as pilot:
                up.set()
                for chunk in chunks:
                    if not await asked(pilot, 5):
                        break
                    request = view._request
                    await pilot.pause()      # a person answers what they can see
                    await pilot.press(*_presses(chunk))
                    await pilot.pause()
                    if "\r" in chunk or chunk in ("\x03", "\x04"):   # it answers: wait for the next question, or the end
                        end = time.monotonic() + 1
                        while view._request is request and view.mode != "busy" and not over.is_set() and time.monotonic() < end:
                            await pilot.pause(0.005)
                while not over.is_set() and not view.closed:
                    await pilot.pause(0.01)
                view.close()
                await pilot.pause()
        finally:
            up.set()
            view._ended()   # releases the test if it is still waiting for an answer

    ui.widgets._ui_enabled = lambda: True
    _KEYS["before"] = plain.file.getvalue()
    # what _run_fullscreen does, without a console
    ui.view.SCREEN, core.term.console = view, view.console
    side = tv.SIDE_PANEL_WIDTH
    with mock.patch.object(tv, "PASTE_GAP_SECONDS", 0), mock.patch.object(tv, "CLICK_GRACE_SECONDS", 0):
        sitting = threading.Thread(target=lambda: asyncio.run(sit()), daemon=True)
        sitting.start()
        up.wait(10)
        watchdog = threading.Timer(8.0, view.close)
        watchdog.daemon = True
        watchdog.start()
        try:
            yield view
        finally:
            watchdog.cancel()
            over.set()
            sitting.join(10)
            ui.view.SCREEN, core.term.console = None, plain
            plain.file.write(view.plain_text())
            _KEYS.clear()
            ui.widgets._ui_enabled = saved_enabled
            tv.SIDE_PANEL_WIDTH = side
