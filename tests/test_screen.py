"""The full-screen view (2.0), the API key indicator, and the endpoint setting."""
from types import SimpleNamespace as NS
from unittest import mock
import asyncio
import contextlib
import importlib
import io
import json
import os
import queue
import re
import threading
import time
import unittest

from _harness import cli, _presses, ScriptedClient, RecordingApproval, on_service, sandbox, text, call, typed, output, program_source, program_files, MODULES
from rich import box
from rich.cells import cell_len
from eustace import agent, core, program, security, service, toolset, ui

tv = importlib.import_module("eustace.ui.textual_view")

ENTER, DOWN, ESC, CTRL_C, CTRL_D, CTRL_O, PAGE_UP, PAGE_DOWN, SHIFT_TAB = "\r", "\x1b[B", "\x1b", "\x03", "\x04", "\x0f", "\x1b[5~", "\x1b[6~", "\x1b[Z"


class Err(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status_code = status


def wait_for(predicate, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("the screen never got there")


class _Typist:
    """What a script types with: send_text() hands a chunk of console input to the running view, which presses its
    keys, and returns once they were taken in."""

    def __init__(self):
        self.chunks = queue.Queue()

    def send_text(self, chunk: str) -> None:
        typed = threading.Event()
        self.chunks.put((chunk, typed))
        if not typed.wait(10):
            raise AssertionError(f"the view never took {chunk!r}")

    async def press(self, pilot) -> None:
        """Presses what was sent since the last call. Runs in the view's own task, as a pilot's presses must."""
        while not self.chunks.empty():
            chunk, typed = self.chunks.get()
            await pilot.press(*_presses(chunk))
            await pilot.pause()
            typed.set()


def fullscreen(session, script, size=(120, 34)):
    """Runs session() in the full-screen view with no console, through the door the program uses
    (ui.view._run_fullscreen). script(pipe, screen) runs on its own thread and types the keys with
    pipe.send_text(); a watchdog closes the view if a test's keys never finish it. Returns the conversation text
    and the view."""
    failures, made = [], []
    pipe = _Typist()

    class Driven(tv._TextualView):
        def run(self, work):
            made.append(self)
            self._work = work
            try:
                asyncio.run(self.sit())
            finally:
                self._ended()

        async def sit(self):
            async with self.app.run_test(size=size) as pilot:
                def driver():
                    try:
                        script(pipe, self)
                    except BaseException as e:
                        failures.append(e)
                        self.close()

                thread = threading.Thread(target=driver, daemon=True)
                thread.start()
                end = time.monotonic() + 15
                while not self.closed and time.monotonic() < end:
                    await pipe.press(pilot)
                    await pilot.pause(0.005)
                self.close()
                await pilot.pause()
                await asyncio.to_thread(thread.join, 5)

    saved_enabled, side = ui.widgets._ui_enabled, tv.SIDE_PANEL_WIDTH
    ui.widgets._ui_enabled = lambda: True
    try:
        with mock.patch.object(tv, "PASTE_GAP_SECONDS", 0), mock.patch.object(tv, "CLICK_GRACE_SECONDS", 0), \
                mock.patch.object(ui.view, "_view_class", lambda: Driven):
            try:
                ui.view._run_fullscreen(session)
            except BaseException:
                if not failures:   # the script's own failure says more than what it did to the session
                    raise
    finally:
        ui.widgets._ui_enabled, tv.SIDE_PANEL_WIDTH = saved_enabled, side
    if failures:
        raise failures[0]
    return made[0].plain_text(), made[0]


@contextlib.contextmanager
def bare_screen():
    """A view that is built but not run, for looking at what its parts would draw."""
    yield tv._TextualView()


def side_fragments(screen) -> list:
    """What the side panel's parts say at the view's size, top to bottom, as (style, text) pieces."""
    rows = max(screen._size().rows - 3 - screen._il5_rows(), 1) + 1
    return [piece for part in screen._side_parts(screen._side_split(rows)[1]).values() for piece in part]


def side_text(screen) -> str:
    """The side panel's text, without the blank row above its first part."""
    return "".join(text for _, text in side_fragments(screen))[1:]


def shown_text(screen) -> str:
    """The conversation as it stands with the detail lines hidden."""
    sink = core.term.Console(file=io.StringIO(), width=screen.body_size()[0], force_terminal=False, color_system=None, legacy_windows=False, highlight=False)
    for item in list(screen.items):
        for objects, kwargs in item.shown(False):
            sink.print(*objects, **kwargs)
    return ui.status._sym(sink.file.getvalue())


def menu_text(screen) -> str:
    """The question the view is asking: its choices, one to a row, and the notes under them."""
    card = screen.card
    return "\n".join([str(choice.render()) for choice in card.query(tv._Choice)] + [str(card.query_one("#card-notes").render())])


class Typed:
    """A box to paste into: its text, and a way to put more in."""

    def __init__(self):
        self.text = ""

    def insert_text(self, more: str) -> None:
        self.text += more


def mode(screen, name):
    wait_for(lambda: screen.mode == name)


class FullScreenSessionTests(unittest.TestCase):
    def setUp(self):
        self.saved = (service.client._init_client, core.models.MODEL, agent.sessions.AUTOSAVE_NAME, security.checkpoints._TURN["id"], security.checkpoints._TURN.get("request", ""))
        service.client._init_client = lambda: None

    def tearDown(self):
        service.client._init_client, core.models.MODEL, agent.sessions.AUTOSAVE_NAME, security.checkpoints._TURN["id"], security.checkpoints._TURN["request"] = self.saved
        toolset.plan.set_tasks([])

    def test_main_uses_the_view_on_a_real_console_and_the_plain_prompt_otherwise(self):
        ran = []
        with sandbox(), mock.patch.object(service.client, "_init_client", lambda: None), \
                mock.patch.object(service.keystatus, "start_api_key_check", lambda: None), \
                mock.patch.object(program.main, "_session", lambda: ran.append("plain")), \
                mock.patch.object(ui.view, "_run_fullscreen", lambda session: ran.append("view")):
            for real_console, shown in ((True, "view"), (False, "plain")):
                with mock.patch.object(ui.widgets, "_ui_enabled", lambda: real_console):
                    cli.main()
                self.assertEqual(ran.pop(), shown)

    def test_a_failure_in_the_session_closes_the_view_and_surfaces(self):
        def session():
            raise RuntimeError("boom")

        with sandbox():
            with self.assertRaisesRegex(RuntimeError, "boom"):
                fullscreen(session, lambda pipe, screen: None)
            self.assertIsNone(ui.view.SCREEN)

    def test_a_narrow_window_keeps_the_key_indicator(self):
        with sandbox(), on_service(), bare_screen() as screen:
            service.keystatus.API_STATUS.update(state="locked")
            class Size: rows, columns = 30, 40
            screen._size = lambda: Size
            bar = "".join(t for _, t in screen._bar_text())
            self.assertIn("API key locked", bar)
            self.assertNotIn(os.path.basename(os.getcwd()), bar)   # the folder is given up before the key's state
            self.assertLessEqual(cell_len("".join(t for _, t in screen._hint_text())), 40)


class ApiKeyStatusTests(unittest.TestCase):
    class Probe:
        """A stand-in client: models.list() and chat.completions.create() raise or return as scripted."""
        def __init__(self, models=None, chat=None):
            self.calls = []
            outer = self

            class Models:
                def list(self_inner):
                    outer.calls.append("models")
                    if models is not None:
                        raise models
                    return []

            class Completions:
                def create(self_inner, **kwargs):
                    outer.calls.append(("chat", kwargs.get("max_tokens")))
                    if chat is not None:
                        raise chat
                    return object()

            self.models = Models()
            self.chat = type("Chat", (), {"completions": Completions()})()

        def with_options(self, **kwargs):
            self.options = kwargs
            return self

    def check(self, **kwargs):
        probe = self.Probe(**kwargs)
        with sandbox(client=probe):
            return service.keystatus.check_api_key(), probe

    def test_a_clean_model_list_means_the_key_works_and_costs_nothing(self):
        (state, _), probe = self.check()
        self.assertEqual(state, "ok")
        self.assertEqual(probe.calls, ["models"])
        self.assertEqual(probe.options["max_retries"], 0)

    def test_a_rejected_model_list_is_confirmed_on_the_chat_endpoint(self):
        for models in (Err(403), Err(404), Err(401)):
            (state, _), probe = self.check(models=models)            # the gateway said no, but chat works
            self.assertEqual(state, "ok")
            self.assertEqual(probe.calls, ["models", ("chat", 1)])

    def test_locked_unreachable_and_other_refusals(self):
        self.assertEqual(self.check(models=Err(403), chat=Err(403))[0][0], "locked")
        self.assertEqual(self.check(models=Err(404), chat=Err(401))[0][0], "locked")
        self.assertEqual(self.check(models=Err(404), chat=Err(503))[0][0], "unreachable")
        self.assertEqual(self.check(models=Err(404), chat=Err(429))[0][0], "ok")      # the key was accepted
        self.assertEqual(self.check(models=Err(404), chat=Err(400))[0][0], "ok")
        self.assertEqual(self.check(models=TimeoutError())[0][0], "unreachable")
        self.assertEqual(self.check(models=ValueError("odd"))[0][0], "unknown")
        with sandbox():
            core.key.client = None
            self.assertEqual(service.keystatus.check_api_key()[0], "unknown")

    def test_the_startup_check_runs_in_the_background_and_never_raises(self):
        class Broken:
            def with_options(self, **kwargs):
                raise RuntimeError("no network stack")

        with sandbox(client=Broken()):
            service.keystatus.start_api_key_check().join(5)
            self.assertEqual(service.keystatus.API_STATUS["state"], "unknown")
        with sandbox(client=self.Probe(models=Err(403), chat=Err(403))):
            service.keystatus.start_api_key_check().join(5)
            self.assertEqual(service.keystatus.API_STATUS["state"], "locked")

    def test_a_rejected_request_marks_the_key_locked_and_says_what_to_do(self):
        class Rejecting:
            class chat:
                class completions:
                    @staticmethod
                    def create(**kwargs):
                        raise Err(403)

        with sandbox(client=Rejecting()), on_service():
            agent.loop.run_agent_turn([{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}])
            self.assertEqual(service.keystatus.API_STATUS["state"], "locked")
            self.assertIn("unlock", output())
            self.assertIn("/key", output())

    def test_only_genai_mil_is_said_to_lock_its_keys(self):
        class Rejecting:
            class chat:
                class completions:
                    @staticmethod
                    def create(**kwargs):
                        raise Err(401)

        for url, name in (("https://api.openai.com/v1", "OpenAI"), ("https://api.groq.com/openai/v1", "Groq"),
                          ("https://llm.example.org/v1", "llm.example.org")):
            with sandbox(client=Rejecting()), on_service(url):
                agent.loop.run_agent_turn([{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}])
                shown = " ".join(output().split())
                self.assertEqual(service.keystatus.API_STATUS["state"], "locked")
                self.assertIn(f"{name} rejected your API key. The key may be incorrect or expired".lower(), shown.lower())
                self.assertIn("/key", shown)
                self.assertNotIn("GenAI.mil", shown)
                self.assertNotIn("lock", shown)
                self.assertEqual(service.limits.api_label(), "API key not accepted")
            with sandbox(client=self.Probe(models=Err(403), chat=Err(403))), on_service(url):
                ui.commands._cmd_key({}, "")
                self.assertIn("API key not accepted", output())
                self.assertIn(f"{name} rejected your API key", " ".join(output().split()))
                self.assertNotIn("GenAI.mil", output())
        with sandbox(), on_service("https://llm.example.org/v1"):   # the address the service itself gives is still shown
            service.limits.SERVICE["unlock_url"] = "https://llm.example.org/keys"
            self.assertIn("https://llm.example.org/keys", service.keystatus.locked_help())

    def test_a_reply_arriving_clears_a_stale_warning(self):
        with sandbox(client=ScriptedClient([text("Hi.")])):
            service.keystatus.API_STATUS.update(state="locked")
            agent.loop.run_agent_turn([{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}])
            self.assertEqual(service.keystatus.API_STATUS["state"], "ok")

    def test_key_command(self):
        with sandbox(client=self.Probe(models=Err(403), chat=Err(403))), on_service():
            ui.commands._cmd_key({}, "")
            self.assertIn("API key locked", output())
            self.assertIn("unlock", output())
        with sandbox(client=self.Probe()):
            ui.commands._cmd_key({}, "")
            self.assertIn("API key OK", output())
        self.assertIn("/key", ui.tips.COMMANDS)


class ModelListTests(unittest.TestCase):
    def test_the_catalog_models_are_offered_and_the_service_list_is_added(self):
        ids = [m[0] for m in core.backend.AVAILABLE_MODELS]
        if not core.env.DEV_MODE:
            for name in ("hydrogen", "carbon", "neon", "argon"):
                self.assertIn(f"gemini-4-{name}-withtools", ids)

        class Listing:
            def with_options(self, **kwargs):
                return self

            class models:
                @staticmethod
                def list():
                    item = lambda i: type("M", (), {"id": i})()
                    return type("L", (), {"data": [item("gemini-5-xenon-withtools"), item("text-embedding-9"),
                                                   item("bad id\x1b[2J"), item("models/gemini-4-argon-withtools")]})()

        with sandbox(client=Listing()):
            live = [m[0] for m in service.keystatus._live_models()]
            self.assertEqual(live, ["gemini-4-argon-withtools", "gemini-5-xenon-withtools"])
            with typed(""):
                agent.sessions.select_model_interactive("")
            self.assertIn("gemini-5-xenon-withtools", output())
            self.assertEqual(output().count("gemini-4-argon-withtools"), 1)   # not listed twice
        with sandbox(client=ScriptedClient()):   # a service with no model list: the built-in ones still show
            self.assertEqual(service.keystatus._live_models(), [])


class EndpointSettingTests(unittest.TestCase):
    """No service address is built in: it is a setting like the key, and the first run asks for it."""
    DEFAULT = "https://fallback.example/v1"

    def setUp(self):
        self.saved = (core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME, core.backend.API_URL_WARNING, core.env.global_env_path, toolset.desktop._clipboard_text_raw)
        self.addCleanup(setattr, core.key, "_key_refused", core.key._key_refused)
        self.addCleanup(core.key._CHOSEN.update, url="")
        self.addCleanup(os.environ.update, {k: v for k, v in os.environ.items() if k == core.backend.API_KEY_ENV})

    def tearDown(self):
        core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME, core.backend.API_URL_WARNING, core.env.global_env_path, toolset.desktop._clipboard_text_raw = self.saved

    def test_unset_or_blank_means_no_endpoint_yet(self):
        for raw in (None, "", "   "):
            self.assertEqual(core.backend._endpoint_setting(raw), ("", ""))
            self.assertEqual(core.backend._endpoint_setting(raw, self.DEFAULT), (self.DEFAULT, ""))

    def test_https_and_local_http_are_accepted(self):
        for raw in ("https://example.mil/v1", ' "https://example.mil/v1" ', "http://localhost:11434/v1", "http://127.0.0.1:8080/v1"):
            url, warning = core.backend._endpoint_setting(raw, self.DEFAULT)
            self.assertEqual((url, warning), (raw.strip().strip('"'), ""))

    def test_anything_that_would_leak_the_key_or_is_not_an_address_is_refused_with_a_warning(self):
        for raw in ("http://example.mil/v1", "ftp://example.mil", "example.mil/v1", "https://", "https://user:pw@example.mil/v1",
                    "https://exa mple.mil", "https://example.mil/\x1b[2J", "javascript:alert(1)", "https://[bad"):
            url, warning = core.backend._endpoint_setting(raw)
            self.assertEqual(url, "", raw)
            self.assertIn("EUSTACE_API_URL", warning)
            self.assertEqual(core.backend._endpoint_setting(raw, self.DEFAULT)[0], self.DEFAULT)

    def test_no_service_address_is_written_into_the_program(self):
        self.assertEqual(core.backend.API_URL_ENV, "EUSTACE_API_URL")
        self.assertFalse(any(hasattr(module, "DEFAULT_API_URL") for module in MODULES))
        here = os.path.dirname(os.path.abspath(__file__))
        # the one place an address is written down is the list of services a person chooses from (core.backend.PROVIDERS)
        for path in program_files() + [os.path.join(here, "..", name) for name in ("install-block.ps1", "system_prompt.md", "pyproject.toml")]:
            with open(path, encoding="utf-8") as f:
                found = re.findall(r"https?://[\w.-]*genai\.mil", f.read(), re.I)
            self.assertEqual(found, ["https://api.genai.mil"] if path.replace("\\", "/").endswith("core/backend.py") else [], path)

    def test_the_services_offered_by_name_are_usable_addresses_and_the_il5_one_is_among_them(self):
        names = [name for name, _ in core.backend.PROVIDERS]
        self.assertEqual(len(set(names)), len(names))
        for name, url in core.backend.PROVIDERS:
            self.assertEqual(core.backend._endpoint_setting(url), (url, ""), name)
            self.assertEqual(core.backend._backend_name(url), name)
            self.assertEqual(core.backend._backend_name(url.rstrip("/") + "/"), name)
        host, path = core.backend.IL5_ENDPOINT
        self.assertIn(("GenAI.mil", f"https://{host}{path}"), core.backend.PROVIDERS)
        # the most common services first, then GenAI.mil, then the model servers on this PC
        self.assertEqual(names, ["OpenAI", "Claude (Anthropic)", "Google Gemini", "OpenRouter", "Groq", "DeepSeek", "GenAI.mil",
                                 "Ollama on this PC", "LM Studio on this PC"])
        self.assertEqual([core.backend.needs_no_key(url) for _, url in core.backend.PROVIDERS].count(True), 2)
        self.assertFalse(core.backend.needs_no_key("https://localhost.example.com/v1"))

    def test_a_policy_list_of_hosts_narrows_the_services_offered(self):
        allowed = core.policy._host_allowed
        try:
            core.policy._host_allowed = lambda host: host.endswith("genai.mil")
            self.assertEqual(core.backend.providers(), [("GenAI.mil", "https://api.genai.mil/v1")])
        finally:
            core.policy._host_allowed = allowed

    def test_the_service_is_named_from_its_address(self):
        self.assertEqual(core.backend._backend_name("https://api.anything.genai.mil/v1"), "GenAI.mil")
        self.assertEqual(core.backend._backend_name("https://genai.mil/v1"), "GenAI.mil")
        self.assertEqual(core.backend._backend_name("https://notgenai.mil/v1"), "notgenai.mil")
        self.assertEqual(core.backend._backend_name("http://localhost:8080/v1"), "localhost")
        self.assertEqual(core.backend._backend_name("http://localhost:11434/v1"), "Ollama on this PC")
        self.assertEqual(core.backend._backend_name(""), "the AI service")

    def first_run(self, home, answers, refused=()):
        """A first start with these answers typed, on a PC with no service and no key yet: what was asked, in order."""
        core.env.global_env_path = os.path.join(home, ".env")
        core.backend.BACKEND_BASE_URL, core.backend.API_URL_WARNING = "", ""
        os.environ.pop(core.backend.API_KEY_ENV, None)
        answers, asked = list(answers), []
        core.term.console.input = lambda prompt="", **kw: (asked.append("key" if kw.get("password") else "list"), answers.pop(0))[1]
        core.key._key_refused = lambda key: key in refused
        core.key.confirm_service_host(core.key.ensure_api_url())
        return core.key.ensure_api_key(), asked

    def env_file(self):
        try:
            with open(core.env.global_env_path, encoding="utf-8") as f:
                return f.read()
        except OSError:
            return ""

    def test_the_first_run_asks_for_the_address_and_saves_it_with_the_key(self):
        with sandbox() as (_, home):
            other = str(len(core.backend.PROVIDERS) + 1)
            key, _ = self.first_run(home, ["", "0", other, "", "http://example.mil/v1", " https://svc.genai.mil/v1 ", "sk-1"])
            self.assertEqual(key, "sk-1")
            self.assertEqual((core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME), ("https://svc.genai.mil/v1", "GenAI.mil"))
            self.assertIn("EUSTACE_API_URL=https://svc.genai.mil/v1", self.env_file())
            said = " ".join(output().split())
            self.assertIn("Which AI service do you use?", said)
            self.assertIn(f"{other} Another service (you type its address)", said)
            self.assertIn(f"Type a number from 1 to {other}.", said)
            self.assertNotIn("EUSTACE_API_URL)", said)   # the variable's name is not something to ask a person for
            self.assertIn("That was empty", said)
            self.assertIn("is not a usable address", said)
            core.term.console.input = lambda prompt="", **kw: self.fail("asked again with an address already set")
            self.assertEqual(core.key.ensure_api_url(), "https://svc.genai.mil/v1")

    def test_the_first_run_takes_a_service_by_its_number(self):
        with sandbox() as (_, home):
            for answer, name in (("1", "OpenAI"), ("7", "GenAI.mil"), ("8", "Ollama on this PC")):
                core.env.global_env_path = os.path.join(home, name + ".env")
                core.backend.BACKEND_BASE_URL, core.backend.API_URL_WARNING = "", ""
                core.term.console.input = lambda prompt="", answer=answer, **kw: answer
                url = core.key.ensure_api_url()
                self.assertEqual(url, dict(core.backend.PROVIDERS)[name])
                self.assertEqual(core.backend.BACKEND_NAME, name)
                self.assertEqual(core.key._CHOSEN["url"], url)
            self.assertEqual(core.backend._on_il5_endpoint(), False)

    def test_a_service_is_not_saved_until_its_key_is_in(self):
        # Cole's locked test PC, 2027-01-02: OpenAI picked by mistake, no key for it, Eustace closed. Every later
        # start asked for the OpenAI key and never showed the list again.
        with sandbox() as (_, home):
            with self.assertRaises(SystemExit):
                self.first_run(home, ["1", "", "", ""])
            self.assertEqual(self.env_file(), "")
            self.assertIsNone(core.config._read_config().get("service_host"))

    def test_back_at_the_key_prompt_shows_the_list_again(self):
        with sandbox() as (_, home):
            key, asked = self.first_run(home, ["1", "back", "3", "sk-gem"])
            self.assertEqual(asked, ["list", "key", "list", "key"])
            self.assertEqual(key, "sk-gem")
            self.assertEqual(core.backend.BACKEND_NAME, core.backend.PROVIDERS[2][0])
            self.assertEqual(core.key._CHOSEN["url"], core.backend.PROVIDERS[2][1])
            kept = self.env_file()
            self.assertIn(f"EUSTACE_API_URL={core.backend.PROVIDERS[2][1]}\n", kept)
            self.assertNotIn(core.backend.PROVIDERS[0][1], kept)
            self.assertIn("To choose a different service, type back and press Enter.", " ".join(output().split()))
            self.assertEqual(core.config._read_config().get("service_host"), core.key._service_host(core.backend.PROVIDERS[2][1]))

    def test_back_to_a_model_server_on_this_pc_asks_for_no_key(self):
        with sandbox() as (_, home):
            key, asked = self.first_run(home, ["1", "B", "8"])
            self.assertEqual((key, asked), (core.key.LOCAL_KEY, ["list", "key", "list"]))
            self.assertEqual(self.env_file(), f"EUSTACE_API_URL={dict(core.backend.PROVIDERS)['Ollama on this PC']}\n")

    def test_a_service_saved_by_an_earlier_version_without_a_key_can_be_left(self):
        with sandbox() as (_, home):
            core.env.global_env_path = os.path.join(home, ".env")
            url = core.backend.PROVIDERS[0][1]
            core.key._merge_env_line(core.env.global_env_path, core.backend.API_URL_ENV, url)
            core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME = url, core.backend._backend_name(url)
            os.environ.pop(core.backend.API_KEY_ENV, None)
            answers = ["back", "2", "sk-claude"]
            core.term.console.input = lambda prompt="", **kw: answers.pop(0)
            core.key._key_refused = lambda key: False
            core.key.ensure_api_url()
            self.assertEqual(core.key.ensure_api_key(), "sk-claude")
            self.assertIn(f"EUSTACE_API_URL={core.backend.PROVIDERS[1][1]}\n", self.env_file())
            self.assertNotIn(url, self.env_file())

    def test_an_address_set_outside_eustace_has_no_way_back(self):
        with sandbox() as (_, home):
            core.env.global_env_path = os.path.join(home, ".env")
            core.backend.BACKEND_BASE_URL = "https://set.elsewhere.example/v1"   # from the environment, not Eustace's file
            os.environ.pop(core.backend.API_KEY_ENV, None)
            answers = ["back", "sk-real"]
            core.term.console.input = lambda prompt="", **kw: answers.pop(0)
            core.key._key_refused = lambda key: False
            core.key.ensure_api_url()
            self.assertEqual(core.key.ensure_api_key(), "back")   # a key like any other there
            self.assertNotIn("type back", " ".join(output().split()))

    def test_a_key_the_service_refuses_is_not_saved_and_is_asked_for_again(self):
        with sandbox() as (_, home):
            key, asked = self.first_run(home, ["1", "sk-wrong", "sk-right"], refused=("sk-wrong",))
            self.assertEqual((key, asked), ("sk-right", ["list", "key", "key"]))
            self.assertNotIn("sk-wrong", self.env_file())
        with sandbox() as (_, home):   # refused every time (a GenAI.mil key that is locked): Eustace starts with it, and Settings can replace it
            key, asked = self.first_run(home, ["1", "a", "a", "a"], refused=("a",))
            self.assertEqual((key, asked), ("a", ["list", "key", "key", "key"]))
            self.assertIn(f"EUSTACE_API_URL={core.backend.PROVIDERS[0][1]}\n", self.env_file())
            self.assertIn("You can replace it in Settings.", " ".join(output().split()))

    def test_a_key_already_set_for_the_account_keeps_the_service_chosen(self):
        with sandbox() as (_, home):
            core.env.global_env_path = os.path.join(home, ".env")
            core.backend.BACKEND_BASE_URL, core.backend.API_URL_WARNING = "", ""
            core.term.console.input = lambda prompt="", **kw: "1"
            with mock.patch.dict(os.environ, {core.backend.API_KEY_ENV: "sk-from-the-account"}):
                core.key.ensure_api_url()
                self.assertEqual(core.key.ensure_api_key(), "sk-from-the-account")
            self.assertEqual(self.env_file(), f"EUSTACE_API_URL={core.backend.PROVIDERS[0][1]}\n")

    def test_the_first_key_is_tried_on_the_service_chosen(self):
        with sandbox() as (_, home):
            core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME = "https://api.example.com/v1", "example.com"
            tried = []
            for state, refused in (("locked", True), ("ok", False), ("unreachable", False), ("unknown", False)):
                with mock.patch.object(service.keystatus, "check_api_key", lambda client, state=state: (tried.append((client.base_url, client._api_key)), (state, ""))[1]):
                    self.assertEqual(core.key._key_refused("sk-1"), refused)
            self.assertEqual(tried[0][1], "sk-1")
            self.assertIn("api.example.com", str(tried[0][0]))
            self.assertIn("example.com did not accept that key. Check that the key is correct", " ".join(output().split()))

    def test_a_model_server_on_this_pc_is_not_asked_for_a_key(self):
        with sandbox() as (_, home):
            core.env.global_env_path = os.path.join(home, ".env")
            core.backend.BACKEND_BASE_URL = "http://localhost:11434/v1"
            core.backend.BACKEND_NAME = core.backend._backend_name(core.backend.BACKEND_BASE_URL)
            os.environ.pop("STARK_API_KEY", None)
            core.term.console.input = lambda *a, **kw: self.fail("asked for a key")
            self.assertEqual(core.key.ensure_api_key(), core.key.LOCAL_KEY)

    def test_a_saved_address_that_cannot_be_used_is_said_and_asked_for_again(self):
        with sandbox() as (_, home):
            core.env.global_env_path = os.path.join(home, ".env")
            core.backend.BACKEND_BASE_URL, core.backend.API_URL_WARNING = core.backend._endpoint_setting("http://example.mil/v1")
            core.term.console.input = lambda prompt="", **kw: "\x16"            # Ctrl+V in the old console
            toolset.desktop._clipboard_text_raw = lambda: "https://example.mil/v1"
            self.assertEqual(core.key.ensure_api_url(), "https://example.mil/v1")
            self.assertIn("is not a usable address", " ".join(output().split()))
            self.assertEqual(core.backend.BACKEND_NAME, "example.mil")

    def test_three_bad_answers_stop_eustace_without_saving_anything(self):
        with sandbox() as (_, home):
            core.env.global_env_path = os.path.join(home, ".env")
            core.backend.BACKEND_BASE_URL, core.backend.API_URL_WARNING = "", ""
            core.term.console.input = lambda prompt="", **kw: "nope"
            with self.assertRaises(SystemExit):
                core.key.ensure_api_url()
            self.assertFalse(os.path.exists(core.env.global_env_path))


class ApiErrorTextTests(unittest.TestCase):
    def test_an_html_error_page_is_reduced_to_its_title(self):
        class Response:
            text = "<!doctype html>\n<html><head><title>Unauthorized Access -\n GenAI.mil</title></head><body>...</body></html>"
            url, headers = "https://x", {}

        error = Err(503)
        error.response, error.body = Response(), None
        line = service.client._format_api_error(error)
        self.assertIn("API error 503", line)
        self.assertIn("web page titled: Unauthorized Access - GenAI.mil", line)
        self.assertNotIn("<html", line)


class SidePanelTests(unittest.TestCase):
    def setUp(self):
        self.saved = (list(toolset.plan._TASKS), dict(security.checkpoints._ACTIVITY))

    def tearDown(self):
        toolset.plan.set_tasks(self.saved[0])
        security.checkpoints._ACTIVITY.update(self.saved[1])

    def side(self, screen):
        return side_text(screen)

    def test_it_shows_progress_documents_and_changes_and_hides_when_narrow_or_empty(self):
        with sandbox(), bare_screen() as screen:
            class Wide: rows, columns = 36, 124
            class Narrow: rows, columns = 36, 90
            screen._size = lambda: Wide
            toolset.plan.set_tasks([])
            security.checkpoints._ACTIVITY.update(using=[], changed=[])
            self.assertFalse(screen.side_shown())                      # not on the start screen
            screen.started = True                                      # the first request was sent
            self.assertFalse(screen.side_shown())                      # 2.21.1: and not while it has nothing to show
            self.assertEqual(side_text(screen), "")
            self.assertEqual(screen.body_size()[0], 122)               # the conversation has the whole width, less its scrollbar and a spare column
            screen.started = False
            toolset.plan.set_tasks([{"text": "Read the three reports", "status": "done"},
                           {"text": "Write a summary that is long enough to need a second line here", "status": "in_progress"}])
            security.checkpoints._ACTIVITY.update(using=["C:\\Users\\me\\Downloads\\Kadena trip report.pdf", "notes.docx"],
                                 changed=[("/x/Summary.docx", False), ("/x/roster.xlsx", True)])
            self.assertTrue(screen.side_shown())
            shown = self.side(screen)
            self.assertIn("PROGRESS · 1 OF 2", shown)
            self.assertIn("✓ Read the three reports", shown)
            self.assertIn("❯ Write a summary", shown)
            self.assertIn("notes.docx", shown)
            self.assertIn("Summary.docx new", shown)
            self.assertIn("roster.xlsx\n", shown)
            self.assertTrue(all(cell_len(line) <= tv.SIDE_PANEL_WIDTH for line in shown.splitlines()))
            self.assertEqual(screen.body_size()[0], 124 - tv.SIDE_PANEL_WIDTH - 3)   # Rich draws beside it, not under
            screen.side = False                                                       # Ctrl+B
            self.assertFalse(screen.side_shown())
            screen.side = True
            screen._size = lambda: Narrow
            self.assertFalse(screen.side_shown())
            self.assertEqual(screen.body_size()[0], 88)

    def test_a_request_records_what_it_read_and_changed_and_the_next_one_starts_clean(self):
        client = ScriptedClient(
            [call("read_file", json.dumps({"path": "notes.txt"}), id="r"), call("read_file", json.dumps({"path": "missing.txt"}), id="m", index=1),
             call("write_file", json.dumps({"path": "out.txt", "content": "x"}), id="w", index=2)],
            [text("done")], [text("hello again")])
        with sandbox(client=client, approval=RecordingApproval(default=True)) as (ws, _):
            with open(os.path.join(ws, "notes.txt"), "w") as f:
                f.write("n")
            messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "go"}]
            agent.loop.run_agent_turn(messages)
            self.assertEqual(security.checkpoints._ACTIVITY["using"], ["notes.txt"])                    # the failed read is not listed
            self.assertEqual([(os.path.basename(p), existed) for p, existed in security.checkpoints._ACTIVITY["changed"]], [("out.txt", False)])
            messages.append({"role": "user", "content": "hi"})
            agent.loop.run_agent_turn(messages)
            self.assertEqual(security.checkpoints._ACTIVITY, {"using": [], "changed": []})

    def test_with_the_panel_showing_a_checklist_update_is_one_line_in_the_conversation(self):
        with sandbox(), bare_screen() as screen:
            class Wide: rows, columns = 36, 124
            screen._size = lambda: Wide
            saved, saved_console = ui.view.SCREEN, core.term.console
            ui.view.SCREEN, core.term.console = screen, screen.console
            try:
                toolset.plan.update_tasks([{"text": "Read them", "status": "done"}, {"text": "Write it", "status": "in_progress"}])
            finally:
                ui.view.SCREEN, core.term.console = saved, saved_console
            shown = screen.plain_text()
            self.assertIn("❯ Write it", shown)
            self.assertNotIn("Progress 1/2", shown)

    def test_the_users_own_list_sits_under_the_plan_and_the_files(self):
        with sandbox(), bare_screen() as screen:
            class Wide: rows, columns = 36, 124
            screen._size = lambda: Wide
            toolset.plan.set_tasks([])
            security.checkpoints._ACTIVITY.update(using=[], changed=[])
            screen.started = True
            toolset.todo.change_todos("add", texts=["Call the clinic", "Send the trip report to Maj Smith before Friday at noon", "Book travel"])
            toolset.todo.change_todos("done", numbers=[1])
            toolset.plan.set_tasks([{"text": "Read the three reports", "status": "in_progress"}])
            security.checkpoints._ACTIVITY.update(using=["notes.docx"], changed=[("/x/" + "a" * 60 + ".docx", False)])
            shown = self.side(screen)
            self.assertIn("… new\n", shown)                  # a long name leaves room for the word after it
            self.assertLess(shown.index("PROGRESS"), shown.index("USING"))
            self.assertLess(shown.index("USING"), shown.index("YOUR LIST · 2 TO DO"))
            self.assertIn(" 1 Send the trip report to Maj\n   Smith before Friday at noon\n 2 Book travel\n ✓ Call the clinic\n", shown)
            self.assertTrue(shown.endswith("Call the clinic\n"))
            self.assertFalse(shown.startswith("\n"))
            self.assertTrue(all(cell_len(line) <= tv.SIDE_PANEL_WIDTH for line in shown.splitlines()))
            toolset.todo.change_todos("done", numbers=[1, 2])
            self.assertIn("YOUR LIST · ALL DONE", self.side(screen))

    def test_a_part_with_nothing_in_it_takes_no_room(self):
        """2.21.1: no heading and no line saying what would appear there. Each part shows up with its first
        entry, and the panel itself with the first part."""
        with sandbox(), bare_screen() as screen:
            class Wide: rows, columns = 36, 124
            screen._size = lambda: Wide
            screen.started = True
            toolset.plan.set_tasks([])
            security.checkpoints._ACTIVITY.update(using=[], changed=[])
            security.checkpoints._ACTIVITY.update(using=["notes.docx"])
            self.assertEqual(self.side(screen), " USING\n notes.docx\n")
            security.checkpoints._ACTIVITY.update(using=[])
            toolset.todo.change_todos("add", texts=["Call the clinic"])
            self.assertEqual(self.side(screen), " YOUR LIST · 1 TO DO\n 1 Call the clinic\n")
            toolset.plan.set_tasks([{"text": "Read the reports", "status": "pending"}])
            shown = self.side(screen)
            self.assertTrue(shown.startswith(" PROGRESS · 0 OF 1\n"))
            for gone in ("FILES", "USING", "CHANGED", "NOTES", "once you", "Documents Eustace reads", "Ask Eustace to add"):
                self.assertNotIn(gone, shown)
            toolset.notes.scratchpad("Findings", "Quote is $48,750")
            self.assertLess(self.side(screen).index("PROGRESS"), self.side(screen).index("EUSTACE'S NOTES"))
            toolset.plan.set_tasks([])
            toolset.notes._PAD.clear()
            toolset.todo.change_todos("remove", numbers=[1])
            self.assertFalse(screen.side_shown())

    def test_a_list_with_something_to_do_shows_the_panel_from_the_start_screen(self):
        with sandbox(), bare_screen() as screen:
            class Wide: rows, columns = 36, 124
            class Narrow: rows, columns = 36, 90
            screen._size = lambda: Wide
            toolset.plan.set_tasks([])
            security.checkpoints._ACTIVITY.update(using=[], changed=[])
            self.assertFalse(screen.side_shown())
            toolset.todo.change_todos("add", texts=["Call the clinic"])
            self.assertTrue(screen.side_shown())
            self.assertNotIn("to do", "".join(t for _, t in screen._bar_text()))
            screen._size = lambda: Narrow                     # too narrow for the panel: the top row keeps the count
            self.assertFalse(screen.side_shown())
            self.assertIn("1 to do", "".join(t for _, t in screen._bar_text()))
            screen._size = lambda: Wide
            toolset.todo.change_todos("done", numbers=[1])             # nothing left to do: nothing to show before a request
            self.assertFalse(screen.side_shown())

    def test_a_long_list_or_a_short_window_never_pushes_the_list_off_the_panel(self):
        with sandbox(), bare_screen() as screen:
            toolset.plan.set_tasks([])
            security.checkpoints._ACTIVITY.update(using=[], changed=[])
            screen.started = True
            toolset.todo.change_todos("add", texts=[f"A thing to do that takes more than one row to say, number {n}" for n in range(1, 41)])
            class Tall: rows, columns = 60, 124
            screen._size = lambda: Tall                       # room for every item on a row of its own, not on two
            shown = self.side(screen)
            self.assertEqual(shown.split("YOUR LIST")[1].count("\n"), 41)
            self.assertIn(" 40 A thing to do that takes m…\n", shown)
            for rows in (36, 24, 14, 8):
                class Size: columns = 124
                Size.rows = rows
                screen._size = lambda: Size
                shown = self.side(screen)
                self.assertEqual(shown.count("\n"), rows - 3, rows)          # the panel is full and nothing is under its edge
                self.assertIn("YOUR LIST · 40 TO DO", shown)
                last = shown.splitlines()[-1]
                self.assertRegex(last, r"^ and \d+ more · /todo$")
                listed = shown.split("YOUR LIST")[1].count("A thing")
                self.assertEqual(int(last.split()[1]), 40 - listed)
                self.assertTrue(all(cell_len(line) <= tv.SIDE_PANEL_WIDTH for line in shown.splitlines()))
            # a plan and a request's files above it: the files give room before the list goes under its few rows
            class Short: rows, columns = 24, 124
            screen._size = lambda: Short
            toolset.plan.set_tasks([{"text": f"Step {n}", "status": "pending"} for n in range(1, 7)])
            security.checkpoints._ACTIVITY.update(using=[f"file{n}.docx" for n in range(8)], changed=[(f"/x/out{n}.docx", False) for n in range(8)])
            shown = self.side(screen)
            self.assertIn("Step 6", shown)
            self.assertIn("and 7 earlier", shown)
            self.assertNotIn("out6.docx", shown)
            self.assertIn("out7.docx", shown)
            self.assertGreaterEqual(shown.split("YOUR LIST")[1].count("\n"), tv.SIDE_TODO_MIN_ROWS - 1)
            self.assertTrue(shown.endswith(" 3 A thing to do that takes mo…\n and 37 more · /todo\n"))
            self.assertEqual(shown.count("\n"), Short.rows - 3)
            toolset.plan.set_tasks([{"text": f"Step {n}", "status": "pending"} for n in range(1, 13)])   # a plan that leaves no room for both
            shown = self.side(screen)
            self.assertNotIn("USING", shown)
            self.assertIn("Step 12", shown)
            self.assertTrue(shown.endswith(" 4 A thing to do that takes mo…\n and 36 more · /todo\n"))
            self.assertEqual(shown.count("\n"), Short.rows - 3)
            toolset.plan.set_tasks([{"text": f"Step {n}", "status": "pending"} for n in range(1, 7)])
            # a list short enough for the room is shown whole, two rows an item, and the files keep theirs
            toolset.todo.change_todos("remove", numbers=list(range(3, 41)))
            screen._size = lambda: Tall
            shown = self.side(screen)
            self.assertIn("out0.docx", shown)
            self.assertNotIn("more · /todo", shown)
            self.assertIn(" 2 A thing to do that takes\n   more than one row to say, n…\n", shown)

    def test_a_change_to_the_list_is_one_line_beside_the_panel_and_the_list_itself_without_it(self):
        for columns, panel in ((124, True), (90, False)):
            with self.subTest(columns=columns), sandbox(), bare_screen() as screen:
                class Size: rows = 36
                Size.columns = columns
                screen._size = lambda: Size
                screen.started = True
                saved, saved_console = ui.view.SCREEN, core.term.console
                ui.view.SCREEN, core.term.console = screen, screen.console
                try:
                    toolset.todo.update_todo_list("add", items=["Call the clinic", "Book travel"])
                finally:
                    ui.view.SCREEN, core.term.console = saved, saved_console
                shown = screen.plain_text()
                self.assertIn("✓ Your list · Added: 2 items", shown)
                self.assertEqual("2 Book travel" in shown, not panel)
                self.assertEqual("Your list · 2 to do" in shown, not panel)


class PlainCardTests(unittest.TestCase):
    """Approval and result cards in the full-screen view."""

    def card(self, ws, context, title, detail="", diff=""):
        with bare_screen() as screen:
            saved, saved_console = ui.view.SCREEN, core.term.console
            ui.view.SCREEN, core.term.console = screen, screen.console
            handler = security.paths.CLIApprovalHandler()
            handler.context = context
            try:
                cut = handler._plain_card(title, detail, diff)
            finally:
                ui.view.SCREEN, core.term.console = saved, saved_console
            return screen.plain_text(), cut, shown_text(screen)

    def test_a_line_that_looks_like_a_diff_header_is_shown_and_a_long_one_is_marked_cut(self):
        with sandbox() as (ws, _):
            target = os.path.join(ws, "notes.txt")
            for old, new in (("", "++ run the cleanup\n-- then delete the log\nplain\n"), ("-- old rule\nkeep\n", "++ new rule\nkeep\n")):
                diff = security.paths.build_unified_diff(old, new, target)
                _, cut, plain = self.card(ws, {"kind": "write", "target": target, "command": None}, "Write file", "", diff)
                self.assertIn("++ run the cleanup" if not old else "+ ++ new rule", plain)
                self.assertIn("-- then delete the log" if not old else "- -- old rule", plain)
                self.assertFalse(cut)
            long_line = "x" * 190 + " and then, past what fits: Remove-Item everything"
            diff = security.paths.build_unified_diff("", long_line + "\n", target)
            _, cut, plain = self.card(ws, {"kind": "write", "target": target, "command": None}, "Write file", "", diff)
            self.assertNotIn("Remove-Item", plain.replace("\n", ""))
            self.assertIn(f"{len(long_line) - 200} more characters on this line; press V", " ".join(plain.replace("│", " ").split()))
            self.assertTrue(cut)                                    # so V is offered, and V shows the rows whole

    def test_a_new_file_says_so_names_its_folder_and_previews_the_start(self):
        diff = "--- a\n+++ b\n@@ -0,0 +1,9 @@\n" + "".join(f"+line {n}\n" for n in range(9))
        with sandbox() as (ws, _):
            target = os.path.join(ws, "Summary.txt")
            everything, cut, plain = self.card(ws, {"kind": "write", "target": target, "command": None},
                                               f"Create new file: {target}", "[bold red]Runs as Administrator[/bold red]", diff)
        self.assertIn("Save this file?", plain)
        self.assertIn("create Summary.txt in", plain)
        self.assertIn(os.path.basename(ws), plain)                 # the folder is always named
        self.assertIn("nothing you have will be replaced", plain)
        self.assertIn("line 0", plain)
        self.assertNotIn("line 8", plain)
        self.assertIn("3 more lines (press V", plain)
        self.assertTrue(cut)
        self.assertIn("Runs as Administrator", plain)              # warnings are never dropped
        self.assertNotIn("Create new file:", plain)                # the technical title is a detail (Ctrl+O)
        self.assertIn(f"Create new file: {target}"[:60], everything.replace("\n", ""))

    def test_an_existing_file_shows_what_goes_and_what_comes(self):
        with sandbox() as (ws, _):
            target = os.path.join(ws, "roster.txt")
            open(target, "w").write("old\n")
            _, cut, plain = self.card(ws, {"kind": "write", "target": target, "command": None}, "Edit",
                                      diff="--- a\n+++ b\n@@\n-old name\n+new name\n")
        self.assertIn("Change this file?", plain)
        self.assertIn("1 line added, 1 removed", plain)
        self.assertIn("- old name", plain)
        self.assertIn("+ new name", plain)
        self.assertIn("/undo", plain)
        self.assertFalse(cut)

    def test_a_command_is_shown_whole_with_control_characters_visible(self):
        command = "Get-ChildItem C:\\Users | Sort-Object Length\x1b[2J" + " -Recurse" * 30
        with sandbox() as (ws, _):
            _, _, plain = self.card(ws, {"kind": "shell", "target": None, "command": command}, "Run PowerShell command")
        self.assertIn("Run this command?", plain)
        flat = plain.replace("\n", "").replace("│", "").replace(" ", "")
        self.assertIn(security.paths._visible_controls(command).replace(" ", ""), flat)
        self.assertNotIn("\x1b[2J", plain)
        self.assertIn("can't be put back with /undo", plain)

    def test_instruction_files_and_other_kinds(self):
        with sandbox() as (ws, _):
            _, _, plain = self.card(ws, {"kind": "write_instructions", "target": os.path.join(ws, "AGENT.md"), "command": None}, "Create")
            self.assertIn("changes how Eustace behaves", plain)
            _, _, plain = self.card(ws, {"kind": "read_outside", "target": "/elsewhere/regs/AFI.pdf", "command": None},
                                    "Read file outside the working directory")
            self.assertIn("Look outside your working folder?", plain)
            self.assertIn("Read file: AFI.pdf in /elsewhere/regs", plain)
            _, _, plain = self.card(ws, {"kind": "outlook", "target": None, "command": None}, "Create a draft email: Budget")
            self.assertIn("Do this in Outlook?", plain)
            self.assertIn("Create a draft email: Budget", plain)
            self.assertIn("never sends mail itself", plain)
            _, _, plain = self.card(ws, {"kind": "clipboard_read", "target": None, "command": None}, "Send clipboard text to the model")
            self.assertIn("Read what you copied?", plain)
            _, _, plain = self.card(ws, {"kind": "clipboard_write", "target": None, "command": None}, "Copy to clipboard")
            self.assertIn("Put this on your clipboard?", plain)
            _, _, plain = self.card(ws, {"kind": "dev_data", "target": None, "command": None}, "Something of a kind with no card of its own")
            self.assertIn("Allow this?", plain)
            _, _, plain = self.card(ws, {"kind": "web_search", "target": None, "command": "per diem Tokyo\x1b[2J"}, "Search the web",
                                    detail="[yellow]Never CUI, PII or PHI[/yellow]")
            self.assertIn("Search the web?", plain)
            self.assertIn("per diem Tokyo", plain)
            self.assertNotIn("\x1b[2J", plain)
            self.assertIn("leave this PC for a public web search", plain)
            self.assertIn("Never CUI, PII or PHI", plain)

    def test_the_classic_layout_keeps_its_panel(self):
        with sandbox() as (ws, _), typed("y"):
            toolset.textio.write_file("a.txt", "x")
            self.assertIn("Approval Required", output())
            self.assertNotIn("Save this file?", output())

    def test_result_card_open_and_show(self):
        opened = []
        saved_startfile = getattr(os, "startfile", None)
        os.startfile = opened.append
        try:
            with sandbox(approval=RecordingApproval(default=True)) as (ws, _), bare_screen() as screen:
                saved, saved_console = ui.view.SCREEN, core.term.console
                ui.view.SCREEN, core.term.console = screen, screen.console
                try:
                    security.checkpoints._TURN["id"] += 1
                    toolset.textio.write_file("Summary.txt", "x")
                    toolset.textio.write_file("tool.ps1", "x")
                    security.checkpoints._finalize_checkpoints(security.checkpoints._TURN["id"])
                    security.checkpoints._print_result_card(security.checkpoints._TURN["id"])
                    shown = screen.plain_text()
                    self.assertIn("Saved", shown)
                    self.assertIn("Summary.txt", shown)
                    self.assertIn("New · in", shown)
                    with mock.patch.object(ui.widgets, "_ask_menu", return_value=None) as asked:
                        security.checkpoints._cmd_open({}, "")                  # two files: asks which, with a list to pick from
                    self.assertEqual(asked.call_args[0][1], [("1", "Summary.txt"), ("2", "tool.ps1")])
                    self.assertEqual(opened, [])
                    with mock.patch.object(ui.widgets, "_ask_menu", return_value="1"):
                        security.checkpoints._cmd_open({}, "")
                    self.assertEqual(opened.pop(), os.path.join(ws, "Summary.txt"))
                    security.checkpoints._cmd_open({}, "1")
                    self.assertEqual(opened, [os.path.join(ws, "Summary.txt")])
                    security.checkpoints._cmd_open({}, "tool")                  # a script is never launched
                    self.assertEqual(len(opened), 1)
                    self.assertIn("only opens documents", screen.plain_text())
                    security.checkpoints._cmd_show({}, "2")
                    self.assertEqual(opened[-1], ws)
                finally:
                    ui.view.SCREEN, core.term.console = saved, saved_console
                    security.checkpoints._LAST_RESULT.clear()
            with sandbox():
                security.checkpoints._cmd_open({}, "")
                self.assertIn("hasn't saved a file", output())
        finally:
            if saved_startfile is None:
                del os.startfile
            else:
                os.startfile = saved_startfile


class StartScreenTests(unittest.TestCase):
    def test_recent_work_is_named_by_what_was_asked(self):
        with sandbox():
            agent.sessions.save_session([{"role": "user", "content": "[Note from Eustace: x]\n\nLeave schedule for December\nmore"},
                              {"role": "assistant", "content": "ok"}], name="auto_1", quiet=True)
            ui.startscreen._print_start_screen()
            shown = output()
        self.assertIn("/resume goes back to", shown)
        self.assertNotIn("/resume 1", shown)   # a number says nothing about the conversation; /resume shows the list
        self.assertIn("Today", shown)
        self.assertIn("Leave schedule for December", shown)
        self.assertNotIn("auto_1", shown)
        self.assertNotIn("Note from Eustace", shown)

    def test_friendly_folder(self):
        home = os.path.expanduser("~")
        self.assertEqual(security.checkpoints._friendly_folder(os.path.join(home, "Downloads")), "Downloads")
        self.assertEqual(security.checkpoints._friendly_folder(os.path.join(home, "Projects", "Q3")), "~" + os.sep + os.path.join("Projects", "Q3"))
        self.assertEqual(security.checkpoints._friendly_folder(home), "your home folder")
        outside = os.path.join(os.path.dirname(home) or os.sep, "shared-drive-x")
        self.assertEqual(security.checkpoints._friendly_folder(outside), outside)



class RegressionsFromTheFirstRealRunTests(unittest.TestCase):
    def test_an_empty_reply_is_asked_again_and_then_said_out_loud(self):
        client = ScriptedClient([], [], [text("Hi.")], [text("   ")], [])
        with sandbox(client=client):
            messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "hello"}]
            agent.loop.run_agent_turn(messages)                       # two empty replies in a row
            shown = output()
            self.assertIn("got no reply from the AI service. Try again.", shown)
            self.assertEqual(len(client.requests), 2)          # asked again once, not forever
            self.assertEqual(messages[-1]["role"], "assistant")
            self.assertIn("No reply came back", messages[-1]["content"])
            messages.append({"role": "user", "content": "hello"})
            agent.loop.run_agent_turn(messages)                       # a normal reply
            self.assertIn("Hi.", output())
            messages.append({"role": "user", "content": "hello"})
            before = len(output())
            agent.loop.run_agent_turn(messages)                       # one empty reply, and the script then runs out
            self.assertIn("Try again", output()[before:])

    def test_each_empty_reply_is_on_record_with_the_reason_given(self):
        """So how often a model sends none (a malformed tool call is one reason) can be counted afterwards."""
        client = ScriptedClient([], [text("Hello!")])
        with sandbox(client=client) as (_, home):
            agent.loop.run_agent_turn([{"role": "system", "content": "s"}, {"role": "user", "content": "hello"}])
            with open(os.path.join(home, "audit.jsonl"), encoding="utf-8") as f:
                events = [json.loads(line) for line in f]
        empty = [e for e in events if e.get("event") == "empty_reply"]
        self.assertEqual([(e["reason"], e["model"]) for e in empty], [("none given", core.models.MODEL)])

    def test_one_empty_reply_followed_by_an_answer_is_invisible(self):
        client = ScriptedClient([], [text("Hello!")])
        with sandbox(client=client):
            agent.loop.run_agent_turn([{"role": "system", "content": "s"}, {"role": "user", "content": "hello"}])
            self.assertIn("Hello!", output())
            self.assertNotIn("Try again", output())

    def test_the_top_bar_shows_auto_only_in_auto_mode(self):
        with sandbox(), bare_screen() as screen:
            class Wide: rows, columns = 36, 124
            screen._size = lambda: Wide
            bar = "".join(t for _, t in screen._bar_text())
            self.assertNotIn("AUTO", bar)
            self.assertNotIn("before changes", bar)
            security.permissions.PERMISSION_MODE = "auto"
            self.assertIn(">> AUTO", "".join(t for _, t in screen._bar_text()))
            screen.mode = "input"   # the badge says it; the key row has room for the other keys instead
            self.assertNotIn("auto mode", "".join(t for _, t in screen._hint_text()))



class ThemeTests(unittest.TestCase):
    @staticmethod
    def luminance(hex_color):
        channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    def contrast(self, a, b):
        hi, lo = sorted((self.luminance(a), self.luminance(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)

    def test_every_text_color_is_readable_on_both_grounds_and_none_is_harsh(self):
        grounds = (ui.theme.THEME["ground"], ui.theme.THEME["panel"])
        for name, color in ui.theme.THEME.items():
            if name in ("ground", "panel", "line"):
                continue
            for ground in grounds:
                ratio = self.contrast(color, ground)
                self.assertGreaterEqual(ratio, 4.5, f"{name} on {ground}: {ratio:.1f}")   # WCAG AA for body text
                self.assertLessEqual(ratio, 15.5, f"{name} on {ground} is harsher than the theme means to be")
        self.assertGreaterEqual(self.contrast(ui.theme.THEME["text"], ui.theme.THEME["ground"]), 10)
        self.assertLess(self.contrast(ui.theme.THEME["ground"], "#000000"), 1.3)           # off-black, not gray
        self.assertGreater(self.contrast(ui.theme.THEME["panel"], ui.theme.THEME["ground"]), 1.05)

    def test_no_style_depends_on_the_consoles_own_sixteen_colors(self):
        for key, value in ui.theme._FS_STYLE.items():
            if key in ui.widgets._UI_STYLE and key not in ("frame.border", "prompt", "status", "question", "pick.current", "pick.meta",
                                                    "current", "auto", "admin", "flash"):
                continue
            self.assertNotIn("ansi", value, key)

    def test_rich_colors_and_dim_become_exact_theme_colors(self):
        soft = ui.theme._soften_style
        self.assertEqual(soft("ansiyellow bold"), f"{ui.theme.THEME['yellow']} bold")       # PowerShell's "dark yellow" is nearly white
        self.assertEqual(soft("dim"), ui.theme.THEME["dim"])                               # the console ignores "dim"
        self.assertEqual(soft("ansigreen dim"), ui.theme.THEME["dim_green"])
        self.assertEqual(soft("bold"), f"bold {ui.theme.THEME['strong']}")
        self.assertEqual(soft("ansicyan bg:ansiblack bold"), f"{ui.theme.THEME['cyan']} bg:{ui.theme.THEME['panel']} bold")
        self.assertEqual(soft("#ffc1c5 bg:#4a1519"), "#ffc1c5 bg:#4a1519")           # exact colors pass through
        self.assertEqual(soft(""), "")
        self.assertEqual(soft("italic underline"), "italic underline")

    def test_the_version_sits_at_the_bottom_right_in_every_mode(self):
        with sandbox(), bare_screen() as screen:
            class Wide: rows, columns = 36, 124
            class Tiny: rows, columns = 36, 14
            screen._size = lambda: Wide
            for mode, request in (("input", {}), ("busy", {}), ("line", {}), ("menu", {"options": [], "allow_view": True})):
                screen.mode, screen._request = mode, request
                row = "".join(t for _, t in screen._hint_text())
                self.assertTrue(row.endswith(f"v{core.base.VERSION} "), mode)
                self.assertEqual(cell_len(row), 124, mode)        # flush with the right edge, never wrapping
            screen.mode, screen.scroll = "input", 5
            self.assertTrue("".join(t for _, t in screen._hint_text()).endswith(f"v{core.base.VERSION} "))
            screen.scroll, screen._flash = 0, "Auto mode is off while running as Administrator"
            self.assertTrue("".join(t for _, t in screen._hint_text()).endswith(f"v{core.base.VERSION} "))
            screen._flash = ""
            screen._size = lambda: Tiny
            self.assertLessEqual(cell_len("".join(t for _, t in screen._hint_text())), 14)

class SecondLookTests(unittest.TestCase):
    """Defects found by going over 2.0 again after its first real run."""

    def test_wide_characters_never_push_the_bar_or_side_panel_past_their_width(self):
        saved = (list(toolset.plan._TASKS), dict(security.checkpoints._ACTIVITY), security.checkpoints._TURN.get("request", ""))
        try:
            with sandbox(), bare_screen() as screen:
                class Wide: rows, columns = 30, 110
                screen._size = lambda: Wide
                security.checkpoints._TURN["request"] = "横田基地の休暇スケジュールをまとめてください。" * 4
                os.makedirs("横田基地の休暇スケジュール" * 3)
                os.chdir("横田基地の休暇スケジュール" * 3)
                toolset.plan.set_tasks([{"text": "休暇スケジュールを読み込んで要約を作成する" * 2, "status": "in_progress"},
                               {"text": "one two three four five six seven eight nine ten eleven twelve", "status": "pending"}])
                security.checkpoints._ACTIVITY.update(using=["日本語のとても長いファイル名のレポート最終版.docx"], changed=[("/x/" + "長" * 40 + ".docx", False)])
                self.assertLessEqual(cell_len("".join(t for _, t in screen._bar_text())), 110)
                side = side_text(screen)
                self.assertLessEqual(max(cell_len(line) for line in side.splitlines()), tv.SIDE_PANEL_WIDTH)
                self.assertIn("…", side)
        finally:
            toolset.plan.set_tasks(saved[0])
            security.checkpoints._ACTIVITY.update(saved[1])
            security.checkpoints._TURN["request"] = saved[2]

    def test_a_part_that_fails_to_draw_does_not_take_the_view_down(self):
        with sandbox(), bare_screen() as screen:
            saved = os.getcwd
            os.getcwd = lambda: (_ for _ in ()).throw(FileNotFoundError())
            try:
                self.assertIn("a folder that is gone", "".join(t for _, t in screen._bar_text()))
            finally:
                os.getcwd = saved
            for rows, columns in ((5, 20), (3, 10), (1, 1), (40, 300)):
                size = type("S", (), {"rows": rows, "columns": columns})
                screen._size = lambda size=size: size
                for part in (screen._bar_text, screen._hint_text, lambda: side_text(screen)):
                    part()

    def test_open_knows_the_file_in_the_classic_layout_too(self):
        opened = []
        saved = getattr(os, "startfile", None)
        os.startfile = opened.append
        try:
            client = ScriptedClient([call("write_file", json.dumps({"path": "a.txt", "content": "x"}), id="w")], [text("done")])
            with sandbox(client=client, approval=RecordingApproval(default=True)) as (ws, _):
                agent.loop.run_agent_turn([{"role": "system", "content": "s"}, {"role": "user", "content": "go"}])
                security.checkpoints._cmd_open({}, "")
                self.assertEqual(opened, [os.path.join(ws, "a.txt")])
                security.checkpoints._LAST_RESULT.clear()
        finally:
            if saved is None:
                del os.startfile
            else:
                os.startfile = saved

    def test_clear_starts_the_screen_over(self):
        saved = (dict(security.checkpoints._ACTIVITY), security.checkpoints._TURN.get("request", ""))
        try:
            with sandbox():
                security.checkpoints._TURN["request"] = "old task"
                security.checkpoints._ACTIVITY.update(using=["a.pdf"], changed=[("/x/b.docx", False)])
                ui.commands._cmd_new({"messages": []}, "")
                self.assertEqual((security.checkpoints._TURN["request"], security.checkpoints._ACTIVITY), ("", {"using": [], "changed": []}))
        finally:
            security.checkpoints._ACTIVITY.update(saved[0])
            security.checkpoints._TURN["request"] = saved[1]

    def test_only_slash_commands_are_commands(self):
        saved_init, saved_model, saved_name = service.client._init_client, core.models.MODEL, agent.sessions.AUTOSAVE_NAME
        service.client._init_client = lambda: None
        try:
            client = ScriptedClient(*[[text(f"reply {n}")] for n in range(6)])
            with sandbox(client=client, approval=RecordingApproval()):
                with typed("exit", "quit", "cls", "clear", "exit interview questions please", "help", "/cls", "/quit"):
                    cli.main()
                shown = output()
            self.assertEqual(len(client.requests), 6)                # every bare word went to the model as a message
            self.assertIn("reply 5", shown)
            self.assertIn("New conversation", shown)                 # /cls
            self.assertEqual(shown.count("Goodbye"), 1)              # only /quit left
        finally:
            service.client._init_client, core.models.MODEL, agent.sessions.AUTOSAVE_NAME = saved_init, saved_model, saved_name
        self.assertTrue(all(key.startswith("/") for key in list(ui.tips.COMMANDS) + list(ui.tips._COMMAND_ALIASES)))


if __name__ == "__main__":
    unittest.main()


CTRL_V = "\x16"


class PolishTests(unittest.TestCase):
    """From the first afternoon on a real desk: a long question ran under the side panel, and Ctrl+V did nothing."""

    def setUp(self):
        self.saved = toolset.desktop._clipboard_text_raw, agent.sessions.list_saved_sessions

    def tearDown(self):
        toolset.desktop._clipboard_text_raw, agent.sessions.list_saved_sessions = self.saved

    def rows(self, parts):
        return "".join(t for _, t, *_ in parts).split("\n")   # a choice also carries its click handler

    def test_paste_says_why_when_there_is_nothing_to_paste_and_caps_a_huge_one(self):
        with sandbox():
            buf = Typed()
            for clip, word in ((None, "Could not read"), ("", "no text"), (" \r\n ", "no text")):
                toolset.desktop._clipboard_text_raw = lambda c=clip: c
                self.assertIn(word, tv._paste_clipboard(buf))
                self.assertEqual(buf.text, "")
            def broken():
                raise OSError("clipboard busy")
            toolset.desktop._clipboard_text_raw = broken
            self.assertIn("Could not read", tv._paste_clipboard(buf))
            toolset.desktop._clipboard_text_raw = lambda: "x" * (tv.MAX_PASTE_CHARS + 5)
            self.assertIn("first 100,000", tv._paste_clipboard(buf))
            self.assertEqual(len(buf.text), tv.MAX_PASTE_CHARS)
            line = Typed()
            toolset.desktop._clipboard_text_raw = lambda: "C:\\Users\\cole\\a file.docx\r\n"
            self.assertEqual(tv._paste_clipboard(line, one_line=True), "")
            self.assertEqual(line.text, "C:\\Users\\cole\\a file.docx")

    def test_ctrl_v_in_a_typed_answer_stays_on_one_line(self):
        answers = []

        def session():
            answers.append(ui.widgets._ask_line("Folder: "))

        def script(pipe, screen):
            mode(screen, "line")
            pipe.send_text(CTRL_V)
            wait_for(lambda: screen.line.value)
            pipe.send_text(ENTER)

        with sandbox():
            toolset.desktop._clipboard_text_raw = lambda: "C:\\Reports\r\nQ4"
            fullscreen(session, script)
        self.assertEqual(answers, ["C:\\Reports Q4"])

    def test_recent_work_never_wraps_under_its_own_row(self):
        with sandbox():
            agent.sessions.list_saved_sessions = lambda: [{"name": "auto_1", "updated_at": "2026-11-30 12:58:00",
                                                "title": "Please view the filepath on my clipboard. " * 5}]
            for width in (60, 96, 140):
                core.term.console.width = width
                before = len(output())
                ui.startscreen._print_start_screen()
                rows = [r for r in output()[before:].splitlines() if "filepath" in r or "clipboard" in r]
                self.assertEqual(len(rows), 1, rows)
                self.assertLessEqual(cell_len(rows[0]), width)
                self.assertIn("/resume goes back to", rows[0])   # a narrow window cuts the end, never the command
                self.assertTrue(rows[0].rstrip().endswith("…" if width < 140 else ")"))


WHEEL_UP, WHEEL_DOWN = "\x1b[<64;5;5M", "\x1b[<65;5;5M"   # SGR mouse reports: one notch, over the conversation
CTRL_UP, CTRL_DOWN, CTRL_HOME, CTRL_END = "\x1b[1;5A", "\x1b[1;5B", "\x1b[1;5H", "\x1b[1;5F"
UP, HOME, END = "\x1b[A", "\x1b[H", "\x1b[F"


def hint(screen) -> str:
    return "".join(t for _, t, *_ in screen._hint_text())


class ScrollingTests(unittest.TestCase):
    """The conversation scrolls with the mouse wheel and by the line, not only a page at a time with PgUp/PgDn."""

    def setUp(self):
        self.saved = toolset.desktop._set_clipboard_text

    def tearDown(self):
        toolset.desktop._set_clipboard_text = self.saved

    def test_the_scrolled_back_row_fits_any_width_and_keeps_the_version(self):
        with sandbox(), bare_screen() as screen:
            screen.scroll = 5
            for columns in (140, 70, 30, 14):
                for name in ("input", "busy", "menu", "line"):
                    screen._size = lambda c=columns: NS(rows=40, columns=c)
                    screen.mode, screen._request = name, {"options": []}
                    row = hint(screen)
                    self.assertLessEqual(cell_len(row), columns, (columns, name, row))
                    self.assertTrue(row.startswith(" Scrolled back."[:columns - 1].rstrip()) or columns < 20, row)
                    if columns >= 70:
                        self.assertTrue(row.endswith(f"v{core.base.VERSION} "), row)
                        self.assertIn("newest", row)

    def test_copy_puts_the_last_reply_or_the_whole_conversation_on_the_clipboard(self):
        copied = []
        toolset.desktop._set_clipboard_text = lambda t: copied.append(t)
        messages = [{"role": "user", "content": "Draft it"},
                    {"role": "assistant", "content": "First draft."},
                    {"role": "assistant", "content": None, "tool_calls": [{"id": "1"}]},
                    {"role": "tool", "content": "tool output"},
                    {"role": "assistant", "content": [{"type": "text", "text": "Final memo."}]}]
        with sandbox():
            ui.commands._cmd_copy({"messages": messages}, "")
            ui.commands._cmd_copy({"messages": messages}, "all")
            ui.commands._cmd_copy({"messages": []}, "")
            ui.commands._cmd_copy({"messages": messages}, "everything")
            toolset.desktop._set_clipboard_text = lambda t: "Could not open Windows clipboard."
            ui.commands._cmd_copy({"messages": messages}, "")
            said = output()
        self.assertEqual(copied, ["Final memo.", "Draft it\n\nFirst draft.\n\nFinal memo."])
        self.assertIn("Copied the last reply", said)
        self.assertIn("nothing to copy", said)
        self.assertIn("/copy all", said)
        self.assertIn("Could not copy the last reply", said)
        self.assertIn("/copy", ui.tips.COMMANDS)

    def test_quick_edit_is_off_while_the_view_runs_and_the_old_mode_comes_back(self):
        saved = ui.view._console_input_mode, ui.view._set_console_input_mode
        modes = []
        ui.view._console_input_mode = lambda: 0x01F7          # Quick Edit (0x40) on, as the classic console ships
        ui.view._set_console_input_mode = modes.append
        try:
            class Stub(tv._TextualView):
                def run(self, work):
                    pass

            with sandbox(), mock.patch.object(ui.view, "_view_class", lambda: Stub):
                ui.view._run_fullscreen(lambda: None)
                with open(core.env.CONFIG_PATH, "w") as f:
                    json.dump({"mouse": False}, f)
                ui.view._run_fullscreen(lambda: None)
        finally:
            ui.view._console_input_mode, ui.view._set_console_input_mode = saved
        self.assertEqual(modes, [(0x01F7 | 0x80) & ~0x40, 0x01F7])   # and nothing at all with the mouse off

class PlainSymbolTests(unittest.TestCase):
    """In a classic console window whose font is not Eustace Mono, the view draws with characters every console
    font has, so box corners meet their sides (2.4.1)."""

    @staticmethod
    def other_font(lacking=True):
        ui.status._console_lacks_star_font = lambda: lacking
        ui.status._refresh_star()

    def test_only_a_classic_window_in_another_font_gets_the_stand_ins(self):
        lacks = PlainSymbolTests.real_check
        with sandbox():
            for face, hosted, star, expected in (("Consolas", False, "auto", True), ("Courier New", False, "auto", True),
                                                 ("Eustace Mono", False, "auto", False), ("Consolas", True, "auto", False),
                                                 ("Consolas", False, "on", False), ("Consolas", False, "off", True)):
                ui.star._console_font_face, ui.star._console_is_hosted = (lambda face=face: face), (lambda hosted=hosted: hosted)
                core.config._update_config(star=star)
                self.assertEqual(lacks(), expected, (face, hosted, star))

    def test_every_stand_in_is_in_the_dos_character_set_and_no_original_is(self):
        for original, stand_in in ui.star._PLAIN_SYMBOLS.items():
            stand_in.encode("cp437")   # raises if a console font might not have it
            with self.assertRaises(UnicodeEncodeError, msg=chr(original)):
                chr(original).encode("cp437")

    def test_panels_in_the_conversation_get_square_corners(self):
        from rich.panel import Panel
        with sandbox(), bare_screen() as screen:
            self.other_font()
            screen.console.print(Panel("the plan", box=box.ROUNDED))
            screen.console.print("  ✓ Approved")
            shown = screen.plain_text()
            self.assertIn("┌", shown)
            self.assertIn("┘", shown)
            self.assertIn("√ Approved", shown)
            for missing in "╭╮╰╯✓":
                self.assertNotIn(missing, shown)

    def test_the_side_panel_uses_them_too(self):
        with sandbox(), bare_screen() as screen:
            self.other_font()
            class Wide: rows, columns = 36, 124
            screen._size = lambda: Wide
            toolset.plan.set_tasks([{"text": "Read the emails", "status": "done"}, {"text": "Write the briefing", "status": "in_progress"}])
            try:
                side = ui.status._sym(side_text(screen))
            finally:
                toolset.plan.set_tasks([])
            self.assertIn("√ Read the emails", side)
            self.assertIn("> Write the briefing", side)
            for missing in "✓❯━":
                self.assertNotIn(missing, side)

    def test_in_the_star_font_nothing_is_replaced(self):
        from rich.panel import Panel
        with sandbox(), bare_screen() as screen:
            self.other_font(False)
            screen.console.print(Panel("the plan", box=box.ROUNDED))
            self.assertIn("╭", screen.plain_text())

    def test_the_start_screen_already_knows_the_font(self):
        body = program_source()
        body = body[body.index("def main():"):]
        self.assertLess(body.index("_adopt_star_font()"), body.index("_refresh_star()"))
        self.assertLess(body.index("_refresh_star()"), body.index("_run_fullscreen(_session)"))

    def test_without_the_star_the_working_mark_is_one_dot_that_stays_put(self):
        with sandbox(), bare_screen() as screen:
            screen.status = "Thinking..."
            marks, styles = set(), set()
            for frame in range(40):
                screen.frame = frame
                (style, mark), (_, words) = screen._status_text()
                marks.add(mark)
                styles.add(style)
                self.assertEqual(words, "Thinking...")
            self.assertEqual(marks, {"  · "})        # it used to swap between a dot and a colon
            self.assertEqual(len(styles), 2)         # it brightens and fades instead


PlainSymbolTests.real_check = staticmethod(ui.status._console_lacks_star_font)   # the harness replaces it in a sandbox
