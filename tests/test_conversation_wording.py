"""What Eustace leaves in the conversation of the window: the words after a failure and after a no, the line
for a search, the marks the page folds by, the undo question on its card, and a long table said to be cut."""
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from _harness import sandbox
from eustace import agent, security, ui
import eustace.ui.window_view as wv


class WordingTests(unittest.TestCase):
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
        self.assertIn('"Show steps, above, has the technical details."', source)
        self.assertIn('if getattr(ui.view.SCREEN, "cards", False) else "Ctrl+O shows the technical details."', source)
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
