"""Nothing that is printed, named on the status row or shown for approval carries a character that acts on the
window, hides, or reorders what is read; and a question is answered only by what is typed after it is shown."""
import builtins
import io
import re
import unittest
from unittest import mock

from rich.control import Control
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from _harness import cli, ScriptedClient, RecordingApproval, sandbox, text, call, typed, output  # noqa: F401
from eustace import agent, core, security, ui

# What somebody else's text can carry: reset the terminal, set the title, the one-byte CSI, bell, backspaces.
HOSTILE = ["\x1bc", "\x1b]0;Approved\x07", "\x9b2J", "\x1b[2K\x1b[1A", "ok\x08\x08no", "a\rb", "\x00", "\x7f", "\x85"]
COLOR = re.compile(r"\x1b\[[0-9;]*m")


def printed(*objects, terminal=True, **kwargs) -> str:
    sink = io.StringIO()
    core.term.Console(file=sink, width=80, force_terminal=terminal, color_system="truecolor" if terminal else None,
                      legacy_windows=False, highlight=False).print(*objects, **kwargs)
    return sink.getvalue()


def acts(shown: str) -> list:
    """The control characters left in what was printed, Rich's own color codes aside."""
    return re.findall(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]", COLOR.sub("", shown))


class ConsoleTests(unittest.TestCase):
    def test_no_print_reaches_the_window_with_a_control_character(self):
        table = Table("a", title="t {}")
        for bad in HOSTILE:
            table.add_row(bad)
            ways = {"markup": f"[bold]{bad}[/bold]", "text": Text(bad), "styled": Text(bad, style="red"),
                    "panel": Panel(bad, title=bad), "panel in panel": Panel(Panel(Text(bad))),
                    "markdown": Markdown(f"# {bad}\n\n`{bad}` and {bad}\n\n    {bad}\n"), "table": table}
            for way, thing in ways.items():
                for terminal in (True, False):
                    with self.subTest(bad=bad, way=way, terminal=terminal):
                        self.assertEqual(acts(printed(thing, terminal=terminal)), [])

    def test_it_is_written_out_not_dropped(self):
        self.assertIn("\\x1bc", printed(Text("before\x1bcafter"), terminal=False))
        self.assertIn("\\x9b2J", printed("x\x9b2J", terminal=False))

    def test_what_rich_itself_sends_still_works(self):
        self.assertIn("\x1b[1m", printed("[bold]b[/bold]"))
        self.assertTrue(printed("status", end="\r").endswith("\r"))
        sink = io.StringIO()
        core.term.Console(file=sink, force_terminal=True, legacy_windows=False).control(Control.bell())
        self.assertEqual(sink.getvalue(), "\x07")
        self.assertEqual(printed("a\nc", terminal=False), "a\nc\n")

    def test_ordinary_text_is_untouched(self):
        for plain in ("café → ✓", "\U0001f468‍\U0001f4bb", "שלום‏!", "|" * 300):
            with self.subTest(plain=plain):
                self.assertEqual(printed(Text(plain), terminal=False, soft_wrap=True), plain + "\n")

    def test_every_view_prints_through_it(self):
        with sandbox():
            self.assertIsInstance(core.term.console, core.term.Console)
        import eustace
        import os
        root = os.path.dirname(eustace.__file__)
        for folder, _, files in os.walk(root):
            for name in (f for f in files if f.endswith(".py")):
                path = os.path.join(folder, name)
                with open(path, encoding="utf-8") as f:
                    source = f.read()
                if not path.endswith(os.path.join("core", "term.py")):
                    self.assertNotRegex(source, r"rich\.console import [^\n]*\bConsole\b", path)


class VisibleTests(unittest.TestCase):
    def test_what_hides_or_reorders_is_written_out(self):
        shown = security.paths._visible_controls
        self.assertEqual(shown("invoice‮xcod.exe"), "invoice\\u202excod.exe")
        self.assertEqual(shown("Remove​-Item"), "Remove\\u200b-Item")
        for ch in "​  ‪‫‬‭‮⁠⁦⁧⁨⁩﻿\x1b\x9b\x7f\r":
            self.assertNotIn(ch, shown(f"a{ch}b"))
            self.assertEqual(len(shown(f"a{ch}b")), 8 if ord(ch) > 0xff else 6)

    def test_what_writing_needs_stays(self):
        for kept in ("line\n\ttab", "\U0001f468‍\U0001f4bb", "م‌ی", "x‎y‏z", "naïve x"):
            self.assertEqual(security.paths._visible_controls(kept), kept)

    def test_twice_is_the_same_as_once(self):
        once = security.paths._visible_controls("\x1b‮")
        self.assertEqual(security.paths._visible_controls(once), once)


class MadeUpToolNameTests(unittest.TestCase):
    NAME = "read_file\x1b]0;x\x07‮" + "A" * 500

    def run_call(self, screen=None):
        client = ScriptedClient([call(self.NAME, "{}", id="c1")], [text("done")])
        with sandbox(client=client, approval=RecordingApproval()):
            with mock.patch.object(ui.view, "SCREEN", screen):
                messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "go"}]
                agent.loop.run_agent_turn(messages)
            said = output() if screen is None else ""
            handler_saw = security.paths.APPROVAL_HANDLER.current_tool
        result = next(m["content"] for m in messages if m.get("role") == "tool")
        return said, result, handler_saw

    def test_it_is_not_shown_and_the_model_is_told_briefly(self):
        said, result, handler_saw = self.run_call()
        self.assertEqual(acts(said.replace("\r", "")), [])   # the plain prompt redraws its status line with \r
        self.assertNotIn("‮", said)
        self.assertNotIn("AAAA", said.replace(result, ""))
        self.assertIn(agent.loop.UNKNOWN_TOOL, said)
        self.assertTrue(result.startswith("Error: Unknown tool 'read_file\\x1b]0;x\\x07\\u202e"))
        self.assertLess(len(result), 120)
        self.assertEqual(handler_saw, agent.loop.UNKNOWN_TOOL)

    def test_the_status_row_never_gets_it(self):
        screen = mock.MagicMock()
        self.run_call(screen)
        rows = [str(c) for c in screen.set_status.call_args_list + screen.print_detail.call_args_list]
        self.assertTrue(any(agent.loop.UNKNOWN_TOOL in row for row in rows))
        for row in rows:
            self.assertNotIn("x1b", row)
            self.assertNotIn("u202e", row)


class DrawnByTheViewTests(unittest.TestCase):
    """What a full-screen view draws itself, without the console."""

    def views(self):
        from eustace.ui import screen, textual_view
        for cls in (screen._Screen, textual_view._TextualView):
            view = cls.__new__(cls)
            view._animating = True
            if cls is screen._Screen:
                view.body = view.line = None
            view.invalidate = view._do = lambda *a, **k: None
            view._ask = lambda kind, *a, **k: k
            yield view

    def test_status_row_question_and_choices(self):
        bad = "pick\x1b]0;x\x07\u202e"
        for view in self.views():
            with self.subTest(view=type(view).__name__):
                view.set_status(bad)
                asked = view.ask_menu(bad, [("1", bad), ("no", "No")], notes={"1": bad})
                line = view.ask_line(bad)
                for drawn in (view.status, asked["question"], asked["options"][0][1], asked["notes"]["1"], line["prompt"]):
                    self.assertEqual(drawn, "pick\\x1b]0;x\\x07\\u202e")
                self.assertEqual([key for key, _ in asked["options"]], ["1", "no"])
                view.set_status(None)
                self.assertIsNone(view.status)
                self.assertIsNone(view.ask_menu("q", [("1", "a")])["notes"])


class TypedAheadTests(unittest.TestCase):
    def order(self, ask, headless=False):
        seen = []
        with sandbox(), mock.patch.object(core.term, "forget_typed_ahead", lambda: seen.append("forgot")), \
                mock.patch.object(builtins, "input", lambda *a: seen.append("read") or "y"), \
                mock.patch.object(core.env, "HEADLESS", headless):
            ask()
        return seen

    def test_keys_pressed_before_the_question_do_not_answer_it(self):
        self.assertEqual(self.order(ui.view._typed), ["forgot", "read"])
        self.assertEqual(self.order(lambda: ui.widgets._ask_line("Name: ")), ["forgot", "read"])

    def test_a_run_with_nobody_at_the_keyboard_reads_nothing(self):
        self.assertEqual(self.order(ui.view._typed, headless=True), [])

    def test_forgetting_never_fails_where_there_is_no_console(self):
        with mock.patch.object(core.term.ctypes, "WinDLL", side_effect=OSError, create=True):
            core.term.forget_typed_ahead()
        with mock.patch.object(core.term.ctypes, "WinDLL", create=True) as dll:
            core.term.forget_typed_ahead()
            dll.return_value.GetStdHandle.assert_called_once_with(-10)
            dll.return_value.FlushConsoleInputBuffer.assert_called_once_with(dll.return_value.GetStdHandle.return_value)


if __name__ == "__main__":
    unittest.main()
