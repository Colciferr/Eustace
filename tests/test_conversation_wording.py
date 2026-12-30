"""What Eustace leaves in the conversation of the window: the words after a failure and after a no, the line
for a search, the marks the page folds by, the undo question on its card, and a long table said to be cut."""
import os
import pathlib
import tempfile
import unittest
from rich.panel import Panel
from unittest import mock

from _harness import sandbox
from eustace import agent, core, security, service, toolset, ui
import eustace.ui.window_view as wv


class WordingTests(unittest.TestCase):
    def test_no_credits_left_is_not_called_low(self):
        with sandbox(), mock.patch.dict(service.limits.SERVICE, {"credits_left": 0, "credits_limit": 1000, "credits_reset": None}):
            self.assertEqual(wv._WindowView._bar(mock.Mock())["word"], ["Out of credits", "bad"])
        with sandbox(), mock.patch.dict(service.limits.SERVICE, {"credits_left": 30, "credits_limit": 1000, "credits_reset": None}):
            self.assertEqual(wv._WindowView._bar(mock.Mock())["word"][0], "Low credits")
        self.assertIn('label === "API key" ? text.replace(/^(Checking )?API key /, "$1")', wv.PAGE)   # a row says its label once

    def test_a_list_an_earlier_request_finished_leaves_the_side_panel(self):
        with sandbox(), mock.patch.dict(security.checkpoints._TURN, {"id": 4}):
            toolset.plan.set_tasks([{"text": "a", "status": "done"}, {"text": "b", "status": "done"}])
            self.assertFalse(toolset.plan.finished_earlier())             # finished by the request under way: shown, done
            self.assertEqual(len(wv.side_data()["tasks"]), 2)
            security.checkpoints._TURN["id"] = 5                          # the next request begins
            self.assertTrue(toolset.plan.finished_earlier())
            self.assertEqual(wv.side_data()["tasks"], [])
            toolset.plan.set_tasks([{"text": "a", "status": "done"}, {"text": "c", "status": "in_progress"}])
            security.checkpoints._TURN["id"] = 6
            self.assertEqual(len(wv.side_data()["tasks"]), 2)             # one with work left stays
            toolset.plan.set_tasks([])

    def test_the_side_column_is_kept_from_one_start_to_the_next(self):
        with sandbox():
            self.assertEqual(wv.kept_side(), {"on": True, "side": None, "pane": None, "tech": False})
            self.assertEqual(wv.kept_side({"on": False, "pane": 512.4, "other": 1}), {"on": False, "side": None, "pane": 512, "tech": False})
            self.assertEqual(core.config._read_config()["window_side"], {"on": False, "side": None, "pane": 512, "tech": False})   # the next start reads it
            self.assertEqual(wv._Hub().state["kept"], {"on": False, "side": None, "pane": 512, "tech": False})
            self.assertEqual(wv.kept_side({"side": 99999, "pane": "wide"}), {"on": False, "side": None, "pane": None, "tech": False})   # not a width: the page's own
            core.config._update_config(window_side="nonsense")
            self.assertEqual(wv.kept_side(), {"on": True, "side": None, "pane": None, "tech": False})
        self.assertNotIn("localStorage", wv.PAGE)   # a browser keeps that by address, and the port is new at every start

    def test_a_greeting_is_answered_by_asking_what_to_work_on(self):
        with sandbox():
            with mock.patch.object(agent.projects, "find_projects", lambda: ([], [])):
                fresh = agent.trim.build_system_prompt()
            with mock.patch.object(agent.projects, "find_projects", lambda: ([{"folder": "x"}], [])):
                later = agent.trim.build_system_prompt()
        for prompt in (fresh, later):   # said by Eustace itself, so it holds whatever persona file the user has
            self.assertIn("ask what the user wants to work on", prompt)
        self.assertIn("offer to set up their first project", fresh)
        self.assertNotIn("first project", later)
        with mock.patch.object(agent.projects, "find_projects", side_effect=OSError("unreadable")):
            self.assertEqual(agent.projects.start_section(), agent.projects.GREETING_GUIDANCE)

    def test_the_window_is_sized_to_the_screen(self):
        self.assertEqual(wv.window_arguments(None), ["--window-size=" + wv.WINDOW_SIZE])          # not known: as before
        self.assertEqual(wv.window_arguments((1280, 720)), ["--start-maximized"])               # 1920 by 1080 at 150%
        self.assertEqual(wv.window_arguments((1366, 768)), ["--start-maximized"])
        self.assertEqual(wv.window_arguments((1920, 1080)), ["--window-size=1600,950"])
        self.assertEqual(wv.window_arguments((3840, 2160)), ["--window-size=1600,1040"])
        self.assertLessEqual(wv.SIDE_MIN_PIXELS, 853)                                           # a 1280 window at 150% keeps its side panel

    def test_words_are_set_by_the_page_and_drawings_stay_as_drawn(self):
        from rich.padding import Padding
        from rich.panel import Panel
        prose = lambda *objects, **kwargs: wv._WindowView._prose(mock.Mock(), objects, kwargs)
        self.assertEqual(prose("  [bold]Good morning.[/bold] What do you need done?"), '<span class="bold">Good morning.</span> What do you need done?')
        long = "word " * 80
        self.assertNotIn("\n", prose("  " + long))                                               # no line is broken for a width: the page wraps
        self.assertEqual(prose(Padding("first\nsecond", (0, 2))), "first\nsecond")
        self.assertIsNone(prose(Panel("framed")))
        self.assertIsNone(prose("name      value"))                                             # columns kept apart by spaces
        self.assertIsNone(prose(""))
        self.assertIsNone(prose("unfinished", end=""))
        self.assertIn(".item pre.p{font-family:", wv.PAGE)

    def test_show_steps_is_plain_and_the_raw_details_have_their_own_switch(self):
        self.assertIn("body.tech .item.open .d,body.details.tech .item .d,body.details .item .d.r{display:block}", wv.PAGE)
        self.assertNotIn("\nbody.details .item .d{display:block}", wv.PAGE)
        self.assertIn('post("keep", {tech: box.checked})', wv.PAGE)
        with sandbox():
            self.assertTrue(wv.kept_side({"tech": True})["tech"])
            self.assertFalse(wv.kept_side({"tech": "yes"})["tech"])

    def test_without_its_side_panel_the_window_gets_the_list_as_lines(self):
        view = mock.Mock(cards=True)
        view.side_shown.return_value = False
        said = []
        with sandbox(), mock.patch.object(ui.view, "SCREEN", view), mock.patch.object(core.term.console, "print", lambda *a, **k: said.extend(a)):
            toolset.plan.update_tasks([{"text": "Read the tracker", "status": "done"}, {"text": "Update G-05", "status": "in_progress"}])
            toolset.plan.set_tasks([])
        self.assertEqual(len(said), 1)
        self.assertNotIsInstance(said[0], Panel)
        self.assertIn("Progress: 1 of 2 done", said[0].plain)
        self.assertIn("Update G-05", said[0].plain)

    def test_a_conversation_is_dated_by_the_twelve_hour_clock(self):
        from datetime import datetime
        today = datetime.now().replace(hour=14, minute=5, second=0)
        self.assertEqual(ui.startscreen._session_when({"updated_at": f"{today:%Y-%m-%d %H:%M:%S}"}), "Today 2:05 PM")

    def test_a_search_is_named_by_what_it_looks_for(self):
        said = agent.calls._summarize_args("search_files", {"path": ".", "query": "DP-1187"}, plain=True)
        self.assertIn("DP-1187", said)
        self.assertNotIn("(.)", said)
        self.assertIn("Emails", agent.calls._summarize_args("search_files", {"path": "Emails"}, plain=True))   # no query: where

    def test_a_failure_starts_with_a_capital(self):
        self.assertEqual(agent.loop._sentence("the AI service is busy."), "The AI service is busy.")
        self.assertEqual(agent.loop._sentence(""), "")

    def test_the_window_is_not_told_of_a_key_it_does_not_have(self):
        source = pathlib.Path(agent.loop.__file__).read_text(encoding="utf-8")
        failed = source.split('show_card("error"')[1].split("if partial_reply")[0]
        self.assertLess(failed.index("else:"), failed.index("Ctrl+O shows the technical details."))   # said only where the card is not drawn
        self.assertIn('"Try again"', wv.PAGE)                                                          # the window's card has the way back
        self.assertNotIn("ctrlKey && e.key === \"o\"", wv.PAGE)   # and the page indeed has no Ctrl+O

    def test_a_no_is_said_in_the_words_of_the_question(self):
        said = security.paths.CLIApprovalHandler._not_done
        self.assertEqual([said(kind) for kind in ("write", "shell", "web_search", "outlook")], ["Not saved", "Not run", "Not searched", "Not allowed"])

    def test_a_long_table_is_cut_and_its_whole_length_is_known(self):
        removed = [f"A-{n:02d} | Open | Jordan" for n in range(30)]
        added = [f"A-{n:02d} | Closed | Sam" for n in range(30)]
        shown, whole = security.paths._changed_cells(removed, added), security.paths._changed_cells(removed, added, whole=True)
        self.assertEqual((len(shown), len(whole)), (40, 60))
        self.assertIn("card.cells_more", wv.PAGE)                         # the page says how many are under Show details
        self.assertIn('"cells_more": int(data.get("cells_more") or 0)', pathlib.Path(wv.__file__).read_text(encoding="utf-8"))

    def test_the_page_keeps_its_marks_whatever_font_the_console_has(self):
        with sandbox():
            view = wv._WindowView()
            with mock.patch.dict(ui.star._STAR, {"plain": True}):
                self.assertEqual(ui.status._sym("✓ done"), "√ done")       # what a console without the font is given
                self.assertIn("✓ done", view._drawn(("✓ done",), {})[1])   # the page folds steps by these marks


class UndoQuestionTests(unittest.TestCase):
    def test_undo_asks_on_the_plain_card_and_leaves_nothing_for_the_model(self):
        with sandbox(), tempfile.TemporaryDirectory() as folder:
            kept, made = os.path.join(folder, "PROJECT.md"), os.path.join(folder, "draft.txt")
            for path in (kept, made):
                with open(path, "w", encoding="utf-8") as f:
                    f.write("x")
            manifest = {"files": [{"path": kept, "existed": True}, {"path": made, "existed": False}]}
            handler, seen = security.paths.APPROVAL_HANDLER, {}

            def asked(title, detail_text="", diff_text="", always_ask=False):
                seen.update(handler.context, title=title)
                handler.last_feedback = "typed at the undo question"
                return False

            with mock.patch.object(handler, "request_approval", asked), mock.patch.object(security.checkpoints, "_change_label", lambda m: "this morning"):
                self.assertIsNone(security.checkpoints.revert_turns([("nowhere", manifest)]))
            self.assertEqual(seen["kind"], "undo")
            self.assertEqual(sorted(seen["files"]), [("Project notes", "put back"), ("draft.txt", "removed (Eustace made it)")])
            self.assertIsNone(handler.context)                               # as it was before
            self.assertEqual(handler.last_feedback, "")                      # it reached a later tool's result before
        source = pathlib.Path(security.paths.__file__).read_text(encoding="utf-8")
        self.assertIn('options.append(("no", "No, keep everything"))', source)   # no "tell Eustace what to do instead": nothing read it
        self.assertIn('/undo/i.test(label("yes")) ? "Undo"', wv.PAGE)


if __name__ == "__main__":
    unittest.main()
