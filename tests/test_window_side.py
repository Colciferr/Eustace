"""Beside the conversation in the Edge window (eustace/ui/window_view.py): the side panel (the plan, Eustace's
notes, the files of the request, the user's list) and the preview pane, as the page is given them and as it may
ask for them to change."""

import http.client
import json
import os
import shutil
import unittest
from unittest import mock

import openpyxl

from _harness import ScriptedClient, RecordingApproval, sandbox
from test_preview import deck, document, workbook
from test_window import WindowCase, wv
from eustace import core, security, toolset, ui


class BesideCase(WindowCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(wv, "PREVIEW_POLL_SECONDS", 0.05)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.empty)
        self.empty()

    def empty(self):
        toolset.plan.set_tasks([])
        toolset.notes._PAD.clear()
        security.checkpoints._ACTIVITY.update(using=[], changed=[])
        ui.preview.reset()

    def sitting(self, script):
        """Runs script(view) as the session would, with the view in ui.view.SCREEN, then waits for /exit."""
        def work(view):
            plain = core.term.console
            ui.view.SCREEN, core.term.console = view, view.console
            try:
                script(view)
                while view.read_input().strip() != "/exit":
                    pass
            finally:
                ui.view.SCREEN, core.term.console = None, plain
        return self.start(work)

    def get(self, view, what):
        conn = http.client.HTTPConnection("127.0.0.1", view.server.server_port, timeout=10)
        conn.request("GET", f"/{view.server.key}/{what}")
        response = conn.getresponse()
        body = response.read()
        conn.close()
        return response.status, (json.loads(body) if response.status == 200 else None)

    def leave(self, page):
        page.post("send", {"text": "/exit"})
        self.ended()


class SidePanelTests(BesideCase):
    def test_the_panel_says_the_plan_the_notes_the_files_and_the_list(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()) as (ws, _):
            def script(view):
                toolset.plan.set_tasks([{"text": "Read the tracker", "status": "done"}, {"text": "Update <b>it</b>", "status": "in_progress"}])
                toolset.notes._PAD["Findings"] = "- the quote ends 8 Jan\n- <script>alert(1)</script>"
                security.checkpoints._ACTIVITY["using"] += [os.path.join(ws, "PROJECT.md"), os.path.join(ws, "Tracker.xlsx")]
                security.checkpoints._ACTIVITY["changed"] += [(os.path.join(ws, "Brief.pptx"), True), (os.path.join(ws, "note.txt"), False)]
                toolset.todo.change_todos("add", texts=["Call Mr. Brandt", "Book room 210"])
                view.invalidate()
            view, page = self.sitting(script)
            side = page.until(lambda s: s["side"] and s["side"]["todos"], "the side panel")["side"]
            self.assertEqual(side["tasks"], [{"text": "Read the tracker", "status": "done"}, {"text": "Update <b>it</b>", "status": "in_progress"}])
            self.assertEqual(side["notes"], [{"name": "Findings", "text": "- the quote ends 8 Jan\n- <script>alert(1)</script>"}])   # text: the page never makes HTML of it
            self.assertEqual(side["using"], [{"at": 0, "name": "PROJECT.md", "see": False}, {"at": 1, "name": "Tracker.xlsx", "see": True}])
            self.assertEqual(side["changed"], [{"at": 0, "name": "Brief.pptx", "new": False, "see": True}, {"at": 1, "name": "note.txt", "new": True, "see": False}])
            self.assertEqual(side["todos"], [{"n": 1, "text": "Call Mr. Brandt", "done": False}, {"n": 2, "text": "Book room 210", "done": False}])
            self.assertTrue(view.side_shown())
            self.assertIsNone(page.state["pane"])
            self.leave(page)

    def test_a_click_on_an_item_of_the_list_ticks_it_and_another_opens_it_again(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            def script(view):
                toolset.todo.change_todos("add", texts=["Call Mr. Brandt", "Book room 210"])
                view.invalidate()
            view, page = self.sitting(script)
            page.until(lambda s: s["side"] and len(s["side"]["todos"]) == 2)
            self.assertEqual(page.post("todo", {"n": 2, "done": True}), 200)
            page.until(lambda s: s["side"]["todos"][1]["done"], "the tick")
            self.assertIn("Your list", view.plain_text())                      # said in the conversation, as a typed /todo is
            said = view.plain_text()
            self.assertEqual(page.post("todo", {"n": 2, "done": True}), 200)   # the same click twice (two pages, a slow one) changes nothing more
            self.assertEqual(view.plain_text(), said)
            self.assertEqual(page.post("todo", {"n": 2, "done": False}), 200)
            page.until(lambda s: not s["side"]["todos"][1]["done"], "the item opened again")
            for bad in ({"n": 3, "done": True}, {"n": 0, "done": True}, {"n": "1", "done": True}, {"n": 1}, {"n": True, "done": True}, {"n": 1, "done": "yes"}):
                self.assertEqual(page.post("todo", bad), 400, bad)
            self.assertEqual([t["done"] for t in toolset.todo.todo_items()], [False, False])
            self.leave(page)

    def test_a_narrow_window_or_the_panel_switched_off_has_no_side_column(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            def script(view):
                toolset.plan.set_tasks([{"text": "One step", "status": "pending"}])
                view.invalidate()
            view, page = self.sitting(script)
            page.until(lambda s: s["side"])
            self.assertEqual(page.state["side_min"], wv.SIDE_MIN_PIXELS)
            page.post("size", {"columns": 80, "width": wv.SIDE_MIN_PIXELS - 1, "height": 800, "side": True})
            page.until(lambda s: s["side"] is None, "the panel gone from a narrow window")
            self.assertFalse(view.side_fits() or view.side_shown())
            page.post("size", {"columns": 80, "width": 1400, "height": 800, "side": True})
            page.until(lambda s: s["side"])
            page.post("size", {"width": 1400, "height": 800, "side": False})   # Panel, at the top (Ctrl+B)
            page.until(lambda s: s["side"] is None, "the panel switched off")
            self.assertFalse(view.side_fits())
            self.assertEqual(view.columns, 80)                                 # a size without columns leaves the conversation's width alone
            for bad in ({"width": "wide", "height": 800}, {"width": -5, "height": 800}, {"width": float("inf"), "height": 5}, {"width": True, "height": True}):
                page.post("size", bad)
            self.assertEqual(view.pixels, (1400, 800))
            self.leave(page)

    def test_nothing_to_show_means_no_panel_and_the_first_message_brings_a_finished_list(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            view, page = self.sitting(lambda view: None)
            page.until(lambda s: s["mode"] == "input")
            self.assertIsNone(page.state["side"])
            self.assertTrue(view.side_fits())
            self.assertFalse(view.side_shown())
            toolset.todo.change_todos("add", texts=["Done already"])
            toolset.todo.change_todos("done", numbers=[1])
            view.invalidate()
            page.until(lambda s: s["side"] is None, "no panel for a finished list")   # on the start screen a list with nothing left to do stays away
            page.post("send", {"text": "hello"})
            page.until(lambda s: s["side"] and s["side"]["todos"], "the list after the first message")
            self.leave(page)

    def test_a_small_chart_is_drawn_in_the_conversation_too_and_an_earlier_one_in_the_notes_is_still_drawn(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            said = []
            small = dict(type="bar", title="Spend by line", labels=["Cabling", "Circuit"], values=[48750, 3200], unit="$")

            def script(view):
                spec = toolset.charts.chart_spec(type="line", title="From before", labels=["a", "b"], values=[1, 2])[0]
                toolset.charts._chart_into_pad(toolset.notes._PAD, spec)        # as a conversation saved by an earlier version brings back
                said.append(toolset.charts.chart(**small))
            view, page = self.sitting(script)
            state = page.until(lambda s: any(i["kind"] == "chart" for i in s["items"]) and s["side"] and s["side"]["notes"], "the chart in the conversation")
            self.assertTrue(said[0].startswith(toolset.charts.CHART_SHOWN), said[0])
            drawn = [i for i in state["items"] if i["kind"] == "chart"][0]["data"]
            self.assertEqual((drawn["type"], drawn["unit"], drawn["labels"]), ("bar", "$", ["Cabling", "Circuit"]))
            self.assertEqual(drawn["series"], [{"name": "", "values": [48750, 3200]}])     # the numbers themselves: the page draws the shapes
            note = state["side"]["notes"][0]
            self.assertEqual((note["name"], note["chart"]["type"]), ("From before", "line"))
            self.assertIn("function drawChart(", wv.PAGE)
            self.leave(page)

    def test_the_page_draws_every_kind_of_chart_there_is(self):
        drawing = wv.PAGE[wv.PAGE.index("function drawChart("):wv.PAGE.index("function chartWidth(")]
        for kind in toolset.charts.CHART_TYPES:   # a kind the tool takes and the page does not know would be an empty picture
            self.assertIn(f'd.type === "{kind}"', drawing, kind)

    def test_a_chart_too_large_for_the_panel_is_a_drawn_item_in_the_conversation(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            said = []
            big = dict(type="bar", title="Spend by office", labels=[f"Office number {n}" for n in range(14)], values=list(range(14)))

            def script(view):
                said.append(toolset.charts.chart(**big))
            view, page = self.sitting(script)
            state = page.until(lambda s: any(i["kind"] == "chart" for i in s["items"]), "the chart in the conversation")
            self.assertTrue(said[0].startswith(toolset.charts.CHART_SHOWN))
            item = [i for i in state["items"] if i["kind"] == "chart"][0]
            self.assertEqual((item["data"]["type"], item["data"]["title"], len(item["data"]["labels"])), ("bar", "Spend by office", 14))
            self.assertEqual(item["data"]["series"][0]["values"], list(range(14)))
            self.assertIn("Spend by office\n", view.plain_text())                 # a copy of the conversation holds the chart as text
            self.assertIn("Office number 13", view.plain_text())
            self.assertFalse(state["side"] and state["side"]["notes"])
            self.leave(page)

    def test_hidden_notes_say_how_to_bring_them_back(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            def script(view):
                toolset.notes._PAD["Findings"] = "one"
                view.invalidate()
            with mock.patch.object(toolset.notes, "pad_hidden", lambda: True):
                view, page = self.sitting(script)
                side = page.until(lambda s: s["side"])["side"]
                self.assertEqual((side["notes"], side["notes_hidden"]), ([], True))
                self.leave(page)


class PreviewPaneTests(BesideCase):
    def changed_workbook(self, ws):
        before = workbook(os.path.join(ws, "before.xlsx"))
        path = os.path.join(ws, "Tracker.xlsx")
        shutil.copy(before, path)
        wb = openpyxl.load_workbook(path)
        wb["Tracker"]["D6"] = "Done"
        wb["Tracker"]["H9"] = "A remark with nothing to its right, which runs on past the last column"
        wb["Contacts"]["A2"] = "Mr. Greer"
        wb.save(path)
        return path, before

    def test_a_changed_workbook_comes_up_as_a_table_with_its_changes_marked(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()) as (ws, _):
            path, before = self.changed_workbook(ws)
            view, page = self.sitting(lambda view: ui.preview.watch(path, before))
            pane = page.until(lambda s: s["pane"], "the preview pane")["pane"]
            self.assertTrue(view.side_shown())
            status, data = self.get(view, "preview")
            self.assertEqual((status, data["kind"], data["name"], data["said"]), (200, "sheet", "Tracker.xlsx", "3 cells changed"))
            self.assertEqual(data["tabs"], [["Tracker", True], ["Contacts", True]])               # the hidden sheet is not offered
            sheet = data["sheet"]
            self.assertEqual([letters for letters, _ in sheet["cols"]][:4], ["A", "B", "C", "D"])
            self.assertEqual(sheet["frozen"], 3)
            cells = {(number, sheet["cols"][place][0]): (text, what, fill, span) for number, row in sheet["rows"] for place, text, what, fill, span in row}
            self.assertEqual(cells[(6, "D")][:2], ("Done", 8))                                   # changed by the request
            self.assertEqual(cells[(5, "D")][:2], ("Not started", 0))
            self.assertEqual(cells[(3, "B")][1:3], (2, ["#1f4e78", "#f4f4f4"]))                  # bold, on the workbook's own fill
            self.assertEqual(cells[(4, "E")][:2], ("$1,250.50", 1))                              # a number, as Excel shows it, set right
            self.assertEqual(cells[(12, "E")][1] & 4, 4)                                         # a formula nobody has worked out yet
            self.assertGreater(cells[(1, "A")][3], 1)                                            # the title runs on over the empty cells
            self.assertGreater(sheet["spill"], 0)                                                # and the remark past the last column
            self.assertEqual(sheet["rows"][sheet["first"]][0], 6)
            self.assertEqual(page.post("pane", {"tab": 1}), 200)
            page.until(lambda s: s["pane"] and s["pane"]["v"] != pane["v"], "the other sheet")
            data = self.get(view, "preview")[1]
            self.assertEqual((data["tab"], data["sheet"]["rows"][1][1][0][1:3]), (1, ["Mr. Greer", 8]))
            self.assertEqual(page.post("pane", {"change": True}), 200)                            # back to the first thing changed
            page.until(lambda s: s["pane"]["jumps"] == 1)
            self.assertEqual(self.get(view, "preview")[1]["tab"], 0)
            self.assertEqual(page.post("pane", {"tab": 9}), 200)                                  # no such sheet: it stays
            self.assertEqual(self.get(view, "preview")[1]["tab"], 0)
            for bad in ({}, {"tab": "1"}, {"tab": True}, {"change": 1}, {"show": {"list": "nowhere", "at": 0}}, {"show": {"list": "changed", "at": 0, "name": "x"}}):
                self.assertEqual(page.post("pane", bad), 400, bad)
            self.leave(page)

    def test_the_file_is_read_again_when_it_changes_and_put_away_and_brought_back(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()) as (ws, _):
            path, before = self.changed_workbook(ws)
            view, page = self.sitting(lambda view: ui.preview.watch(path, before))
            first = page.until(lambda s: s["pane"])["pane"]["v"]
            wb = openpyxl.load_workbook(path)
            wb["Tracker"]["D7"] = "Waiting"
            wb.save(path)
            page.until(lambda s: s["pane"] and s["pane"]["v"] != first, "the new reading")
            self.assertEqual(self.get(view, "preview")[1]["said"], "4 cells changed")
            self.assertEqual(page.post("pane", {"off": True}), 200)
            page.until(lambda s: s["pane"] is None, "the pane put away")
            self.assertFalse(ui.preview.preview_wanted())
            self.assertFalse(view.side_shown())
            self.assertEqual(page.post("pane", {"toggle": True}), 200)                            # Ctrl+P
            page.until(lambda s: s["pane"], "the pane back")
            self.assertTrue(ui.preview.preview_wanted())
            page.post("size", {"width": 800, "height": 700, "side": True})
            page.until(lambda s: s["pane"] is None, "no pane in a narrow window")
            self.leave(page)

    def test_a_file_of_the_request_is_shown_by_its_place_and_name_and_no_other_path_is_taken(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()) as (ws, _):
            slides, text = deck(os.path.join(ws, "Brief.pptx")), document(os.path.join(ws, "Report.docx"))

            def script(view):
                security.checkpoints._ACTIVITY["using"] += [text, os.path.join(ws, "PROJECT.md")]
                security.checkpoints._ACTIVITY["changed"] += [(slides, True)]
                view.invalidate()
            view, page = self.sitting(script)
            page.until(lambda s: s["side"] and s["side"]["changed"])
            self.assertEqual(page.post("pane", {"show": {"list": "changed", "at": 0, "name": "Other.pptx"}}), 200)   # the list moved on: nothing is shown
            self.assertEqual(page.post("pane", {"show": {"list": "using", "at": 1, "name": "PROJECT.md"}}), 200)     # not a kind the pane draws
            self.assertEqual(page.post("pane", {"show": {"list": "changed", "at": 0, "name": "Brief.pptx", "path": "C:\\other.pptx"}}), 200)
            page.until(lambda s: s["pane"], "the deck in the pane")
            self.assertEqual(os.path.normcase(ui.preview._WATCH["path"]), os.path.normcase(slides))
            data = self.get(view, "preview")[1]
            self.assertEqual((data["kind"], data["count"], data["tab"], data["changed"]), ("slides", 3, 0, []))
            shapes = data["slide"]["shapes"]
            self.assertEqual([shape["kind"] for shape in shapes], ["title", "text"])
            self.assertEqual(shapes[1]["lines"], [[0, "First point of slide 1", False], [0, "Second point", False]])
            self.assertTrue(shapes[1]["bullets"])
            self.assertEqual(len(shapes[0]["box"]), 4)
            self.assertTrue(all(0 <= part <= 1 for part in shapes[0]["box"]))
            version = page.state["pane"]["v"]
            page.post("pane", {"tab": 2})
            page.until(lambda s: s["pane"]["v"] != version)
            self.assertEqual(self.get(view, "preview")[1]["slide"]["title"], "Slide title 3")
            version = page.state["pane"]["v"]
            self.assertEqual(page.post("pane", {"show": {"list": "using", "at": 0, "name": "Report.docx"}}), 200)
            page.until(lambda s: s["pane"]["v"] != version and self.get(view, "preview")[1]["kind"] == "text", "the document in the pane")
            data = self.get(view, "preview")[1]
            self.assertEqual(data["paragraphs"][:3], [["title", "Trip report", False], ["h1", "Summary", False],
                                                      ["body", "The site survey found two closets without a dedicated circuit.", False]])
            self.leave(page)

    def test_changed_slides_and_paragraphs_are_marked(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()) as (ws, _):
            before = deck(os.path.join(ws, "before.pptx"))
            prs = toolset.slides._open_presentation(before)
            prs.slides[1].placeholders[1].text_frame.paragraphs[1].text = "Second point, changed"
            path = os.path.join(ws, "Brief.pptx")
            prs.save(path)
            shot = ui.preview.load(path)
            ui.preview.PANE.show({"path": path, "shot": shot, "error": "", "changed": ui.preview.changes(ui.preview.load(before), shot), "new": False})
            data = wv.preview_data()
            self.assertEqual((data["said"], data["changed"], data["tab"]), ("1 slide changed", [1], 1))   # the pane went to the changed slide
            self.assertEqual(data["slide"]["shapes"][1]["lines"], [[0, "First point of slide 2", False], [0, "Second point, changed", True]])
            self.assertFalse(data["slide"]["shapes"][1]["all"])
            ui.preview.PANE.show({"path": os.path.join(ws, "gone.docx"), "shot": None, "error": "It could not be drawn (BadZipFile).", "changed": {}, "new": False})
            self.assertEqual(wv.preview_data()["kind"], "error")
            ui.preview.PANE.show(None)
            self.assertEqual(wv.preview_data(), {"kind": "none"})
            json.dumps(data)   # everything the page is given is plain data

    def test_preview_on_no_longer_says_this_screen_cannot_show_it(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()) as (ws, _):
            path = workbook(os.path.join(ws, "Tracker.xlsx"))

            def script(view):
                ui.commands._cmd_preview({}, "off")
                ui.commands._cmd_preview({}, "on")
                ui.commands._cmd_preview({}, "Tracker.xlsx")
            view, page = self.sitting(script)
            page.until(lambda s: s["pane"], "the named file in the pane")
            said = view.plain_text()
            self.assertIn("The preview is on.", said)
            self.assertIn("Showing Tracker.xlsx in the preview.", said)
            self.assertNotIn("cannot show", said)
            self.assertTrue(wv._WindowView.preview)
            self.leave(page)


class PageTests(unittest.TestCase):
    def test_what_a_file_or_a_note_says_is_put_in_as_text(self):
        script = wv.PAGE.split("// ---- beside the conversation:")[1].split("function listen()")[0]
        self.assertNotIn("innerHTML", script)
        self.assertNotIn("outerHTML", script)
        self.assertEqual(script.count("fetch("), 1)
        self.assertIn('fetch(base + "preview")', script)
        self.assertIn('if (S.mode === "input") run("/preview open", true)', script)   # opening a copy is the typed command, with its rules
        for asked in ('post("pane", {tab:', 'post("pane", {change: true})', 'post("pane", {off: true})', 'post("pane", {toggle: true})', 'post("todo", {n:'):
            self.assertIn(asked, script)

    def test_the_side_column_is_beside_the_conversation_only(self):
        self.assertIn("body.side:not(.home) #side{display:flex}", wv.PAGE)
        self.assertIn('<div id="side">', wv.PAGE)


if __name__ == "__main__":
    unittest.main()
