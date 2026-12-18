"""The full-screen view (2.0), the API key indicator, and the endpoint setting."""
from unittest import mock
import json
import os
import re
import threading
import time
import unittest

from _harness import cli, ScriptedClient, RecordingApproval, sandbox, text, call, typed, output, program_source, program_files, MODULES
from rich import box
from rich.cells import cell_len
from eustace import agent, core, program, security, service, toolset, ui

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


def fullscreen(session, script):
    """Runs session() in the full-screen view against a pipe. script(pipe, screen) runs on its own thread and
    types the keys; a watchdog closes the view if a test's keys never finish it. Returns the conversation text."""
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    saved_io, saved_enabled = dict(ui.widgets._UI_IO), ui.widgets._ui_enabled
    result = {}
    with create_pipe_input() as pipe:
        ui.widgets._UI_IO.update(input=pipe, output=DummyOutput())
        ui.widgets._ui_enabled = lambda: True
        failures = []

        def driver():
            try:
                wait_for(lambda: ui.view.SCREEN is not None)
                result["screen"] = ui.view.SCREEN
                script(pipe, ui.view.SCREEN)
            except BaseException as e:
                failures.append(e)
                if ui.view.SCREEN is not None:
                    ui.view.SCREEN.close()

        thread = threading.Thread(target=driver, daemon=True)
        watchdog = threading.Timer(15.0, lambda: ui.view.SCREEN is not None and ui.view.SCREEN.close())
        watchdog.daemon = True
        thread.start()
        watchdog.start()
        try:
            ui.view._run_fullscreen(session)
        finally:
            watchdog.cancel()
            thread.join(5)
            ui.widgets._UI_IO.clear()
            ui.widgets._UI_IO.update(saved_io)
            ui.widgets._ui_enabled = saved_enabled
        if failures:
            raise failures[0]
    return result["screen"].transcript.plain_text(), result["screen"]


def bare_screen():
    """A view that is built but not run, for looking at what its parts would draw."""
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    import contextlib

    @contextlib.contextmanager
    def make():
        saved = dict(ui.widgets._UI_IO)
        with create_pipe_input() as pipe:
            ui.widgets._UI_IO.update(input=pipe, output=DummyOutput())
            try:
                yield ui.screen._Screen()
            finally:
                ui.widgets._UI_IO.clear()
                ui.widgets._UI_IO.update(saved)
    return make()


def mode(screen, name):
    wait_for(lambda: screen.mode == name)


class FullScreenSessionTests(unittest.TestCase):
    def setUp(self):
        self.saved = (service.client._init_client, core.models.MODEL, agent.sessions.AUTOSAVE_NAME, security.checkpoints._TURN["id"], security.checkpoints._TURN.get("request", ""))
        service.client._init_client = lambda: None

    def tearDown(self):
        service.client._init_client, core.models.MODEL, agent.sessions.AUTOSAVE_NAME, security.checkpoints._TURN["id"], security.checkpoints._TURN["request"] = self.saved
        toolset.plan.set_tasks([])

    def test_a_view_shown_only_because_textual_did_not_load_says_so_on_its_first_lines(self):
        def script(pipe, screen):
            mode(screen, "input")
            said = screen.transcript.plain_text()
            self.assertIn("This is Eustace's older screen: the current one could not start on this PC.", said)
            self.assertIn("Why: ImportError: No module named 'textual'", said)
            self.assertIn("What do you need done?", said)            # with the start screen, not in its place
            pipe.send_text("/exit" + ENTER)

        with sandbox(client=ScriptedClient([]), approval=RecordingApproval()), \
                mock.patch.dict(ui.view._TEXTUAL, {"failed": "ImportError: No module named 'textual'", "told": False}):
            fullscreen(program.main._session, script)
            self.assertTrue(ui.view._TEXTUAL["told"])

    def test_a_whole_sitting_start_screen_request_reply_and_exit(self):
        def script(pipe, screen):
            mode(screen, "input")
            self.assertIn("What do you need done?", screen.transcript.plain_text())
            pipe.send_text("hello there" + ENTER)
            wait_for(lambda: "Hi." in screen.transcript.plain_text())
            mode(screen, "input")
            pipe.send_text("/exit" + ENTER)

        with sandbox(client=ScriptedClient([text("Hi.")]), approval=RecordingApproval()):
            shown, screen = fullscreen(program.main._session, script)
            self.assertIsNone(ui.view.SCREEN)                      # the classic console is back afterwards
            self.assertNotIn("hello there", output())
        self.assertIn(" ▌ hello there", shown)                # the user's message is the marked one
        self.assertNotIn("You\n", shown)
        self.assertNotIn("  Eustace\n", shown)                # the reply has no label
        self.assertIn("\n  Hi.", shown)
        self.assertNotIn("╭", shown.split("hello there")[1])  # and no box
        self.assertIn("Goodbye", shown)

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

    def test_tool_approval_menu_and_details_toggle(self):
        client = ScriptedClient([call("write_file", json.dumps({"path": "a.txt", "content": "x"}), id="w")], [text("Saved.")])

        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("make a file" + ENTER)
            mode(screen, "menu")
            self.assertEqual(screen._request["question"], "Do you want to proceed?")
            pipe.send_text(ENTER)                       # nothing is highlighted yet: Enter alone must not approve
            time.sleep(0.15)
            self.assertEqual(screen.mode, "menu")
            pipe.send_text("1")
            wait_for(lambda: screen._request.get("index") == 0)
            pipe.send_text(ENTER)
            wait_for(lambda: "Saved." in screen.transcript.plain_text())
            mode(screen, "input")
            hidden = "\n".join("".join(t for _, t in row) for row in screen.transcript.visible(False))
            self.assertNotIn('write_file {"path"', hidden)
            pipe.send_text(CTRL_O)
            wait_for(lambda: screen.details)
            shown = "\n".join("".join(t for _, t in row) for row in screen.transcript.visible(True))
            self.assertIn('write_file {"path": "a.txt"', shown)
            pipe.send_text(CTRL_D)

        with sandbox(client=client) as (ws, _):
            fullscreen(program.main._session, script)
            self.assertTrue(os.path.exists(os.path.join(ws, "a.txt")))

    def test_escape_denies_a_menu_and_stops_a_reply(self):
        gate = threading.Event()

        class SlowClient(ScriptedClient):
            def _create(self, **kwargs):
                first = not self.requests
                stream = super()._create(**kwargs)
                if first:
                    def slow():
                        gate.wait(5)   # the reply is "on its way" until the test has pressed Esc
                        time.sleep(0.3)
                        yield from stream
                    return slow()
                return stream

        client = SlowClient([text("never shown")], [call("write_file", json.dumps({"path": "b.txt", "content": "x"}), id="w")],
                            [text("Okay, not saved.")])

        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("long one" + ENTER)
            wait_for(lambda: screen.status is not None)
            pipe.send_text(ESC)
            gate.set()
            wait_for(lambda: "Stopped by user" in screen.transcript.plain_text())
            mode(screen, "input")
            pipe.send_text("save b" + ENTER)
            mode(screen, "menu")
            pipe.send_text(ESC)
            wait_for(lambda: "Okay, not saved." in screen.transcript.plain_text())
            mode(screen, "input")
            pipe.send_text(CTRL_D)

        with sandbox(client=client) as (ws, _):
            shown, _screen = fullscreen(program.main._session, script)
            self.assertFalse(os.path.exists(os.path.join(ws, "b.txt")))
        self.assertNotIn("never shown", shown)

    def test_typed_questions_and_free_text_use_the_docked_line(self):
        answers = {}

        def session():
            core.term.console.print("  Trust this? (y/N): ", end="")
            answers["typed"] = ui.view._typed()
            answers["line"] = ui.widgets._ask_line("What instead? ")
            answers["menu"] = ui.widgets._ask_menu("Pick", [("a", "First"), ("b", "Second")])
            answers["ask"] = toolset.web.ask_user("Who is it for?", ["Just me", "My supervisor"])

        def script(pipe, screen):
            mode(screen, "line")
            self.assertIn("Trust this? (y/N):", screen.transcript.plain_text())   # shown before its newline arrives
            pipe.send_text("y" + ENTER)
            wait_for(lambda: screen.mode == "line" and screen._request.get("prompt") == "What instead? ")
            pipe.send_text("use the template" + ENTER)
            mode(screen, "menu")
            pipe.send_text(DOWN + DOWN)
            wait_for(lambda: screen._request.get("index") == 1)
            pipe.send_text(ENTER)
            wait_for(lambda: screen.mode == "menu" and screen._request["question"] == "Who is it for?")
            pipe.send_text("2")
            wait_for(lambda: screen._request.get("index") == 1)
            pipe.send_text(ENTER)

        with sandbox():
            fullscreen(session, script)
        self.assertEqual(answers, {"typed": "y", "line": "use the template", "menu": "b",
                                   "ask": "The user answered: My supervisor"})

    def test_ctrl_c_clears_the_box_then_interrupts_and_shift_tab_switches_mode(self):
        seen = {}

        def session():
            try:
                ui.commands._read_user_input([])
            except KeyboardInterrupt:
                seen["interrupted"] = True
            seen["mode"] = security.permissions.PERMISSION_MODE
            seen["text"] = ui.commands._read_user_input([])

        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("half a thought")
            wait_for(lambda: screen.input_buf.text == "half a thought")
            pipe.send_text(CTRL_C)
            wait_for(lambda: screen.input_buf.text == "")
            pipe.send_text(SHIFT_TAB)
            wait_for(lambda: security.permissions.PERMISSION_MODE == "auto")
            self.assertIn("AUTO", "".join(t for _, t in screen._bar_text()))
            pipe.send_text(CTRL_C)
            wait_for(lambda: seen.get("interrupted"))
            mode(screen, "input")
            pipe.send_text("line one\\" + ENTER + "line two" + ENTER)

        with sandbox():
            fullscreen(session, script)
        self.assertEqual(seen, {"interrupted": True, "mode": "auto", "text": "line one\nline two"})

    def test_scrolling_back_and_the_newest_line_stays_in_view(self):
        def session():
            for n in range(200):
                core.term.console.print(f"line {n}")
            ui.commands._read_user_input([])

        def script(pipe, screen):
            mode(screen, "input")
            time.sleep(0.2)
            body = "".join(t for _, t in screen._body_text())
            self.assertTrue(body.rstrip().endswith("line 199"))
            pipe.send_text(PAGE_UP + PAGE_UP)
            wait_for(lambda: screen.scroll > 0)
            self.assertNotIn("line 199", "".join(t for _, t in screen._body_text()))
            self.assertIn("Scrolled back", "".join(t for _, t in screen._hint_text()))
            pipe.send_text(PAGE_DOWN + PAGE_DOWN + PAGE_DOWN)
            wait_for(lambda: screen.scroll == 0)
            pipe.send_text("x" + ENTER)

        with sandbox():
            fullscreen(session, script)

    def test_a_failure_in_the_session_closes_the_view_and_surfaces(self):
        def session():
            raise RuntimeError("boom")

        with sandbox():
            with self.assertRaisesRegex(RuntimeError, "boom"):
                fullscreen(session, lambda pipe, screen: None)
            self.assertIsNone(ui.view.SCREEN)

    def test_the_transcript_keeps_colors_caps_its_length_and_tags_details(self):
        with sandbox(), bare_screen() as screen:
            screen.console.print("[bold red]alert[/bold red] plain")
            styles = [style for style, _ in screen.transcript.lines[-1][1]]
            self.assertTrue(any("bold" in s for s in styles))
            saved, ui.view.SCREEN = ui.view.SCREEN, screen
            saved_console, core.term.console = core.term.console, screen.console
            try:
                ui.view._detail("secret detail")
            finally:
                ui.view.SCREEN, core.term.console = saved, saved_console
            self.assertEqual(screen.transcript.lines[-1][0], "detail")
            for n in range(ui.screen.MAX_TRANSCRIPT_LINES + 50):
                screen.transcript.write(f"{n}\n")
            self.assertEqual(len(screen.transcript.lines), ui.screen.MAX_TRANSCRIPT_LINES)

    def test_a_narrow_window_keeps_the_key_indicator(self):
        with sandbox(), bare_screen() as screen:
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

        with sandbox(client=Rejecting()):
            agent.loop.run_agent_turn([{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}])
            self.assertEqual(service.keystatus.API_STATUS["state"], "locked")
            self.assertIn("unlock", output())
            self.assertIn("/key", output())

    def test_a_reply_arriving_clears_a_stale_warning(self):
        with sandbox(client=ScriptedClient([text("Hi.")])):
            service.keystatus.API_STATUS.update(state="locked")
            agent.loop.run_agent_turn([{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}])
            self.assertEqual(service.keystatus.API_STATUS["state"], "ok")

    def test_key_command(self):
        with sandbox(client=self.Probe(models=Err(403), chat=Err(403))):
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
        for path in program_files() + [os.path.join(here, "..", name) for name in ("setup.ps1", "system_prompt.md", "pyproject.toml")]:
            with open(path, encoding="utf-8") as f:
                self.assertIsNone(re.search(r"https?://[\w.-]*genai\.mil", f.read(), re.I), path)

    def test_the_service_is_named_from_its_address(self):
        self.assertEqual(core.backend._backend_name("https://api.anything.genai.mil/v1"), "GenAI.mil")
        self.assertEqual(core.backend._backend_name("https://genai.mil/v1"), "GenAI.mil")
        self.assertEqual(core.backend._backend_name("https://notgenai.mil/v1"), "notgenai.mil")
        self.assertEqual(core.backend._backend_name("http://localhost:11434/v1"), "localhost")
        self.assertEqual(core.backend._backend_name(""), "the AI service")

    def test_the_first_run_asks_for_the_address_and_saves_it_beside_the_key(self):
        with sandbox() as (_, home):
            core.env.global_env_path = os.path.join(home, ".env")
            core.backend.BACKEND_BASE_URL, core.backend.API_URL_WARNING = "", ""
            answers = ["", "http://example.mil/v1", " https://svc.genai.mil/v1 "]
            core.term.console.input = lambda prompt="", **kw: answers.pop(0)
            self.assertEqual(core.key.ensure_api_url(), "https://svc.genai.mil/v1")
            self.assertEqual((core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME), ("https://svc.genai.mil/v1", "GenAI.mil"))
            with open(core.env.global_env_path, encoding="utf-8") as f:
                self.assertIn("EUSTACE_API_URL=https://svc.genai.mil/v1", f.read())
            said = " ".join(output().split())
            self.assertIn("needs the address of your AI service", said)
            self.assertIn("That was empty", said)
            self.assertIn("is not a usable address", said)
            core.term.console.input = lambda prompt="", **kw: self.fail("asked again with an address already set")
            self.assertEqual(core.key.ensure_api_url(), "https://svc.genai.mil/v1")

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
        return "".join(t for _, t in screen._side_text())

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
            self.assertEqual(screen._side_text(), [])
            self.assertEqual(screen.body_size()[0], 123)               # the conversation has the whole width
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
            self.assertTrue(all(cell_len(line) <= ui.screen.SIDE_PANEL_WIDTH for line in shown.splitlines()))
            self.assertEqual(screen.body_size()[0], 124 - ui.screen.SIDE_PANEL_WIDTH - 2)   # Rich draws beside it, not under
            screen.side = False                                                       # Ctrl+B
            self.assertFalse(screen.side_shown())
            screen.side = True
            screen._size = lambda: Narrow
            self.assertFalse(screen.side_shown())
            self.assertEqual(screen.body_size()[0], 89)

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
            shown = screen.transcript.plain_text()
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
            self.assertTrue(all(cell_len(line) <= ui.screen.SIDE_PANEL_WIDTH for line in shown.splitlines()))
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
                self.assertTrue(all(cell_len(line) <= ui.screen.SIDE_PANEL_WIDTH for line in shown.splitlines()))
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
            self.assertGreaterEqual(shown.split("YOUR LIST")[1].count("\n"), ui.screen.SIDE_TODO_MIN_ROWS - 1)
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
                shown = screen.transcript.plain_text()
                self.assertIn("✓ Your list · Added: 2 items", shown)
                self.assertEqual("2 Book travel" in shown, not panel)
                self.assertEqual("Your list · 2 to do" in shown, not panel)


class PlainCardTests(unittest.TestCase):
    """Approval and result cards in the full-screen view."""

    def card(self, ws, context, title, detail="", diff=""):
        from prompt_toolkit.input import create_pipe_input
        with bare_screen() as screen:
            saved, saved_console = ui.view.SCREEN, core.term.console
            ui.view.SCREEN, core.term.console = screen, screen.console
            handler = security.paths.CLIApprovalHandler()
            handler.context = context
            try:
                cut = handler._plain_card(title, detail, diff)
            finally:
                ui.view.SCREEN, core.term.console = saved, saved_console
            return screen.transcript.plain_text(), cut, "\n".join("".join(t for _, t in row) for row in screen.transcript.visible(False))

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
                    shown = screen.transcript.plain_text()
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
                    self.assertIn("only opens documents", screen.transcript.plain_text())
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

    def test_the_slash_list_descriptions_have_no_background_of_their_own(self):
        from prompt_toolkit.styles import Style, merge_styles, default_ui_style
        style = merge_styles([default_ui_style(), Style.from_dict(ui.screen._FS_STYLE)])
        meta = style.get_attrs_for_style_str("class:pick.meta")
        self.assertFalse(meta.bgcolor)                          # "menu.meta" inherited gray from prompt_toolkit's own menus
        self.assertTrue(meta.color)
        self.assertTrue(style.get_attrs_for_style_str("class:pick.current").bgcolor)
        self.assertFalse(any(key.startswith("menu") for key in ui.widgets._UI_STYLE))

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
        grounds = (ui.screen.THEME["ground"], ui.screen.THEME["panel"])
        for name, color in ui.screen.THEME.items():
            if name in ("ground", "panel", "line"):
                continue
            for ground in grounds:
                ratio = self.contrast(color, ground)
                self.assertGreaterEqual(ratio, 4.5, f"{name} on {ground}: {ratio:.1f}")   # WCAG AA for body text
                self.assertLessEqual(ratio, 15.5, f"{name} on {ground} is harsher than the theme means to be")
        self.assertGreaterEqual(self.contrast(ui.screen.THEME["text"], ui.screen.THEME["ground"]), 10)
        self.assertLess(self.contrast(ui.screen.THEME["ground"], "#000000"), 1.3)           # off-black, not gray
        self.assertGreater(self.contrast(ui.screen.THEME["panel"], ui.screen.THEME["ground"]), 1.05)

    def test_no_style_depends_on_the_consoles_own_sixteen_colors(self):
        for key, value in ui.screen._FS_STYLE.items():
            if key in ui.widgets._UI_STYLE and key not in ("frame.border", "prompt", "status", "question", "pick.current", "pick.meta",
                                                    "current", "auto", "admin", "flash"):
                continue
            self.assertNotIn("ansi", value, key)

    def test_rich_colors_and_dim_become_exact_theme_colors(self):
        soft = ui.screen._soften_style
        self.assertEqual(soft("ansiyellow bold"), f"{ui.screen.THEME['yellow']} bold")       # PowerShell's "dark yellow" is nearly white
        self.assertEqual(soft("dim"), ui.screen.THEME["dim"])                               # the console ignores "dim"
        self.assertEqual(soft("ansigreen dim"), ui.screen.THEME["dim_green"])
        self.assertEqual(soft("bold"), f"bold {ui.screen.THEME['strong']}")
        self.assertEqual(soft("ansicyan bg:ansiblack bold"), f"{ui.screen.THEME['cyan']} bg:{ui.screen.THEME['panel']} bold")
        self.assertEqual(soft("#ffc1c5 bg:#4a1519"), "#ffc1c5 bg:#4a1519")           # exact colors pass through
        self.assertEqual(soft(""), "")
        self.assertEqual(soft("italic underline"), "italic underline")
        with sandbox(), bare_screen() as screen:
            screen.console.print("[dim]quiet[/dim] [bold yellow]loud[/bold yellow]")
            styles = " ".join(style for style, _ in screen.transcript.lines[-1][1])
        self.assertNotIn("ansi", styles)
        self.assertNotIn("dim", styles)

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

    def test_the_theme_setting(self):
        with sandbox():
            self.assertEqual(ui.screen.get_theme(), "soft")
            core.config._update_config(theme="Console")
            self.assertEqual(ui.screen.get_theme(), "console")
            with bare_screen() as screen:                      # builds without painting its own ground
                self.assertTrue(screen.app is not None)
            core.config._update_config(theme=7)
            self.assertEqual(ui.screen.get_theme(), "soft")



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
                side = "".join(t for _, t in screen._side_text())
                self.assertLessEqual(max(cell_len(line) for line in side.splitlines()), ui.screen.SIDE_PANEL_WIDTH)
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
                for part in (screen._bar_text, screen._hint_text, screen._body_text, screen._side_text, screen._menu_text):
                    part()
            screen._side_text = lambda: 1 / 0
            screen._build()                                          # the layout wraps each part when it is built
            from prompt_toolkit.layout.containers import Window
            from prompt_toolkit.layout import walk
            drawn = []
            for window in walk(screen.app.layout.container):
                control = getattr(window, "content", None)
                text_fn = getattr(control, "text", None)
                if callable(text_fn):
                    drawn.append("".join(t for _, t, *_ in text_fn()))
            self.assertTrue(any("could not be drawn: ZeroDivisionError" in d for d in drawn))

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

    def test_a_long_question_wraps_beside_the_side_panel_and_loses_nothing(self):
        from prompt_toolkit.data_structures import Size
        question = "Got it. " + "Does your office have a Word template for it, or should we use the standard layout? " * 3
        options = [("a", "Yes, I'll point you to the template"), ("b", "No, " + "use the standard Tongue and Quill layout " * 4)]
        with sandbox(), bare_screen() as screen:
            screen.started = True
            for columns, panel in ((140, True), (80, False), (30, False)):
                screen._size = lambda c=columns: Size(rows=40, columns=c)
                screen._request = {"question": question, "options": options, "index": 1}
                self.assertEqual(screen.side_shown(), panel)
                room = columns - (ui.screen.SIDE_PANEL_WIDTH + 1 if panel else 0)
                rows = self.rows(screen._menu_text())
                self.assertTrue(all(cell_len(r) <= room for r in rows), (columns, rows))
                said = " ".join(" ".join(rows).split())
                self.assertIn(" ".join(question.split()), said)
                self.assertIn("use the standard Tongue and Quill layout " * 3, said)
                self.assertEqual(sum("❯" in r for r in rows), 1)   # the mark sits on the choice's first row only

    def test_the_side_panel_stands_beside_the_question_and_the_input_box(self):
        from prompt_toolkit.layout.containers import VSplit, HSplit
        with sandbox(), bare_screen() as screen:
            root = screen.app.layout.container
            columns = [c for c in root.children if isinstance(c, VSplit)]
            self.assertEqual(len(columns), 1)
            left = columns[0].children[0]
            self.assertIsInstance(left, HSplit)
            inside = list(cli_walk(left))
            self.assertIn(screen.body, inside)
            self.assertIn(screen.editor, inside)
            self.assertIn(screen.line, inside)
            self.assertNotIn(screen.editor, [w for c in root.children if c is not columns[0] for w in cli_walk(c)])

    def test_ctrl_v_pastes_the_clipboard_into_the_box_without_sending(self):
        sent = []
        client = ScriptedClient([text("Read it.")])

        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("Summarize: ")
            pipe.send_text(CTRL_V)
            wait_for(lambda: "line two" in screen.input_buf.text)
            sent.append(screen.input_buf.text)
            self.assertEqual(client.requests, [])       # pasting is not sending
            pipe.send_text(ENTER)
            wait_for(lambda: "Read it." in screen.transcript.plain_text())
            mode(screen, "input")
            pipe.send_text("/exit" + ENTER)

        with sandbox(client=client):
            toolset.desktop._clipboard_text_raw = lambda: "line one\r\nline two\x1b[31m\x00\ttabbed"
            fullscreen(program.main._session, script)
        self.assertEqual(sent, ["Summarize: line one\nline two[31m\ttabbed"])
        self.assertIn("line two[31m", json.dumps(client.requests[0]["messages"]))

    def test_paste_says_why_when_there_is_nothing_to_paste_and_caps_a_huge_one(self):
        from prompt_toolkit.buffer import Buffer
        with sandbox():
            buf = Buffer(multiline=True)
            for clip, word in ((None, "Could not read"), ("", "no text"), (" \r\n ", "no text")):
                toolset.desktop._clipboard_text_raw = lambda c=clip: c
                self.assertIn(word, ui.screen._paste_clipboard(buf))
                self.assertEqual(buf.text, "")
            def broken():
                raise OSError("clipboard busy")
            toolset.desktop._clipboard_text_raw = broken
            self.assertIn("Could not read", ui.screen._paste_clipboard(buf))
            toolset.desktop._clipboard_text_raw = lambda: "x" * (ui.screen.MAX_PASTE_CHARS + 5)
            self.assertIn("first 100,000", ui.screen._paste_clipboard(buf))
            self.assertEqual(len(buf.text), ui.screen.MAX_PASTE_CHARS)
            line = Buffer(multiline=False)
            toolset.desktop._clipboard_text_raw = lambda: "C:\\Users\\cole\\a file.docx\r\n"
            self.assertEqual(ui.screen._paste_clipboard(line, one_line=True), "")
            self.assertEqual(line.text, "C:\\Users\\cole\\a file.docx")

    def test_ctrl_v_in_a_typed_answer_stays_on_one_line(self):
        answers = []

        def session():
            answers.append(ui.widgets._ask_line("Folder: "))

        def script(pipe, screen):
            mode(screen, "line")
            pipe.send_text(CTRL_V)
            wait_for(lambda: screen.line_buf.text)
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


def cli_walk(container):
    from prompt_toolkit.layout import walk
    return walk(container)


class ReflowTests(unittest.TestCase):
    """The conversation is drawn again when its width changes, so nothing is cut off by the side panel and
    nothing stays wrapped for a window size that is gone."""

    LONG = "The quarterly report covers travel, training, and equipment, and it runs long enough to wrap twice. " * 2

    def say(self, screen):
        from rich.markdown import Markdown
        from rich.padding import Padding
        from rich.panel import Panel
        from rich.table import Table
        c = screen.console
        c.print(f"  [bold]{self.LONG}[/bold]")
        c.print(Padding(Markdown(f"# Heading\n\n{self.LONG}\n\n- one\n- {self.LONG}\n\n```\ncode stays as it is\n```"), (0, 0, 0, 2)))
        c.print(Panel(self.LONG, title="Save this file?", border_style="yellow"))
        table = Table("Name", "What it does")
        table.add_row("/memo", self.LONG)
        c.print(table)
        c.print("    [cyan]/briefing[/cyan] [dim]" + self.LONG + "[/dim]", no_wrap=True, overflow="ellipsis")
        screen.transcript.tag = "detail"
        c.print("[dim]" + self.LONG + "[/dim]")
        screen.transcript.tag = None
        c.print("日本語の長い文章です。" * 12)
        c.print()

    def sized(self, screen, columns):
        from prompt_toolkit.data_structures import Size
        screen._size = lambda: Size(rows=40, columns=columns)

    def settle(self, screen):
        screen._body_text()
        screen._width_since = 0
        screen._body_text()

    def test_a_new_width_gives_exactly_what_printing_at_that_width_gives(self):
        for first, then in ((150, 90), (90, 150), (150, 40), (60, 61)):
            with sandbox(), bare_screen() as resized, bare_screen() as direct:
                resized.side = direct.side = False
                self.sized(resized, first)
                self.say(resized)
                self.sized(resized, then)
                self.settle(resized)
                self.sized(direct, then)
                self.say(direct)
                self.assertEqual(resized.transcript.lines, direct.transcript.lines, (first, then))
                self.assertFalse(resized.transcript.stale(resized.body_size()[0]))
                self.assertEqual(resized.transcript._count, len(resized.transcript.lines))
                for _, row in resized.transcript.lines:
                    self.assertLessEqual(cell_len("".join(t for _, t in row)), then - 1)

    def test_the_side_panel_arriving_rewraps_what_was_already_there(self):
        with sandbox(), bare_screen() as screen:
            self.sized(screen, 140)
            self.assertFalse(screen.side_shown())
            screen.console.print("    " + self.LONG)
            before = screen.transcript.plain_text()
            security.checkpoints._ACTIVITY.update(using=["notes.docx"], changed=[])   # the panel has something to show
            self.assertTrue(screen.side_shown())
            self.settle(screen)
            after = screen.transcript.plain_text()
            self.assertNotEqual(before, after)
            self.assertEqual(" ".join(after.split()), " ".join(before.split()))   # every word is still there
            room = 140 - ui.screen.SIDE_PANEL_WIDTH - 1
            self.assertTrue(all(cell_len(r) < room for r in after.splitlines()))

    def test_a_drag_is_redrawn_once_it_stops(self):
        with sandbox(), bare_screen() as screen:
            screen.side = False
            self.sized(screen, 150)
            screen.console.print(self.LONG)
            screen._body_text()
            drawn = []
            saved, ui.screen._printed_at = ui.screen._printed_at, lambda source, width: drawn.append(width) or saved(source, width)
            try:
                for columns in range(149, 100, -1):   # every step of a drag
                    self.sized(screen, columns)
                    screen._body_text()
                self.assertEqual(drawn, [])
                screen._width_since -= 2 * ui.screen.RESIZE_SETTLE_SECONDS   # the window has been still for a while
                screen._body_text()
                screen._body_text()
                self.assertEqual(drawn, [100])
            finally:
                ui.screen._printed_at = saved

    def test_prompts_mid_line_raw_writes_and_failures_keep_what_they_drew(self):
        with sandbox(), bare_screen() as screen:
            screen.side = False
            self.sized(screen, 120)
            c = screen.console
            c.print("[bold yellow]Choice (y/n):[/bold yellow] ", end="")
            c.print("y")
            screen.transcript.write("raw line\n")
            c.print(self.LONG)

            class Fragile:
                drawn = 0
                def __rich__(self):
                    Fragile.drawn += 1
                    if Fragile.drawn > 1:
                        raise RuntimeError("only once")
                    return "fragile but shown"
            c.print(Fragile())
            self.sized(screen, 70)
            self.settle(screen)
            shown = screen.transcript.plain_text().splitlines()
            self.assertEqual(shown[0], "Choice (y/n): y")
            self.assertEqual(shown[1], "raw line")
            self.assertEqual(shown[-1], "fragile but shown")
            self.assertGreater(len(shown), 5)   # the long line was wrapped again
            self.settle(screen)                 # and a failed entry is not tried at every draw
            self.assertEqual(Fragile.drawn, 2)

    def test_the_cap_drops_the_oldest_and_a_resize_never_brings_it_back(self):
        with sandbox(), bare_screen() as screen:
            screen.side = False
            self.sized(screen, 120)
            for n in range(ui.screen.MAX_TRANSCRIPT_LINES + 300):
                screen.console.print(f"line {n} " + "word " * 15)
            t = screen.transcript
            self.assertEqual(len(t.lines), ui.screen.MAX_TRANSCRIPT_LINES)
            self.assertEqual(t._count, ui.screen.MAX_TRANSCRIPT_LINES)
            self.assertIn("line 300 ", t.plain_text().splitlines()[0])
            self.sized(screen, 40)
            self.settle(screen)
            self.assertEqual(len(t.lines), ui.screen.MAX_TRANSCRIPT_LINES)   # each line now takes several rows
            self.assertEqual(t._count, ui.screen.MAX_TRANSCRIPT_LINES)
            self.assertTrue(t.plain_text().splitlines()[-1].strip().endswith("word"))
            self.assertIn(f"line {ui.screen.MAX_TRANSCRIPT_LINES + 299} ", t.plain_text())

    def test_printing_and_resizing_at_once_lose_nothing(self):
        with sandbox(), bare_screen() as screen:
            screen.side = False
            self.sized(screen, 120)
            stop = threading.Event()
            failures = []

            def resize():
                widths = [60, 150, 90, 120]
                n = 0
                while not stop.is_set():
                    try:
                        self.sized(screen, widths[n % 4])
                        screen._width_since = 0
                        screen._body_text()
                        screen._width_since = 0
                        screen._body_text()
                    except BaseException as e:
                        failures.append(e)
                    n += 1
            thread = threading.Thread(target=resize, daemon=True)
            thread.start()
            for n in range(300):
                screen.console.print(f"[bold]item {n}[/bold] " + "word " * 25)
                if n % 50 == 0:
                    cli_detail(screen, f"detail {n}")
            stop.set()
            thread.join(5)
            self.assertEqual(failures, [])
            self.sized(screen, 100)
            self.settle(screen)
            said = " ".join(screen.transcript.plain_text().split())
            self.assertEqual(said.count("item "), 300)
            self.assertTrue(all(f"item {n} " in said for n in range(300)))
            self.assertEqual(sum(tag == "detail" for tag, _ in screen.transcript.lines), 6)
            self.assertLess(said.index("item 0 "), said.index("detail 0"))
            self.assertLess(said.index("detail 0"), said.index("item 1 "))

    def test_a_real_sitting_rewraps_while_it_runs(self):
        from prompt_toolkit.data_structures import Size
        client = ScriptedClient([text(self.LONG)])
        seen = {}

        def script(pipe, screen):
            screen.side = False
            screen._size = lambda: Size(rows=40, columns=150)
            mode(screen, "input")
            pipe.send_text("Tell me about the report" + ENTER)
            wait_for(lambda: "wrap twice" in screen.transcript.plain_text())
            mode(screen, "input")
            wait_for(lambda: not screen.transcript.stale(149))
            seen["wide"] = [r for r in screen.transcript.plain_text().splitlines() if "quarterly" in r]
            screen._size = lambda: Size(rows=40, columns=50)
            screen.invalidate()
            wait_for(lambda: not screen.transcript.stale(49))
            seen["narrow"] = screen.transcript.plain_text().splitlines()
            pipe.send_text("/exit" + ENTER)

        with sandbox(client=client):
            fullscreen(program.main._session, script)
        self.assertTrue(any(cell_len(r) > 100 for r in seen["wide"]))
        self.assertTrue(all(cell_len(r) <= 49 for r in seen["narrow"]))
        self.assertIn("Tell me about the report", "\n".join(seen["narrow"]))


def cli_detail(screen, markup):
    screen.transcript.tag = "detail"
    try:
        screen.console.print(markup)
    finally:
        screen.transcript.tag = None


WHEEL_UP, WHEEL_DOWN = "\x1b[<64;5;5M", "\x1b[<65;5;5M"   # SGR mouse reports: one notch, over the conversation
CTRL_UP, CTRL_DOWN, CTRL_HOME, CTRL_END = "\x1b[1;5A", "\x1b[1;5B", "\x1b[1;5H", "\x1b[1;5F"
UP, HOME, END = "\x1b[A", "\x1b[H", "\x1b[F"


def body(screen) -> str:
    return "".join(t for _, t, *_ in screen._body_text())


def hint(screen) -> str:
    return "".join(t for _, t, *_ in screen._hint_text())


class ScrollingTests(unittest.TestCase):
    """The conversation scrolls with the mouse wheel and by the line, not only a page at a time with PgUp/PgDn."""

    def setUp(self):
        self.saved = toolset.desktop._set_clipboard_text

    def tearDown(self):
        toolset.desktop._set_clipboard_text = self.saved

    def test_the_wheel_scrolls_over_the_conversation_and_stops_at_the_newest(self):
        def session():
            for n in range(200):
                core.term.console.print(f"line {n}")
            ui.commands._read_user_input([])

        def script(pipe, screen):
            mode(screen, "input")
            time.sleep(0.2)
            self.assertTrue(screen.app.mouse_support())
            pipe.send_text(WHEEL_UP)
            wait_for(lambda: screen.scroll == ui.screen.WHEEL_LINES)
            pipe.send_text(WHEEL_UP)
            wait_for(lambda: screen.scroll == 2 * ui.screen.WHEEL_LINES)
            self.assertTrue(body(screen).rstrip().endswith(f"line {199 - 2 * ui.screen.WHEEL_LINES}"))
            self.assertIn("Scrolled back", hint(screen))
            pipe.send_text(WHEEL_DOWN * 5)                     # past the newest stops there
            wait_for(lambda: screen.scroll == 0)
            self.assertTrue(body(screen).rstrip().endswith("line 199"))
            pipe.send_text("x" + ENTER)

        with sandbox():
            fullscreen(session, script)

    def test_ctrl_arrows_scroll_a_line_while_typing_and_ctrl_home_end_jump(self):
        def session():
            for n in range(200):
                core.term.console.print(f"line {n}")
            ui.commands._read_user_input([])

        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("draft")
            pipe.send_text(CTRL_UP + CTRL_UP)
            wait_for(lambda: screen.scroll == 2)
            pipe.send_text(CTRL_DOWN)
            wait_for(lambda: screen.scroll == 1)
            pipe.send_text(CTRL_HOME)
            wait_for(lambda: "line 0\n" in body(screen))
            pipe.send_text(CTRL_END)
            wait_for(lambda: screen.scroll == 0)
            self.assertEqual(screen.input_buf.text, "draft")   # scrolling never touches what is being typed
            pipe.send_text(ENTER)

        with sandbox():
            fullscreen(session, script)

    def test_lines_that_arrived_before_the_first_scroll_key_do_not_push_the_view_back(self):
        with sandbox(), bare_screen() as screen:
            for n in range(150):
                screen.console.print(f"line {n}")
            body(screen)                       # drawn with 150 lines, at the newest
            for n in range(150, 200):
                screen.console.print(f"line {n}")
            screen.scroll_by(2)                # the key lands before the next draw
            body(screen)
            self.assertEqual(screen.scroll, 2)
            screen.console.print("line 200")   # from here on the lines being read stay put
            body(screen)
            self.assertEqual(screen.scroll, 3)

    def test_while_eustace_works_plain_arrows_home_and_end_scroll(self):
        go_on = threading.Event()

        def session():
            for n in range(200):
                core.term.console.print(f"line {n}")
            go_on.wait(10)

        def script(pipe, screen):
            wait_for(lambda: "line 199" in body(screen))
            self.assertEqual(screen.mode, "busy")
            pipe.send_text(UP)
            wait_for(lambda: screen.scroll == 1)
            self.assertIn("Up/Down", hint(screen))
            pipe.send_text(HOME)
            wait_for(lambda: "line 0\n" in body(screen))
            pipe.send_text(END)
            wait_for(lambda: screen.scroll == 0)
            go_on.set()

        with sandbox():
            fullscreen(session, script)

    def test_scrolled_back_the_lines_being_read_stay_put_while_new_ones_arrive(self):
        from prompt_toolkit.data_structures import Size
        with sandbox(), bare_screen() as screen:
            screen._size = lambda: Size(rows=40, columns=100)
            for n in range(100):
                screen.console.print(f"line {n}")
            screen._body_text()
            screen.scroll_by(20)
            before = body(screen)
            for n in range(100, 130):
                screen.console.print(f"line {n}")
            self.assertEqual(body(screen), before)
            self.assertNotIn("line 129", before)
            screen.scroll = 0                                  # at the newest, new lines come into view
            self.assertTrue(body(screen).rstrip().endswith("line 129"))
            screen.console.print("line 130")
            self.assertTrue(body(screen).rstrip().endswith("line 130"))

    def test_a_click_highlights_a_choice_and_a_second_click_confirms_it(self):
        from prompt_toolkit.mouse_events import MouseEvent, MouseEventType, MouseButton
        from prompt_toolkit.data_structures import Point
        click = lambda kind=MouseEventType.MOUSE_UP: MouseEvent(Point(0, 0), kind, MouseButton.LEFT, frozenset())
        with sandbox(), bare_screen() as screen:
            chosen = []
            screen._ui_finish = chosen.append
            screen.mode = "menu"
            screen._request = {"question": "Go ahead?", "options": [("yes", "Yes"), ("no", "No")], "index": None}
            handlers = {t.strip(): h for _, t, *h in screen._menu_text() if h}
            self.assertEqual(set(handlers), {"1. Yes", "2. No"})
            handlers["2. No"][0](click(MouseEventType.MOUSE_DOWN))   # only a release counts
            self.assertIsNone(screen._request["index"])
            handlers["2. No"][0](click())
            self.assertEqual((screen._request["index"], chosen), (1, []))   # one click never chooses
            handlers["1. Yes"][0](click())
            self.assertEqual((screen._request["index"], chosen), (0, []))
            handlers["1. Yes"][0](click())
            self.assertEqual(chosen, ["yes"])

    def test_the_mouse_can_be_switched_off_and_the_hints_follow(self):
        from prompt_toolkit.data_structures import Size
        with sandbox():
            with bare_screen() as screen:
                screen._size = lambda: Size(rows=40, columns=140)
                screen.mode = "input"
                self.assertTrue(screen.app.mouse_support())
                self.assertIn("Wheel/PgUp", hint(screen))
            with open(core.env.CONFIG_PATH, "w") as f:
                json.dump({"mouse": False}, f)
            with bare_screen() as screen:
                screen._size = lambda: Size(rows=40, columns=140)
                screen.mode = "input"
                self.assertFalse(screen.app.mouse_support())
                self.assertNotIn("Wheel", hint(screen))
                self.assertIn("PgUp", hint(screen))

    def test_the_scrolled_back_row_fits_any_width_and_keeps_the_version(self):
        from prompt_toolkit.data_structures import Size
        with sandbox(), bare_screen() as screen:
            screen.scroll = 5
            for columns in (140, 70, 30, 14):
                for name in ("input", "busy", "menu", "line"):
                    screen._size = lambda c=columns: Size(rows=40, columns=c)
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
            with sandbox():
                fullscreen(lambda: None, lambda pipe, screen: None)
                with open(core.env.CONFIG_PATH, "w") as f:
                    json.dump({"mouse": False}, f)
                fullscreen(lambda: None, lambda pipe, screen: None)
        finally:
            ui.view._console_input_mode, ui.view._set_console_input_mode = saved
        self.assertEqual(modes, [(0x01F7 | 0x80) & ~0x40, 0x01F7])   # and nothing at all with the mouse off

    def test_a_click_in_the_conversation_leaves_typing_in_the_box(self):
        seen = {}

        def session():
            core.term.console.print("hello")
            seen["text"] = ui.commands._read_user_input([])

        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("ab")
            pipe.send_text("\x1b[<0;5;3M\x1b[<0;5;3m")    # press and release over the conversation
            pipe.send_text("c" + ENTER)

        with sandbox():
            fullscreen(session, script)
        self.assertEqual(seen["text"], "abc")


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
            shown = screen.transcript.plain_text()
            self.assertIn("┌", shown)
            self.assertIn("┘", shown)
            self.assertIn("√ Approved", shown)
            for missing in "╭╮╰╯✓":
                self.assertNotIn(missing, shown)

    def test_the_input_box_the_side_panel_and_the_menu_use_them_too(self):
        with sandbox(), bare_screen() as screen:
            self.other_font()
            corners = {w.char() for w in screen.app.layout.find_all_windows() if callable(w.char)}
            self.assertEqual(corners & set("╭╮╰╯┌┐└┘"), set("┌┐└┘"))
            toolset.plan.set_tasks([{"text": "Read the emails", "status": "done"}, {"text": "Write the briefing", "status": "in_progress"}])
            try:
                panel = next(w for w in screen.app.layout.find_all_windows() if w.width == ui.screen.SIDE_PANEL_WIDTH)
                side = "".join(t for _, t in panel.content.text())
            finally:
                toolset.plan.set_tasks([])
            self.assertIn("√ Read the emails", side)
            self.assertIn("> Write the briefing", side)
            self.assertIn("─", side)
            for missing in "✓❯━":
                self.assertNotIn(missing, side)

    def test_in_the_star_font_nothing_is_replaced(self):
        from rich.panel import Panel
        with sandbox(), bare_screen() as screen:
            self.other_font(False)
            screen.console.print(Panel("the plan", box=box.ROUNDED))
            self.assertIn("╭", screen.transcript.plain_text())
            self.assertEqual({w.char() for w in screen.app.layout.find_all_windows() if callable(w.char)} & set("╭╮╰╯┌┐└┘"),
                             set("╭╮╰╯"))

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
