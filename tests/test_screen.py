"""The full-screen view (2.0), the API key indicator, and the endpoint setting."""
import json
import os
import threading
import time
import unittest

from _harness import cli, ScriptedClient, RecordingApproval, sandbox, text, call, typed, output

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

    saved_io, saved_enabled, saved_classic = dict(cli._UI_IO), cli._ui_enabled, cli.CLASSIC_UI
    result = {}
    with create_pipe_input() as pipe:
        cli._UI_IO.update(input=pipe, output=DummyOutput())
        cli._ui_enabled = lambda: True
        cli.CLASSIC_UI = False
        failures = []

        def driver():
            try:
                wait_for(lambda: cli.SCREEN is not None)
                result["screen"] = cli.SCREEN
                script(pipe, cli.SCREEN)
            except BaseException as e:
                failures.append(e)
                if cli.SCREEN is not None:
                    cli.SCREEN.close()

        thread = threading.Thread(target=driver, daemon=True)
        watchdog = threading.Timer(15.0, lambda: cli.SCREEN is not None and cli.SCREEN.close())
        watchdog.daemon = True
        thread.start()
        watchdog.start()
        try:
            cli._run_fullscreen(session)
        finally:
            watchdog.cancel()
            thread.join(5)
            cli._UI_IO.clear()
            cli._UI_IO.update(saved_io)
            cli._ui_enabled, cli.CLASSIC_UI = saved_enabled, saved_classic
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
        saved = dict(cli._UI_IO)
        with create_pipe_input() as pipe:
            cli._UI_IO.update(input=pipe, output=DummyOutput())
            try:
                yield cli._Screen()
            finally:
                cli._UI_IO.clear()
                cli._UI_IO.update(saved)
    return make()


def mode(screen, name):
    wait_for(lambda: screen.mode == name)


class FullScreenSessionTests(unittest.TestCase):
    def setUp(self):
        self.saved = (cli._init_client, cli.MODEL, cli.AUTOSAVE_NAME, cli._TURN["id"], cli._TURN.get("request", ""))
        cli._init_client = lambda: None

    def tearDown(self):
        cli._init_client, cli.MODEL, cli.AUTOSAVE_NAME, cli._TURN["id"], cli._TURN["request"] = self.saved
        cli.set_tasks([])

    def test_a_whole_sitting_start_screen_request_reply_and_exit(self):
        def script(pipe, screen):
            mode(screen, "input")
            self.assertIn("What do you need done?", screen.transcript.plain_text())
            pipe.send_text("hello there" + ENTER)
            wait_for(lambda: "Hi." in screen.transcript.plain_text())
            mode(screen, "input")
            pipe.send_text("/exit" + ENTER)

        with sandbox(client=ScriptedClient([text("Hi.")]), approval=RecordingApproval()):
            shown, screen = fullscreen(cli._session, script)
            self.assertIsNone(cli.SCREEN)                      # the classic console is back afterwards
            self.assertNotIn("hello there", output())
        self.assertIn("You", shown)
        self.assertIn("hello there", shown)
        self.assertIn("Eustace", shown)
        self.assertNotIn("╭", shown.split("hello there")[1])  # the reply is not boxed in this view
        self.assertIn("Goodbye", shown)

    def test_main_uses_the_view_unless_classic_is_asked_for(self):
        with sandbox():
            saved = cli._ui_enabled
            cli._ui_enabled = lambda: True
            try:
                cli.CLASSIC_UI = False
                self.assertTrue(cli._fullscreen_wanted())
                cli._update_config(ui="classic")
                self.assertFalse(cli._fullscreen_wanted())
                cli._update_config(ui="")
                os.environ["EUSTACE_CLASSIC"] = "1"
                try:
                    self.assertFalse(cli._fullscreen_wanted())
                finally:
                    del os.environ["EUSTACE_CLASSIC"]
                cli.CLASSIC_UI = True
                self.assertFalse(cli._fullscreen_wanted())
                cli.CLASSIC_UI, cli._ui_enabled = False, lambda: False   # no real console: the plain prompt
                self.assertFalse(cli._fullscreen_wanted())
            finally:
                cli._ui_enabled = saved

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
            fullscreen(cli._session, script)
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
            shown, _screen = fullscreen(cli._session, script)
            self.assertFalse(os.path.exists(os.path.join(ws, "b.txt")))
        self.assertNotIn("never shown", shown)

    def test_typed_questions_and_free_text_use_the_docked_line(self):
        answers = {}

        def session():
            cli.console.print("  Trust this? (y/N): ", end="")
            answers["typed"] = cli._typed()
            answers["line"] = cli._ask_line("What instead? ")
            answers["menu"] = cli._ask_menu("Pick", [("a", "First"), ("b", "Second")])
            answers["ask"] = cli.ask_user("Who is it for?", ["Just me", "My supervisor"])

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
                cli._read_user_input([])
            except KeyboardInterrupt:
                seen["interrupted"] = True
            seen["mode"] = cli.PERMISSION_MODE
            seen["text"] = cli._read_user_input([])

        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("half a thought")
            wait_for(lambda: screen.input_buf.text == "half a thought")
            pipe.send_text(CTRL_C)
            wait_for(lambda: screen.input_buf.text == "")
            pipe.send_text(SHIFT_TAB)
            wait_for(lambda: cli.PERMISSION_MODE == "auto")
            self.assertIn("Not asking before changes", "".join(t for _, t in screen._bar_text()))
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
                cli.console.print(f"line {n}")
            cli._read_user_input([])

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
            self.assertIsNone(cli.SCREEN)

    def test_the_transcript_keeps_colors_caps_its_length_and_tags_details(self):
        with sandbox(), bare_screen() as screen:
            screen.console.print("[bold red]alert[/bold red] plain")
            styles = [style for style, _ in screen.transcript.lines[-1][1]]
            self.assertTrue(any("bold" in s for s in styles))
            saved, cli.SCREEN = cli.SCREEN, screen
            saved_console, cli.console = cli.console, screen.console
            try:
                cli._detail("secret detail")
            finally:
                cli.SCREEN, cli.console = saved, saved_console
            self.assertEqual(screen.transcript.lines[-1][0], "detail")
            for n in range(cli.MAX_TRANSCRIPT_LINES + 50):
                screen.transcript.write(f"{n}\n")
            self.assertEqual(len(screen.transcript.lines), cli.MAX_TRANSCRIPT_LINES)

    def test_a_narrow_window_keeps_the_key_indicator(self):
        with sandbox(), bare_screen() as screen:
            cli.API_STATUS.update(state="locked")
            class Size: rows, columns = 30, 40
            screen._size = lambda: Size
            bar = "".join(t for _, t in screen._bar_text())
            self.assertIn("API key locked", bar)
            self.assertNotIn("Working in", bar)
            self.assertLessEqual(cli.cell_len("".join(t for _, t in screen._hint_text())), 40)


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
            return cli.check_api_key(), probe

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
            cli.client = None
            self.assertEqual(cli.check_api_key()[0], "unknown")

    def test_the_startup_check_runs_in_the_background_and_never_raises(self):
        class Broken:
            def with_options(self, **kwargs):
                raise RuntimeError("no network stack")

        with sandbox(client=Broken()):
            cli.start_api_key_check().join(5)
            self.assertEqual(cli.API_STATUS["state"], "unknown")
        with sandbox(client=self.Probe(models=Err(403), chat=Err(403))):
            cli.start_api_key_check().join(5)
            self.assertEqual(cli.API_STATUS["state"], "locked")

    def test_a_rejected_request_marks_the_key_locked_and_says_what_to_do(self):
        class Rejecting:
            class chat:
                class completions:
                    @staticmethod
                    def create(**kwargs):
                        raise Err(403)

        with sandbox(client=Rejecting()):
            cli.run_agent_turn([{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}])
            self.assertEqual(cli.API_STATUS["state"], "locked")
            self.assertIn("unlock", output())
            self.assertIn("/key", output())

    def test_a_reply_arriving_clears_a_stale_warning(self):
        with sandbox(client=ScriptedClient([text("Hi.")])):
            cli.API_STATUS.update(state="locked")
            cli.run_agent_turn([{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}])
            self.assertEqual(cli.API_STATUS["state"], "ok")

    def test_key_command(self):
        with sandbox(client=self.Probe(models=Err(403), chat=Err(403))):
            cli._cmd_key({}, "")
            self.assertIn("API key locked", output())
            self.assertIn("unlock", output())
        with sandbox(client=self.Probe()):
            cli._cmd_key({}, "")
            self.assertIn("API key OK", output())
        self.assertIn("/key", cli.COMMANDS)


class ModelListTests(unittest.TestCase):
    def test_the_catalog_models_are_offered_and_the_service_list_is_added(self):
        ids = [m[0] for m in cli.AVAILABLE_MODELS]
        if not cli.DEV_MODE:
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
            live = [m[0] for m in cli._live_models()]
            self.assertEqual(live, ["gemini-4-argon-withtools", "gemini-5-xenon-withtools"])
            with typed(""):
                cli.select_model_interactive("")
            self.assertIn("gemini-5-xenon-withtools", output())
            self.assertEqual(output().count("gemini-4-argon-withtools"), 1)   # not listed twice
        with sandbox(client=ScriptedClient()):   # a service with no model list: the built-in ones still show
            self.assertEqual(cli._live_models(), [])


class EndpointSettingTests(unittest.TestCase):
    DEFAULT = "https://api.genai.mil/v1"

    def test_unset_or_blank_uses_the_default(self):
        for raw in (None, "", "   "):
            self.assertEqual(cli._endpoint_setting(raw, self.DEFAULT), (self.DEFAULT, ""))

    def test_https_and_local_http_are_accepted(self):
        for raw in ("https://example.mil/v1", ' "https://example.mil/v1" ', "http://localhost:11434/v1", "http://127.0.0.1:8080/v1"):
            url, warning = cli._endpoint_setting(raw, self.DEFAULT)
            self.assertEqual((url, warning), (raw.strip().strip('"'), ""))

    def test_anything_that_would_leak_the_key_or_is_not_an_address_falls_back_with_a_warning(self):
        for raw in ("http://example.mil/v1", "ftp://example.mil", "example.mil/v1", "https://", "https://user:pw@example.mil/v1",
                    "https://exa mple.mil", "https://example.mil/\x1b[2J", "javascript:alert(1)", "https://[bad"):
            url, warning = cli._endpoint_setting(raw, self.DEFAULT)
            self.assertEqual(url, self.DEFAULT, raw)
            self.assertIn("EUSTACE_API_URL", warning)

    def test_the_setting_is_read_like_the_key(self):
        self.assertEqual(cli.API_URL_ENV, "EUSTACE_API_URL")
        self.assertEqual(cli.DEFAULT_API_URL, self.DEFAULT)
        if not os.environ.get(cli.API_URL_ENV):
            self.assertEqual(cli.BACKEND_BASE_URL, self.DEFAULT)



class ApiErrorTextTests(unittest.TestCase):
    def test_an_html_error_page_is_reduced_to_its_title(self):
        class Response:
            text = "<!doctype html>\n<html><head><title>Unauthorized Access -\n GenAI.mil</title></head><body>...</body></html>"
            url, headers = "https://x", {}

        error = Err(503)
        error.response, error.body = Response(), None
        line = cli._format_api_error(error)
        self.assertIn("API error 503", line)
        self.assertIn("web page titled: Unauthorized Access - GenAI.mil", line)
        self.assertNotIn("<html", line)


if __name__ == "__main__":
    unittest.main()
