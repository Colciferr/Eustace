"""The full-screen view in the terminal, built with Textual (2.24): a whole sitting, driven by Textual's own test
pilot, and what the view has that a console alone has not (clicks, text selection, the light theme, pages)."""
from unittest import mock
import asyncio
import importlib
import importlib.metadata
import json
import os
import re
import threading
import time
import unittest

from _harness import ScriptedClient, RecordingApproval, sandbox, text, call, REPO
from rich.padding import Padding
from rich.panel import Panel
from rich.style import Style
from eustace import agent, core, program, security, service, toolset, ui

tv = importlib.import_module("eustace.ui.textual_view")


async def until(pilot, view, predicate, seconds=8.0):
    """Waits for the view to get somewhere. A session that failed meanwhile fails the test with its own error."""
    end = time.monotonic() + seconds
    while not predicate():
        if view.error is not None and not isinstance(view.error, (EOFError, ui.commands._Quit, SystemExit)):
            raise view.error
        if time.monotonic() > end:
            raise AssertionError(f"the view never got there (mode {view.mode}):\n{view.plain_text()[-1500:]}")
        await pilot.pause(0.02)


def sitting(session, script, size=(120, 34)):
    """Runs session() in the Textual view with no console: script(pilot, view) presses the keys. Returns the view
    once the sitting is over (the script ended, or the session did)."""
    async def run():
        view = tv._TextualView()
        plain = core.term.console
        ui.view.SCREEN, core.term.console = view, view.console
        view._work = session
        try:
            async with view.app.run_test(size=size) as pilot:
                await asyncio.wait_for(script(pilot, view), 30)
                view.close()
                await pilot.pause()
        finally:
            ui.view.SCREEN, core.term.console = None, plain
            view._ended()
        return view
    with mock.patch.object(tv, "PASTE_GAP_SECONDS", 0), mock.patch.object(tv, "CLICK_GRACE_SECONDS", 0), \
            mock.patch.object(tv, "SIDE_PANEL_WIDTH", tv.SIDE_PANEL_WIDTH):
        return asyncio.run(run())


def waiting(view):
    """A session that only keeps the view up for the script to look at it."""
    def session():
        try:
            while True:
                view_text = ui.view.SCREEN.read_input()
                core.term.console.print(f"sent: {view_text}")
        except EOFError:
            pass
    return session


def shown(view, selector):
    """The text one part of the window shows, and whether it is there at all."""
    widget = view._part(selector)
    return str(widget.render()) if widget.display else None


class SittingTests(unittest.TestCase):
    def setUp(self):
        self.saved = (service.client._init_client, core.models.MODEL, agent.sessions.AUTOSAVE_NAME, security.checkpoints._TURN["id"], security.checkpoints._TURN.get("request", ""))
        service.client._init_client = lambda: None

    def tearDown(self):
        service.client._init_client, core.models.MODEL, agent.sessions.AUTOSAVE_NAME, security.checkpoints._TURN["id"], security.checkpoints._TURN["request"] = self.saved
        toolset.plan.set_tasks([])

    def test_a_whole_sitting_start_screen_request_reply_and_exit(self):
        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            self.assertIn("What do you need done?", view.plain_text())
            await pilot.press(*"hello there", "enter")
            await until(pilot, view, lambda: "Hi." in view.plain_text() and view.mode == "input")
            await pilot.press(*"/exit", "enter")
            await until(pilot, view, lambda: view.closed)

        with sandbox(client=ScriptedClient([text("Hi.")]), approval=RecordingApproval()):
            view = sitting(program.main._session, script)
        said = view.plain_text()
        self.assertIn(" ▌ hello there", said)                 # the user's message is the marked one
        self.assertIn("\n  Hi.", said)
        self.assertNotIn("╭", said.split("hello there")[1])   # the reply has no box
        self.assertIn("Goodbye", said)
        self.assertIsNone(view.error if not isinstance(view.error, ui.commands._Quit) else None)

    def test_the_view_is_run_by_the_same_door_as_the_other_one(self):
        # _run_fullscreen makes the view, hands the console over, and puts the plain one back afterwards.
        made = []

        class Stub(tv._TextualView):
            def run(self, work):
                made.append((ui.view.SCREEN is self, core.term.console is self.console))

        with sandbox(), mock.patch.object(ui.view, "_view_class", lambda: Stub):
            plain = core.term.console
            ui.view._run_fullscreen(lambda: None)
            self.assertEqual(made, [(True, True)])
            self.assertIsNone(ui.view.SCREEN)
            self.assertIs(core.term.console, plain)

    def test_an_approval_takes_a_choice_and_enter_and_details_open_and_close(self):
        client = ScriptedClient([call("write_file", json.dumps({"path": "a.txt", "content": "x"}), id="w")], [text("Saved.")])

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            await pilot.press(*"make a file", "enter")
            await until(pilot, view, lambda: view.mode == "menu")
            self.assertEqual(view._request["question"], "Do you want to proceed?")
            self.assertIsNone(shown(view, "#compose"))        # the box makes way for the question
            await pilot.press("enter")                         # nothing is highlighted yet: Enter alone must not approve
            await pilot.pause(0.1)
            self.assertEqual(view.mode, "menu")
            await pilot.press("1")
            self.assertEqual(view._request.get("index"), 0)
            self.assertEqual(view.mode, "menu")                # a number highlights; it does not choose
            await pilot.press("enter")
            await until(pilot, view, lambda: "Saved." in view.plain_text() and view.mode == "input")
            tool = [e for e in view.transcript.query(tv._Entry) if e.item.kind == "tool"]
            self.assertEqual(len(tool), 1)
            self.assertNotIn('write_file {"path"', str(tool[0].render()))   # one line until it is opened
            self.assertIn("●", str(tool[0].render()))
            await pilot.press("ctrl+o")
            self.assertTrue(view.details)
            self.assertIn('write_file {"path": "a.txt"', str(tool[0].render()))
            self.assertIn("hide details", shown(view, "#hints"))
            await pilot.press("ctrl+o")
            self.assertNotIn('write_file {"path"', str(tool[0].render()))
            await pilot.click(tool[0])                         # a click opens just that action
            await pilot.pause()
            self.assertIn('write_file {"path": "a.txt"', str(tool[0].render()))

        with sandbox(client=client) as (ws, _):
            sitting(program.main._session, script)
            self.assertTrue(os.path.exists(os.path.join(ws, "a.txt")))

    def test_escape_denies_a_question_and_stops_a_reply(self):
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

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            await pilot.press(*"long one", "enter")
            await until(pilot, view, lambda: view.status is not None)
            await pilot.pause(0.15)
            self.assertIsNotNone(shown(view, "#status"))
            await pilot.press("escape")
            gate.set()
            await until(pilot, view, lambda: "Stopped by user" in view.plain_text() and view.mode == "input")
            await pilot.press(*"save b", "enter")
            await until(pilot, view, lambda: view.mode == "menu")
            await pilot.press("escape")
            await until(pilot, view, lambda: "Okay, not saved." in view.plain_text() and view.mode == "input")

        with sandbox(client=client) as (ws, _):
            view = sitting(program.main._session, script)
            self.assertFalse(os.path.exists(os.path.join(ws, "b.txt")))
        self.assertNotIn("never shown", view.plain_text())

    def test_typed_questions_and_free_text_use_the_one_line_box(self):
        answers = {}

        def session():
            core.term.console.print("  Trust this? (y/N): ", end="")
            answers["typed"] = ui.view._typed()
            answers["line"] = ui.widgets._ask_line("What instead? ")
            answers["menu"] = ui.widgets._ask_menu("Pick", [("a", "First"), ("b", "Second")])
            answers["ask"] = toolset.web.ask_user("Who is it for?", ["Just me", "My supervisor"])
            answers["cancelled"] = ui.widgets._ask_line("Never mind? ")

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "line")
            self.assertIn("Trust this? (y/N):", view.plain_text())   # shown before its newline arrives
            await pilot.press("y", "enter")
            await until(pilot, view, lambda: view.mode == "line" and view._request.get("prompt") == "What instead? ")
            self.assertIn("Trust this? (y/N): y", view.plain_text())  # the answer ends the question's own line
            self.assertEqual(shown(view, "#line-prompt"), "What instead? ")
            await pilot.press(*"use the template", "enter")
            await until(pilot, view, lambda: view.mode == "menu")
            await pilot.press("down", "down", "enter")
            await until(pilot, view, lambda: view.mode == "menu" and view._request["question"] == "Who is it for?")
            await pilot.press("2", "enter")
            await until(pilot, view, lambda: view.mode == "line" and view._request.get("prompt") == "Never mind? ")
            await pilot.press(*"half", "escape")
            await until(pilot, view, lambda: "cancelled" in answers)

        with sandbox():
            sitting(session, script)
        self.assertEqual(answers, {"typed": "y", "line": "use the template", "menu": "b",
                                   "ask": "The user answered: My supervisor", "cancelled": ""})

    def test_ctrl_c_clears_the_box_then_interrupts_and_shift_tab_switches_mode(self):
        seen = {}

        def session():
            try:
                ui.commands._read_user_input([])
            except KeyboardInterrupt:
                seen["interrupted"] = True
            seen["mode"] = security.permissions.PERMISSION_MODE
            seen["text"] = ui.commands._read_user_input([])

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            await pilot.press(*"half a thought")
            self.assertEqual(view.input_buf.text, "half a thought")
            await pilot.press("ctrl+c")
            self.assertEqual(view.input_buf.text, "")
            self.assertEqual(view.mode, "input")
            await pilot.press("shift+tab")
            self.assertEqual(security.permissions.PERMISSION_MODE, "auto")
            self.assertIn("AUTO", shown(view, "#bar"))
            await pilot.press("ctrl+c")
            await until(pilot, view, lambda: seen.get("interrupted") and view.mode == "input")
            await pilot.press(*"line one\\", "enter", *"line two", "ctrl+j", *"line three", "enter")
            await until(pilot, view, lambda: "text" in seen)

        with sandbox():
            sitting(session, script)
        self.assertEqual(seen, {"interrupted": True, "mode": "auto", "text": "line one\nline two\nline three"})

    def test_ctrl_d_leaves_from_an_empty_box_and_ctrl_q_does_nothing(self):
        seen = {}

        def session():
            try:
                ui.view.SCREEN.read_input()
            except EOFError:
                seen["left"] = True

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            await pilot.press("ctrl+q")
            await pilot.pause(0.1)
            self.assertTrue(view.app.is_running)
            self.assertEqual(view.mode, "input")
            await pilot.press("a", "b", "left", "ctrl+d")       # with text in the box it deletes a character
            self.assertEqual(view.input_buf.text, "a")
            await pilot.press("backspace", "ctrl+d")
            await until(pilot, view, lambda: seen.get("left"))

        with sandbox():
            sitting(session, script)

    def test_what_is_typed_while_eustace_works_joins_the_request_or_waits_or_comes_back(self):
        gate, got = threading.Event(), {}

        def session():
            view = ui.view.SCREEN
            view.read_input()
            view.set_status("Working")
            gate.wait(5)
            got["steering"] = view.take_steering()
            got["next"] = view.read_input()         # the command that could not join is the next message
            view.set_status("Working again")
            got["gate2"] = gate2.wait(5)
            view.unsend()
            got["after"] = view.read_input()

        gate2 = threading.Event()

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            await pilot.press(*"go", "enter")
            await until(pilot, view, lambda: view.status == "Working")
            self.assertIn("to add to this request", shown(view, "#hints"))
            await pilot.press(*"also the totals", "enter", *"/status", "enter")
            self.assertEqual(list(view.queued), ["also the totals", "/status"])
            self.assertIn("Sending at the next step: also the totals", shown(view, "#queued"))
            gate.set()
            await until(pilot, view, lambda: view.status == "Working again")
            self.assertIsNone(shown(view, "#queued"))
            await pilot.press(*"one more", "enter", *"typed")
            gate2.set()
            await until(pilot, view, lambda: view.mode == "input" and view.input_buf.text == "one more\ntyped")
            await pilot.press("enter")
            await until(pilot, view, lambda: "after" in got)

        with sandbox():
            sitting(session, script)
        self.assertEqual(got["steering"], ["also the totals"])
        self.assertEqual(got["next"], "/status")
        self.assertEqual(got["after"], "one more\ntyped")

    def test_a_failure_in_the_session_closes_the_view_and_surfaces(self):
        def session():
            raise RuntimeError("boom")

        async def script(pilot, view):
            await asyncio.sleep(0.2)

        with sandbox():
            with mock.patch.object(ui.view, "_view_class", lambda: tv._TextualView), \
                    mock.patch.object(tv._ViewApp, "run", lambda app, **kw: asyncio.run(self._headless(app))):
                with self.assertRaises(RuntimeError):
                    ui.view._run_fullscreen(session)
            self.assertIsNone(ui.view.SCREEN)

    @staticmethod
    async def _headless(app):
        async with app.run_test() as pilot:
            while app.is_running and not app.view.closed:
                await pilot.pause(0.02)
            await pilot.pause(0.05)

    def test_a_question_asked_after_the_view_closed_raises_instead_of_waiting(self):
        async def script(pilot, view):
            await pilot.pause(0.05)

        with sandbox():
            view = sitting(lambda: None, script)
        with self.assertRaises(EOFError):
            view.ask_menu("Still there?", [("y", "Yes")])
        with self.assertRaises(EOFError):
            view.read_input()
        view.console.print("printed after the end")      # nothing to draw on, and nothing fails
        view.invalidate()
        view.set_status("x")
        view.close()


class ConversationTests(unittest.TestCase):
    def test_colors_are_the_themes_and_a_bar_is_painted_not_typed(self):
        dark, light = tv._Palette(False), tv._Palette(True)
        drawn = tv._draw([(("[cyan]named[/cyan] [dim]quiet[/dim] [bold]strong[/bold] [dim green]ok[/dim green] plain",), {})], 60, dark)
        styles = {drawn.plain[s.start:s.end]: s.style for s in drawn.spans}
        self.assertEqual(styles["named"].color.name, ui.theme.THEME["cyan"])
        self.assertEqual(styles["quiet"].color.name, ui.theme.THEME["dim"])       # "dim" is a color: the console ignores the attribute
        self.assertEqual(styles["strong"].color.name, ui.theme.THEME["strong"])
        self.assertEqual(styles["ok"].color.name, ui.theme.THEME["dim_green"])
        drawn = tv._draw([((f"[{ui.theme.THEME['blue']}]exact[/] [cyan]named[/cyan]",), {})], 60, light)
        styles = {drawn.plain[s.start:s.end]: s.style for s in drawn.spans}
        self.assertEqual(styles["exact"].color.name, tv.LIGHT["blue"])             # a color written for the dark ground
        self.assertEqual(styles["named"].color.name, tv.LIGHT["cyan"])
        bar = tv._draw([(("[#74b4e4]███▌[/] 3.5",), {})], 60, dark)
        self.assertEqual(bar.plain, "   ▌ 3.5")
        self.assertEqual(bar.spans[0].style, Style(bgcolor="#74b4e4"))

    def test_every_text_color_of_both_themes_can_be_read_on_its_grounds(self):
        def luminance(value):
            parts = [int(value[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            parts = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
            return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

        def contrast(a, b):
            high, low = sorted((luminance(a), luminance(b)), reverse=True)
            return (high + 0.05) / (low + 0.05)

        self.assertEqual(set(tv.LIGHT), set(ui.theme.THEME))
        for name, colors in (("dark", ui.theme.THEME), ("light", tv.LIGHT)):
            for key, value in colors.items():
                if key in ("ground", "panel", "line"):
                    continue
                for ground in ("ground", "panel"):
                    with self.subTest(theme=name, color=key, on=ground):
                        self.assertGreaterEqual(contrast(value, colors[ground]), 4.5)
        light = tv._Palette(True)
        for fg, bg in (ui.widgets._DEL_STYLE.split(" on "), ui.widgets._ADD_STYLE.split(" on ")):
            self.assertGreaterEqual(contrast(light.tone(fg), light.tone(bg)), 4.5)
        choice = light.named("class:pick.current")
        self.assertGreaterEqual(contrast(choice.color.name, choice.bgcolor.name), 4.5)

    def test_a_reply_is_markdown_with_headings_at_the_left_and_links_spelled_out(self):
        view = tv._TextualView()
        view._printed((Padding(agent.calls._render_markdown("# Top\n\n## Where it stands\n\nSee [the site](http://x.example).\n\n### Detail\n\ntext"), (0, 2, 0, 2)),), {}, False)
        said = view.plain_text()
        self.assertIn("\n  Where it stands", said)
        self.assertIn("\n  Top", said)
        self.assertNotIn("┏", said)                           # no box around the first heading
        self.assertIn("the site (http://x.example)", said)    # a link cannot show one address and hold another
        drawn = view.items[0].text(80, False, view.palette)
        at = drawn.plain.index("Where it stands")
        style = next(s.style for s in drawn.spans if s.start <= at < s.end)
        self.assertTrue(style.bold)
        self.assertFalse(style.underline)

    def test_a_reply_arrives_as_it_is_written_and_is_replaced_by_the_printed_one(self):
        gate, seen = threading.Event(), {}

        def session():
            view = ui.view.SCREEN
            view.read_input()
            view.set_preview("## Head\n\nfirst words")
            gate.wait(5)
            view.set_preview("")
            agent.calls._show_reply("## Head\n\nfirst words and the rest")
            seen["done"] = True
            view.read_input()

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            await pilot.press("x", "enter")
            preview = view._part("#preview")
            await until(pilot, view, lambda: preview.display and "first words" in str(preview.render()))
            self.assertIn("Head", str(preview.render()))
            self.assertNotIn("##", str(preview.render()))     # drawn as it will be printed, not as typed
            gate.set()
            await until(pilot, view, lambda: seen.get("done") and view.mode == "input")
            await pilot.pause(0.05)
            self.assertFalse(preview.display)
            self.assertEqual(view.plain_text().count("first words"), 1)

        with sandbox():
            sitting(session, script)

    def test_detail_lines_hide_and_an_actions_lines_stay_under_it(self):
        def session():
            view = ui.view.SCREEN
            core.term.console.print("start")
            ui.view._detail("  [dim]loaded tools[/dim]")
            ui.view._detail("  [yellow]●[/yellow] Reading notes.txt")
            ui.view._detail('    [dim]read_file {"path": "notes.txt"}[/dim]')
            ui.view._detail("  [yellow]●[/yellow] Reading other.txt")
            core.term.console.print("answer")
            ui.view._detail("  [dim]model-name[/dim]")
            view.read_input()

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            kinds = [(e.item.kind, e.display) for e in view.transcript.query(tv._Entry)]
            self.assertEqual(kinds, [("plain", True), ("detail", False), ("tool", True), ("tool", True), ("plain", True), ("detail", False)])
            rows = [str(e.render()) for e in view.transcript.query(tv._Entry) if e.display]
            self.assertEqual([r.strip() for r in rows], ["start", "● Reading notes.txt", "● Reading other.txt", "answer"])
            await pilot.press("ctrl+o")
            await pilot.pause()
            rows = "\n".join(str(e.render()) for e in view.transcript.query(tv._Entry) if e.display)
            for line in ("loaded tools", 'read_file {"path": "notes.txt"}', "model-name"):
                self.assertIn(line, rows)
            self.assertIn("loaded tools", view.plain_text())   # /copy takes everything, shown or not

        with sandbox():
            sitting(session, script)

    def test_old_prints_fold_into_pages_so_a_long_sitting_stays_quick(self):
        def session():
            view = ui.view.SCREEN
            for n in range(700):
                core.term.console.print(f"line {n}")
                if n % 10 == 0:
                    ui.view._detail(f"  [dim]detail {n}[/dim]")
            view.read_input()

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input" and "line 699" in view.plain_text())
            await pilot.pause(0.2)
            widgets = list(view.transcript.query(tv._Entry))
            self.assertLessEqual(len(widgets), tv.LIVE_ITEMS + tv.PAGE_ITEMS + tv.MAX_PAGES)
            self.assertLess(len(widgets), 300)
            said = view.plain_text()
            self.assertEqual([f"line {n}" in said for n in (0, 1, 350, 699)], [True] * 4)
            pages = [w for w in widgets if w.item.kind == "page"]
            self.assertTrue(pages)
            self.assertIn("line 0\nline 1\n", str(pages[0].render()))
            self.assertNotIn("detail 0", str(pages[0].render()))
            await pilot.press("ctrl+o")
            await pilot.pause()
            self.assertIn("detail 0", str(pages[0].render()))  # a page keeps its details for Ctrl+O

        with sandbox(), mock.patch.object(tv, "MAX_PAGES", 40):
            view = sitting(session, script)
        with mock.patch.object(tv, "MAX_PAGES", 2):
            self.assertEqual(tv.MAX_PAGES, 2)

    def test_the_oldest_page_is_forgotten_past_the_limit(self):
        def session():
            for n in range(900):
                core.term.console.print(f"line {n}")
            ui.view.SCREEN.read_input()

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input" and "line 899" in view.plain_text())
            await pilot.pause(0.2)
            said = view.plain_text()
            self.assertNotIn("line 0\n", said)
            self.assertIn("line 899", said)
            self.assertLessEqual(sum(w.item.kind == "page" for w in view.transcript.query(tv._Entry)), 2)

        with sandbox(), mock.patch.object(tv, "MAX_PAGES", 2):
            sitting(session, script)

    def test_scrolling_back_stays_put_while_lines_arrive_and_end_returns(self):
        more = threading.Event()

        def session():
            view = ui.view.SCREEN
            for n in range(200):
                core.term.console.print(f"line {n}")
            view.read_input()
            for n in range(200, 230):
                core.term.console.print(f"line {n}")
            more.set()
            view.read_input()

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            await pilot.pause(0.1)
            transcript = view.transcript
            self.assertEqual(transcript.scroll_y, transcript.max_scroll_y)     # the newest line is in view
            await pilot.press("pageup")
            await pilot.pause(0.05)
            at = transcript.scroll_y
            self.assertLess(at, transcript.max_scroll_y)
            self.assertIn("Scrolled back.", shown(view, "#hints"))
            await pilot.press("ctrl+up")
            await pilot.pause(0.05)
            self.assertEqual(transcript.scroll_y, at - 1)
            await pilot.press("ctrl+end")
            await pilot.pause(0.05)
            self.assertEqual(transcript.scroll_y, transcript.max_scroll_y)
            self.assertNotIn("Scrolled back.", shown(view, "#hints"))
            await pilot.press("pageup")
            await pilot.pause(0.05)
            at = transcript.scroll_y
            await pilot.press("x", "enter")                     # sending goes back to the newest line
            await until(pilot, view, lambda: more.is_set() and view.mode == "input")
            await pilot.pause(0.1)
            self.assertEqual(transcript.scroll_y, transcript.max_scroll_y)
            await pilot.press("ctrl+home")
            await pilot.pause(0.05)
            self.assertEqual(transcript.scroll_y, 0)

        with sandbox():
            sitting(session, script, size=(100, 30))

    def test_a_new_conversation_starts_on_an_empty_window(self):
        def session():
            view = ui.view.SCREEN
            core.term.console.print("old words")
            view.read_input()
            ui.commands._clear_view(False)
            core.term.console.print("new words")
            view.read_input()

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            await pilot.press("x", "enter")
            await until(pilot, view, lambda: view.mode == "input" and "new words" in view.plain_text())
            await pilot.pause(0.05)
            self.assertNotIn("old words", view.plain_text())
            self.assertEqual([str(e.render()).strip() for e in view.transcript.query(tv._Entry)], ["new words"])
            self.assertFalse(view.started)

        with sandbox():
            sitting(session, script)

    def test_a_resized_window_is_drawn_again_once_it_settles(self):
        long = "word " * 60

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            core.term.console.print(long)
            await pilot.pause(0.1)
            entry = list(view.transcript.query(tv._Entry))[-1]
            before = str(entry.render()).count("\n")
            await pilot.resize_terminal(70, 34)
            await pilot.pause(0.05)
            self.assertTrue(view._holding)                      # dragging the window does not redraw every step
            await until(pilot, view, lambda: not view._holding)
            await pilot.pause(0.1)
            self.assertGreater(str(entry.render()).count("\n"), before)
            self.assertLessEqual(max(len(row) for row in str(entry.render()).split("\n")), 70)

        with sandbox(), mock.patch.object(tv, "RESIZE_SETTLE_SECONDS", 1.0):  # a slow machine is still inside the wait
            view = tv._TextualView
            sitting(waiting(view), script, size=(140, 34))

    def test_a_print_that_cannot_be_drawn_says_so_and_the_rest_goes_on(self):
        class Broken:
            def __rich_console__(self, console, options):
                raise ValueError("no")

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            core.term.console.print(Broken())
            core.term.console.print("still here")
            await pilot.pause(0.1)
            rows = [str(e.render()) for e in view.transcript.query(tv._Entry)]
            self.assertIn("could not be drawn: ValueError", rows[-2])
            self.assertIn("still here", rows[-1])
            self.assertTrue(view.app.is_running)

        with sandbox():
            sitting(waiting(None), script)


class BoxTests(unittest.TestCase):
    def test_commands_and_files_are_suggested_and_tab_or_a_click_completes(self):
        got = {}

        def session():
            got["first"] = ui.view.SCREEN.read_input()
            got["second"] = ui.view.SCREEN.read_input()
            ui.view.SCREEN.read_input()

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            await pilot.press("/", "h", "e")
            suggest = view.suggest
            self.assertTrue(suggest.display)
            self.assertEqual([value for value, _, _ in suggest.items], ["/help"])
            self.assertIsNone(suggest.index)                    # nothing is chosen for the user
            await pilot.press("tab")
            self.assertEqual(view.input_buf.text, "/help")
            self.assertFalse(suggest.display)                   # typed in full: nothing left to suggest
            await pilot.press("ctrl+c", "/", "enter")           # Enter with nothing highlighted sends what was typed
            await until(pilot, view, lambda: got.get("first") == "/")
            await until(pilot, view, lambda: view.mode == "input")
            await pilot.press(*"see @no")
            self.assertEqual([value for value, _, _ in suggest.items], ["notes.txt"])
            await pilot.press("down", "enter")                  # Enter on a highlighted one completes; it does not send
            self.assertEqual(view.input_buf.text, "see @notes.txt")
            self.assertEqual(view.mode, "input")
            await pilot.press("enter")
            await until(pilot, view, lambda: got.get("second") == "see @notes.txt")
            await until(pilot, view, lambda: view.mode == "input")
            await pilot.press("/", "s")
            self.assertGreater(len(suggest.items), 1)
            first = suggest.items[0][0]
            await pilot.click(suggest, offset=(3, 0))
            await until(pilot, view, lambda: view.input_buf.text == first)   # one pause is not always enough for the click to land
            self.assertTrue(view.input_buf.text.startswith("/s"))
            await pilot.press("escape")
            self.assertFalse(suggest.display and suggest.index is not None)

        with sandbox() as (ws, _):
            with open(os.path.join(ws, "notes.txt"), "w") as f:
                f.write("x")
            sitting(session, script)

    def test_earlier_messages_come_back_with_up_and_the_file_keeps_its_first_format(self):
        got = []

        def session():
            for _ in range(3):
                got.append(ui.view.SCREEN.read_input())

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            await pilot.press("up")
            self.assertEqual(view.input_buf.text, "from the other view\nsecond line")
            await pilot.press("up", "up")                       # the oldest: Up stays there
            self.assertEqual(view.input_buf.text, "older")
            await pilot.press("down", "down", "down")
            self.assertEqual(view.input_buf.text, "")
            await pilot.press(*"draft", "up", "down")
            self.assertEqual(view.input_buf.text, "draft")      # what was being typed is kept
            await pilot.press("enter")
            await until(pilot, view, lambda: len(got) == 1 and view.mode == "input")
            await pilot.press("up")
            self.assertEqual(view.input_buf.text, "draft")
            await pilot.press("ctrl+c")

        with sandbox() as (_, home):
            path = os.path.join(home, "history")
            with open(path, "w", encoding="utf-8", newline="\n") as f:   # as the first full-screen view wrote it
                f.write("\n# 2026-01-05 09:00:00.000000\n+older\n\n# 2026-01-05 09:01:00.000000\n+from the other view\n+second line\n")
            sitting(session, script)
            self.assertEqual(tv._History(path).entries[-1], "draft")
            with open(path, "rb") as f:
                self.assertNotIn(b"\r", f.read())                  # also on Windows, where a text file gets them unasked

    def test_ctrl_v_pastes_the_clipboard_as_text_and_never_sends(self):
        clip = {"text": "first line\r\nsecond\x07 line\n"}

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            await pilot.press("a", "ctrl+v")
            self.assertEqual(view.input_buf.text, "afirst line\nsecond line\n")   # control characters are dropped
            self.assertEqual(view.mode, "input")
            await pilot.press("ctrl+c")
            clip["text"] = "x" * (tv.MAX_PASTE_CHARS + 50)
            await pilot.press("ctrl+v")
            self.assertEqual(len(view.input_buf.text), tv.MAX_PASTE_CHARS)
            self.assertIn("Pasted the first 100,000 characters", shown(view, "#hints"))
            await pilot.press("ctrl+c")
            clip["text"] = None
            await pilot.press("ctrl+v")
            self.assertIn("Could not read the clipboard", shown(view, "#hints"))
            await pilot.press("z")                               # the note goes with the next key
            self.assertNotIn("Could not read", shown(view, "#hints"))

        with sandbox(), mock.patch.object(toolset.desktop, "_clipboard_text_raw", lambda: clip["text"]):
            sitting(waiting(None), script)

    def test_text_the_terminal_pastes_is_text_in_the_box_and_an_enter_in_a_burst_is_a_new_line(self):
        from textual import events
        got = []

        def session():
            got.append(ui.view.SCREEN.read_input())

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            view.composer.post_message(events.Paste("two\r\nlines\x1b[31m"))
            await pilot.pause(0.05)
            self.assertEqual(view.input_buf.text, "two\nlines[31m")
            self.assertEqual(got, [])
            await pilot.press("ctrl+c")
            with mock.patch.object(tv, "PASTE_GAP_SECONDS", 5):    # keys arriving faster than anyone types
                await pilot.press("a", "enter", "b")
            self.assertEqual(view.input_buf.text, "a\nb")
            self.assertEqual(got, [])
            await pilot.press("enter")
            await until(pilot, view, lambda: got == ["a\nb"])

        with sandbox():
            sitting(session, script)

    def test_a_click_elsewhere_does_not_take_typing_away_from_the_box(self):
        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            core.term.console.print("some text")
            await pilot.pause(0.05)
            await pilot.click("#transcript")
            await pilot.click("#bar")
            await pilot.press("h", "i")
            self.assertEqual(view.input_buf.text, "hi")

        with sandbox():
            sitting(waiting(None), script)


class MouseTests(unittest.TestCase):
    def test_selected_text_is_copied_by_ctrl_c_which_then_does_not_interrupt(self):
        copied, seen = [], {}

        def session():
            core.term.console.print("alpha beta gamma")
            try:
                ui.view.SCREEN.read_input()
            except KeyboardInterrupt:
                seen["interrupted"] = True
                ui.view.SCREEN.read_input()

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            await pilot.pause(0.05)
            entry = list(view.transcript.query(tv._Entry))[0]
            await pilot.mouse_down(entry, offset=(0, 0))
            await pilot.hover(entry, offset=(9, 0))
            await pilot.mouse_up(entry, offset=(9, 0))
            await pilot.pause(0.05)
            self.assertEqual(view.app.screen.get_selected_text(), "alpha beta")
            await pilot.press("ctrl+c")
            self.assertEqual(copied, ["alpha beta"])
            self.assertNotIn("interrupted", seen)
            self.assertIn("Copied.", shown(view, "#hints"))
            self.assertFalse(view.app.screen.get_selected_text())
            await pilot.press("ctrl+c")                          # nothing selected now: the usual meaning
            await until(pilot, view, lambda: seen.get("interrupted"))

        with sandbox(), mock.patch.object(toolset.desktop, "_set_clipboard_text", lambda value: copied.append(value)):
            sitting(session, script)

    def test_a_click_on_a_choice_takes_it_but_not_in_the_first_moment(self):
        answers = []

        def session():
            for _ in range(2):
                answers.append(ui.widgets._ask_menu("Pick one", [("a", "First"), ("b", "Second"), ("c", "Third")]))

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "menu" and len(view.card.query(tv._Choice)) == 3)
            await pilot.pause(0.1)
            choices = list(view.card.query(tv._Choice))
            self.assertTrue(view.card.query_one("#card-choices").has_class("across"))   # short answers sit side by side
            with mock.patch.object(tv, "CLICK_GRACE_SECONDS", 60):
                await pilot.click(choices[1])                    # the question may have appeared under the pointer
                await pilot.pause(0.05)
                self.assertEqual((view.mode, view._request["index"]), ("menu", 1))
                self.assertTrue(choices[1].has_class("current"))
                await pilot.click(choices[1])                    # the highlighted one: that is meant
            await until(pilot, view, lambda: answers == ["b"])
            # the second question's own answers, where they will stay: a click goes to where an answer is at that
            # moment, and the card is still being laid out when the question has only just been asked
            fresh = lambda: [c for c in view.card.query(tv._Choice) if c not in choices and c.region.width]
            await until(pilot, view, lambda: view.mode == "menu" and len(fresh()) == 3)
            where = None
            while where != [c.region for c in fresh()]:
                where = [c.region for c in fresh()]
                await pilot.pause(0.05)
            await pilot.click(fresh()[2])
            await until(pilot, view, lambda: answers == ["b", "c"])

        with sandbox():
            sitting(session, script)

    def test_a_long_list_runs_down_with_notes_for_the_highlighted_choice(self):
        answers = []
        options = [(str(n), f"Conversation number {n} " + "with a long name " * 3) for n in range(1, 31)]

        def session():
            answers.append(ui.widgets._ask_menu("Go back to which?", options, index=0, notes={"3": "three lines\nabout it"}))

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "menu" and len(view.card.query(tv._Choice)) == 30)
            holder = view.card.query_one("#card-choices")
            self.assertFalse(holder.has_class("across"))
            self.assertLessEqual(holder.size.height, 10)
            await pilot.press("down", "down")
            self.assertIn("three lines\nabout it", shown(view, "#card-notes"))
            await pilot.press("up", "up", "up")                  # around the top to the last one
            self.assertEqual(view._request["index"], 29)
            await pilot.pause(0.05)
            last = list(view.card.query(tv._Choice))[-1]
            self.assertTrue(holder.region.contains_region(last.region))   # the highlight is scrolled into view
            await pilot.press("enter")
            await until(pilot, view, lambda: answers == ["30"])

        with sandbox():
            sitting(session, script)

    def test_v_shows_every_change_only_where_that_is_offered(self):
        answers = []

        def session():
            answers.append(ui.widgets._ask_menu("Proceed?", [("y", "Yes"), ("n", "No")]))
            answers.append(ui.widgets._ask_menu("Proceed?", [("y", "Yes"), ("n", "No")], allow_view=True))

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "menu")
            await pilot.press("v")
            await pilot.pause(0.05)
            self.assertEqual(answers, [])
            await pilot.press("ctrl+c")                          # Ctrl+C backs out of a question, like Esc
            await until(pilot, view, lambda: answers == [None] and view.mode == "menu")
            self.assertIn("see every change", shown(view, "#hints"))
            await pilot.press("v")
            await until(pilot, view, lambda: answers == [None, "view"])

        with sandbox():
            sitting(session, script)

    def test_the_right_button_copies_a_selection_or_else_pastes(self):
        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            await pilot.mouse_down("#transcript", button=3)
            await pilot.pause(0.05)
            self.assertEqual(view.input_buf.text, "from the clipboard")

        with sandbox(), mock.patch.object(toolset.desktop, "_clipboard_text_raw", lambda: "from the clipboard"):
            sitting(waiting(None), script)

    def test_with_the_mouse_off_the_console_keeps_it(self):
        with sandbox():
            core.config._update_config(mouse=False)
            view = tv._TextualView()
            self.assertFalse(view.mouse)
            ran = {}
            with mock.patch.object(tv._ViewApp, "run", lambda app, **kw: ran.update(kw)):
                view.run(lambda: None)
            self.assertEqual(ran, {"mouse": False})


class SidePanelTests(unittest.TestCase):
    def setUp(self):
        self.activity = {k: list(v) for k, v in security.checkpoints._ACTIVITY.items()}

    def tearDown(self):
        toolset.plan.set_tasks([])
        toolset.notes.set_pad({})
        security.checkpoints._ACTIVITY.update(self.activity)

    def test_it_shows_what_there_is_and_hides_when_empty_narrow_or_switched_off(self):
        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            self.assertIsNone(shown(view, "#side"))             # nothing to show: the conversation has the width
            full = view.body_size()[0]
            toolset.plan.set_tasks([{"text": "Read the tracker", "status": "done"}, {"text": "Sum it up", "status": "in_progress"}])
            toolset.notes.set_pad({"Funding": "approved 17 Nov"})
            security.checkpoints._ACTIVITY["using"] = [os.path.join("work", "tracker.xlsx")]
            view.invalidate()
            await pilot.pause(0.1)
            self.assertIsNotNone(shown(view, "#side"))
            self.assertEqual(view.body_size()[0], full - tv.SIDE_PANEL_WIDTH - 1)
            self.assertIn("PROGRESS · 1 OF 2", shown(view, "#side-progress"))
            self.assertIn("✓ Read the tracker", shown(view, "#side-progress"))
            self.assertIn("EUSTACE'S NOTES\n Funding\n approved 17 Nov", shown(view, "#side-notes"))
            self.assertIn("USING\n tracker.xlsx", shown(view, "#side-files"))
            self.assertIsNone(shown(view, "#side-todos"))       # a part with nothing in it takes no room
            self.assertNotIn("to do", shown(view, "#bar"))
            await pilot.press("ctrl+b")
            self.assertIsNone(shown(view, "#side"))
            self.assertFalse(view.side_shown())
            await pilot.press("ctrl+b")
            self.assertIsNotNone(shown(view, "#side"))
            await pilot.resize_terminal(90, 34)
            await until(pilot, view, lambda: not view._holding)
            await pilot.pause(0.1)
            self.assertIsNone(shown(view, "#side"))             # too narrow
            self.assertFalse(view.side_fits())

        with sandbox():
            sitting(waiting(None), script, size=(130, 34))

    def test_a_heading_folds_its_part_and_an_item_of_the_list_is_ticked_by_a_click(self):
        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            toolset.todo.change_todos("add", texts=["Call Greer back", "Send the SOW to contracting, with the drawings and the two quotes attached"])
            toolset.plan.set_tasks([{"text": "Read the tracker", "status": "in_progress"}])
            view.started = True
            view.invalidate()
            await pilot.pause(0.1)
            self.assertIn("YOUR LIST · 2 TO DO", shown(view, "#side-todos"))
            progress = view._part("#side-progress")
            await pilot.click(progress, offset=(3, 1))          # its heading
            await pilot.pause(0.05)
            self.assertEqual(shown(view, "#side-progress").strip(), "PROGRESS · 0 OF 1 ▸")
            await pilot.click(progress, offset=(3, 1))
            await pilot.pause(0.05)
            self.assertIn("Read the tracker", shown(view, "#side-progress"))
            todos = view._part("#side-todos")
            await pilot.click(todos, offset=(5, 4))             # the second row of the second item
            await pilot.pause(0.1)
            self.assertEqual([t["done"] for t in toolset.todo.todo_items()], [False, True])
            self.assertIn("YOUR LIST · 1 TO DO", shown(view, "#side-todos"))
            self.assertIn("Your list ·", view.plain_text())     # said in the conversation, with how to take it back
            await pilot.click(todos, offset=(5, 3))
            await pilot.pause(0.1)
            self.assertEqual([t["done"] for t in toolset.todo.todo_items()], [False, False])

        with sandbox():
            sitting(waiting(None), script, size=(130, 34))

    def test_the_edge_is_dragged_to_a_new_width_which_is_kept_and_only_drawn_on_release(self):
        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            toolset.plan.set_tasks([{"text": "Read the tracker", "status": "in_progress"}])
            view.invalidate()
            await pilot.pause(0.1)
            divider, side = view._part("#divider"), view._part("#side")
            self.assertEqual(side.size.width, 32)
            at = divider.region.x
            await pilot.mouse_down(divider)
            await pilot.hover(offset=(at - 10, 5))
            await pilot.pause(0.05)
            self.assertEqual(side.size.width, 32)               # only the line has moved so far
            self.assertEqual(divider.styles.offset.x.value, -10)
            await pilot.mouse_up(offset=(at - 10, 5))
            await pilot.pause(0.1)
            self.assertEqual((view.side_width, side.size.width), (42, 42))
            self.assertEqual(core.config._read_config()["side_width"], 42)
            self.assertIn("━" * 40, shown(view, "#side-progress"))   # the parts are drawn for the new width
            at = divider.region.x
            await pilot.mouse_down(divider)
            await pilot.hover(offset=(at + 30, 5))               # never narrower than the notes and charts are made for
            await pilot.mouse_up(offset=(at + 30, 5))
            await pilot.pause(0.1)
            self.assertEqual(view.side_width, 32)
            self.assertEqual(tv._TextualView().side_width, 32)

        with sandbox():
            sitting(waiting(None), script, size=(140, 34))
        self.assertEqual(tv.SIDE_PANEL_WIDTH, 32)

    def test_the_rows_for_notes_follow_the_window_as_in_the_other_view(self):
        with sandbox():
            view = tv._TextualView()
            with mock.patch.object(tv._TextualView, "_size", lambda self: tv._Size(120, 30)):
                self.assertTrue(view.side_fits())
                rows = view.side_note_rows()
                toolset.plan.set_tasks([{"text": "One", "status": "pending"}, {"text": "Two", "status": "pending"}])
                self.assertEqual(view.side_note_rows(), rows - 5)   # blank, heading, the bar and two steps


class ThemeAndChoiceTests(unittest.TestCase):
    def test_ctrl_t_changes_the_colors_and_the_choice_is_kept(self):
        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            core.term.console.print("[cyan]colored[/cyan]")
            await pilot.pause(0.05)
            entry = list(view.transcript.query(tv._Entry))[-1]
            self.assertEqual(entry.render().spans[0].style.color.name, ui.theme.THEME["cyan"])
            await pilot.press("ctrl+t")
            await pilot.pause(0.05)
            self.assertEqual(view.app.theme, "eustace-light")
            self.assertEqual(entry.render().spans[0].style.color.name, tv.LIGHT["cyan"])
            self.assertEqual(core.config._read_config()["theme"], "light")
            self.assertTrue(tv._TextualView().palette.light)     # the next start is light too
            await pilot.press("ctrl+t")
            self.assertEqual(core.config._read_config()["theme"], "soft")

        with sandbox():
            sitting(waiting(None), script)

    def test_the_textual_view_is_the_one_shown_without_the_window_and_the_plain_prompt_when_it_cannot_load(self):
        # on a PC where the window in Edge cannot be shown (it is the first choice since 3.0.0: tests/test_window.py)
        with sandbox(), mock.patch.dict(os.environ, {"EUSTACE_VIEW": ""}), mock.patch.dict(ui.view._TEXTUAL, {"failed": None}), \
                mock.patch.dict(ui.view._WINDOW, {"failed": "Microsoft Edge was not found on this PC.", "told": True}):
            self.assertIs(ui.view._view_class(), tv._TextualView)
            core.config._update_config(view="classic")
            self.assertIs(ui.view._view_class(), tv._TextualView)        # 3.8.0: the classic screen is retired; its name means this one
            self.assertEqual(ui.view.view_wanted(), "textual")
            core.config._update_config(view="something else")
            self.assertIs(ui.view._view_class(), tv._TextualView)

            def blocked(name):
                raise ImportError("blocked by application control")
            with mock.patch.object(ui.view.importlib, "import_module", blocked):
                self.assertIsNone(ui.view._view_class())                 # no view at all: Eustace is the plain typed prompt
            self.assertIn("blocked by application control", ui.view._TEXTUAL["failed"])
            self.assertIsNone(ui.view._view_class())                     # not tried again at every question
            self.assertFalse(ui.widgets._ui_enabled())
            with open(security.guard.AUDIT_LOG_PATH, encoding="utf-8") as f:
                self.assertIn("view_fallback", f.read())
            # and the person is told, once, at the prompt they got instead: nobody has to guess what they are looking at
            self.assertFalse(ui.view._TEXTUAL["told"])
            ran = []
            ui.view._run_fullscreen(lambda: ran.append(ui.view.SCREEN))
            self.assertEqual(ran, [None])                                # the session still runs, with no view
            said = core.term.console.file.getvalue()
            self.assertIn("plain prompt", said)
            self.assertIn("blocked by application control", said)
            self.assertEqual(ui.view._fallback_notice(), "")
        with mock.patch.dict(ui.view._TEXTUAL, {"failed": None, "told": False}):
            self.assertEqual(ui.view._fallback_notice(), "")             # nothing to say where Textual loaded

    def test_help_lists_the_keys_of_the_view_that_is_running(self):
        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            ui.commands._cmd_help({}, "")
            await pilot.pause(0.05)
            said = view.plain_text()
            for words in ("Ctrl+T", "Drag across text, then Ctrl+C", "Ctrl+J, or \\ at the end", "Ctrl+B", '"view": "textual"'):
                self.assertIn(words, said)
            self.assertNotIn("Shift while dragging", said)

        with sandbox():
            sitting(waiting(None), script, size=(160, 60))


class PackagingTests(unittest.TestCase):
    def test_textual_is_pinned_and_nothing_it_brings_is_compiled(self):
        """Compiled modules are what application control blocks."""
        with open(os.path.join(REPO, "pyproject.toml"), encoding="utf-8") as f:
            pinned = re.search(r'^\s*"textual==([\d.]+)",\s*$', f.read(), re.M)
        self.assertIsNotNone(pinned)
        self.assertEqual(importlib.metadata.version("textual"), pinned.group(1))
        seen, todo = set(), ["textual"]
        while todo:
            name = todo.pop()
            key = re.sub(r"[-_.]+", "-", name).lower()
            if key in seen or key == "rich":
                continue
            seen.add(key)
            dist = importlib.metadata.distribution(name)
            compiled = [str(p) for p in dist.files or [] if str(p).lower().endswith((".pyd", ".so", ".dll"))]
            with self.subTest(package=name):
                self.assertEqual(compiled, [])
            for requirement in dist.requires or []:
                if "extra ==" in requirement and "linkify" not in requirement:
                    continue                                     # an extra Eustace does not ask for (syntax: tree-sitter)
                todo.append(re.split(r"[\s;<>=!~\[(]", requirement, maxsplit=1)[0])
        self.assertGreaterEqual(seen, {"textual", "markdown-it-py", "mdit-py-plugins", "platformdirs", "pygments", "typing-extensions", "linkify-it-py"})

    def test_the_box_does_not_reach_for_tree_sitter(self):
        import sys
        self.assertFalse([name for name in sys.modules if name.startswith("tree_sitter")])


if __name__ == "__main__":
    unittest.main()
