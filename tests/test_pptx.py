"""PowerPoint tools: the outline reader, write_pptx and edit_pptx, and what happens when an optional library
cannot be loaded at all."""
import io
import os
import subprocess
import sys
import unittest
import zipfile

from pptx import Presentation
from pptx.util import Inches

from _harness import RecordingApproval, sandbox, typed, output
import importlib
from eustace import security, toolset

SLIDES = [
    {"title": "Quarterly Review", "subtitle": "Plans and Programs"},
    {"title": "Status", "bullets": ["Network refresh", "  Phase 1 complete", "  Phase 2 in work", "Funding"], "notes": "Mention the slip."},
    {"title": "Milestones", "table": [["Item", "Due"], ["Site survey", "14 Nov"], ["Install", "5 Dec"]]},
]


def _png(path: str, size=(400, 200)) -> None:
    from PIL import Image
    Image.new("RGB", size, (30, 90, 160)).save(path)


def _open(path: str):
    return Presentation(path)


def _files(folder: str) -> list[str]:
    """Folder listing without the Zone.Identifier marker (a hidden stream on NTFS, a visible file elsewhere)."""
    return sorted(n for n in os.listdir(folder) if ":" not in n)


class WritePptxTests(unittest.TestCase):
    def test_round_trip_through_the_outline(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            result = toolset.slides.write_pptx("brief", SLIDES)
            self.assertIn("Success", result)
            self.assertTrue(os.path.isfile(os.path.join(ws, "brief.pptx")))
            outline = toolset.files.read_file("brief.pptx")
        self.assertIn("Presentation: 3 slide(s)", outline)
        self.assertIn("--- Slide 1 (layout: Title Slide) ---", outline)
        self.assertIn("--- Slide 2 (layout: Title and Content) ---", outline)
        self.assertIn("--- Slide 3 (layout: Title Only) ---", outline)
        self.assertRegex(outline, r"\[\d+\] .+ \((center )?title\): Quarterly Review")
        self.assertRegex(outline, r"\(subtitle\): Plans and Programs")
        self.assertIn("\n    Network refresh\n      Phase 1 complete\n      Phase 2 in work\n    Funding", outline)
        self.assertIn("[Speaker Notes]: Mention the slip.", outline)
        self.assertIn("(table):\n    Item | Due\n    Site survey | 14 Nov\n    Install | 5 Dec", outline)

    def test_blank_deck_is_widescreen_with_stretched_placeholders(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            toolset.slides.write_pptx("brief.pptx", SLIDES)
            prs = _open(os.path.join(ws, "brief.pptx"))
        self.assertEqual(round(prs.slide_width / prs.slide_height, 3), round(16 / 9, 3))
        title = prs.slides[1].shapes.title
        self.assertGreater(title.width, prs.slide_width * 0.8)
        self.assertLessEqual(title.left + title.width, prs.slide_width)

    def test_bullet_levels_are_real_indent_levels(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            toolset.slides.write_pptx("brief.pptx", SLIDES)
            body = [s for s in _open(os.path.join(ws, "brief.pptx")).slides[1].placeholders if s.placeholder_format.idx == 1][0]
        self.assertEqual([(p.text, p.level) for p in body.text_frame.paragraphs],
                         [("Network refresh", 0), ("Phase 1 complete", 1), ("Phase 2 in work", 1), ("Funding", 0)])

    def test_unused_placeholders_are_removed(self):
        with sandbox(approval=RecordingApproval(default=True)):
            toolset.slides.write_pptx("brief.pptx", [{"title": "Only a title", "layout": "Title and Content"}])
            self.assertNotIn("object", toolset.files.read_file("brief.pptx").split("Slide 1")[1])

    def test_named_layout_and_unknown_layout(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval) as (ws, _):
            toolset.slides.write_pptx("a.pptx", [{"title": "Break", "layout": "section header"}])
            self.assertIn("(layout: Section Header)", toolset.files.read_file("a.pptx"))
            calls = len(approval.calls)
            result = toolset.slides.write_pptx("b.pptx", [{"title": "x", "layout": "No Such Layout"}])
            self.assertIn("no layout named 'No Such Layout'", result)
            self.assertIn("Title and Content", result)
            self.assertEqual(len(approval.calls), calls)
            self.assertFalse(os.path.exists(os.path.join(ws, "b.pptx")))

    def test_bad_slide_descriptions_are_rejected_before_any_prompt(self):
        approval = RecordingApproval(default=True)
        cases = [
            ([], "non-empty list"),
            ("nope", "non-empty list"),
            ([{"title": "x", "colour": "red"}], "unknown field(s): colour"),
            ([{"title": 5}], "'title' must be text"),
            ([{"bullets": "one string"}], "'bullets' must be a list"),
            ([{"table": [[]]}], "'table' must be"),
            (["just text"], "must be an object"),
            ([{"title": "x"}] * (toolset.slides.MAX_PPTX_SLIDES + 1), "more than"),
        ]
        with sandbox(approval=approval) as (ws, _):
            for slides, expect in cases:
                with self.subTest(expect=expect):
                    self.assertIn(expect, toolset.slides.write_pptx("x.pptx", slides))
            self.assertEqual(approval.calls, [])
            self.assertEqual(os.listdir(ws), [])

    def test_image_is_placed_inside_the_slide(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval) as (ws, _):
            _png(os.path.join(ws, "chart.png"))
            result = toolset.slides.write_pptx("img.pptx", [{"title": "Chart", "bullets": ["Up 4%"], "image_path": "chart.png"}])
            self.assertIn("Success", result)
            self.assertIn("chart.png", approval.calls[-1][1])
            prs = _open(os.path.join(ws, "img.pptx"))
        pics = [s for s in prs.slides[0].shapes if s.shape_type is not None and s.shape_type.name == "PICTURE"]
        self.assertEqual(len(pics), 1)
        pic = pics[0]
        self.assertGreaterEqual(pic.left, 0)
        self.assertLessEqual(pic.left + pic.width, prs.slide_width)
        self.assertLessEqual(pic.top + pic.height, prs.slide_height)
        self.assertEqual(round(pic.width / pic.height, 1), 2.0)  # aspect ratio kept

    def test_image_path_follows_the_read_rules(self):
        approval = RecordingApproval(default=False)
        with sandbox(approval=approval) as (ws, home):
            _png(os.path.join(ws, "secret_plan.png"))
            _png(os.path.join(home, "outside.png"))
            with open(os.path.join(ws, "notes.txt"), "w") as f:
                f.write("x")
            self.assertIn("Security Error", toolset.slides.write_pptx("a.pptx", [{"image_path": "secret_plan.png"}]))
            self.assertIn("not found", toolset.slides.write_pptx("a.pptx", [{"image_path": "missing.png"}]))
            self.assertIn("must be one of", toolset.slides.write_pptx("a.pptx", [{"image_path": "notes.txt"}]))
            self.assertEqual(approval.calls, [])
            # outside the workspace: asks first, and that prompt is exempt from approve-all
            self.assertIn("Operation aborted", toolset.slides.write_pptx("a.pptx", [{"image_path": os.path.join(home, "outside.png")}]))
            self.assertEqual(approval.always_ask, [True])
            self.assertEqual(_files(ws), ["notes.txt", "secret_plan.png"])

    def test_preview_shows_every_supplied_string(self):
        approval = RecordingApproval(default=False)
        with sandbox(approval=approval) as (ws, _):
            result = toolset.slides.write_pptx("brief.pptx", SLIDES)
            self.assertIn("Operation aborted", result)
            self.assertEqual(os.listdir(ws), [])
        title, _, diff = approval.calls[0]
        self.assertIn("Create presentation", title)
        for text in ("Quarterly Review", "Plans and Programs", "Network refresh", "Phase 2 in work", "Funding",
                     "Mention the slip.", "Site survey | 14 Nov", "Install | 5 Dec"):
            with self.subTest(text=text):
                self.assertIn(text, diff)

    def test_overwrite_diff_shows_what_goes_away_and_race_is_caught(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            toolset.slides.write_pptx("brief.pptx", SLIDES)
            path = os.path.join(ws, "brief.pptx")

            class Racing(RecordingApproval):
                def request_approval(self, title, detail_text="", diff_text="", always_ask=False):
                    self.calls.append((title, detail_text, diff_text))
                    with open(path, "wb") as f:
                        f.write(b"someone else saved")
                    return True

            security.paths.APPROVAL_HANDLER = racing = Racing()
            result = toolset.slides.write_pptx("brief.pptx", [{"title": "Replacement"}])
            self.assertIn("changed between preview and write", result)
            with open(path, "rb") as f:
                self.assertEqual(f.read(), b"someone else saved")
            self.assertIn("Overwrite presentation", racing.calls[0][0])
            self.assertIn("Quarterly Review", racing.calls[0][2])
            self.assertIn("+", racing.calls[0][2])

    def test_real_prompt_never_prints_raw_control_characters(self):
        with sandbox() as (ws, _):
            security.paths.APPROVAL_HANDLER = security.paths.CLIApprovalHandler()
            with typed("n"):
                toolset.slides.write_pptx("x.pptx", [{"title": "Safe\x1b[2Jtitle", "bullets": ["line\rone"]}])
            self.assertNotIn("\x1b[2J", output())
            self.assertEqual(os.listdir(ws), [])

    def test_template_supplies_layouts_and_its_slides_are_dropped_unless_kept(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            base = Presentation()
            base.slide_layouts[1].name = "Unit Content"
            sample = base.slides.add_slide(base.slide_layouts[1])
            sample.shapes.title.text = "Sample slide from the template"
            base.save(os.path.join(ws, "unit_template.pptx"))

            self.assertIn("Success", toolset.slides.write_pptx("a.pptx", [{"title": "Mine", "layout": "unit content", "bullets": ["x"]}],
                                                    template_path="unit_template.pptx"))
            outline = toolset.files.read_file("a.pptx")
            self.assertIn("Presentation: 1 slide(s)", outline)
            self.assertIn("(layout: Unit Content)", outline)
            self.assertNotIn("Sample slide", outline)
            with zipfile.ZipFile(os.path.join(ws, "a.pptx")) as z:  # the dropped slide is really gone from the file
                self.assertEqual(len([n for n in z.namelist() if n.startswith("ppt/slides/slide")]), 1)

            toolset.slides.write_pptx("b.pptx", [{"title": "Mine"}], template_path="unit_template.pptx", keep_template_slides=True)
            self.assertIn("Presentation: 2 slide(s)", toolset.files.read_file("b.pptx"))

    def test_potx_template_is_accepted(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            plain = io.BytesIO()
            Presentation().save(plain)
            potx = os.path.join(ws, "unit.potx")
            with zipfile.ZipFile(io.BytesIO(plain.getvalue())) as src, zipfile.ZipFile(potx, "w") as dst:
                for name in src.namelist():
                    data = src.read(name)
                    if name == "[Content_Types].xml":
                        data = data.replace(b"presentationml.presentation.main+xml", b"presentationml.template.main+xml")
                    dst.writestr(name, data)
            with self.assertRaises(Exception):  # the library alone refuses a template file
                Presentation(potx)
            self.assertIn("Success", toolset.slides.write_pptx("from_potx.pptx", [{"title": "Built on a .potx"}], template_path="unit.potx"))
            self.assertIn("Built on a .potx", toolset.files.read_file("from_potx.pptx"))


class OutlineTests(unittest.TestCase):
    def test_tables_groups_and_empty_shapes_are_listed(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            prs = Presentation()
            slide = prs.slides.add_slide(prs.slide_layouts[5])
            slide.shapes.title.text = "Layout"
            group = slide.shapes.add_group_shape()
            inner = group.shapes.add_textbox(Inches(1), Inches(2), Inches(3), Inches(1))
            inner.text_frame.text = "inside a group"
            table = slide.shapes.add_table(2, 2, Inches(1), Inches(3), Inches(4), Inches(1)).table
            table.cell(0, 0).text, table.cell(0, 1).text, table.cell(1, 0).text, table.cell(1, 1).text = "a", "b", "c", "d"
            slide.shapes.add_textbox(Inches(1), Inches(5), Inches(1), Inches(1))
            prs.save(os.path.join(ws, "d.pptx"))
            outline = toolset.files.read_file("d.pptx")
            found = toolset.search.search_files(".", query="inside a group")
        self.assertRegex(outline, r"\[\d+\] .+ \(group\)\n    \[\d+\] .+ \(text box\): inside a group")
        self.assertIn("(table):\n    a | b\n    c | d", outline)
        self.assertRegex(outline, r"\[\d+\] TextBox \d+ \(text box\)\n|\[\d+\] TextBox \d+ \(text box\)$")
        self.assertIn("d.pptx", found)


def _ids(outline: str, slide: int) -> dict:
    """shape kind -> id for one slide of an outline."""
    import re
    block = outline.split(f"--- Slide {slide} ")[1].split("--- Slide ")[0]
    return {kind: int(i) for i, kind in re.findall(r"\[(\d+)\] [^\n(]*\(([^)]+)\)", block)}


class EditPptxTests(unittest.TestCase):
    def _deck(self):
        toolset.slides.write_pptx("brief.pptx", SLIDES)
        return toolset.files.read_file("brief.pptx")

    def test_every_operation(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            outline = self._deck()
            body_id = _ids(outline, 2)["object"]
            table_id = _ids(outline, 3)["table"]
            result = toolset.slides.edit_pptx("brief.pptx", [
                {"op": "replace_text", "find": "Quarterly", "replace": "Monthly"},
                {"op": "set_text", "slide": 2, "shape": body_id, "text": "First\n  Second level\nThird"},
                {"op": "set_text", "slide": 3, "shape": table_id, "row": 2, "col": 2, "text": "21 Nov"},
                {"op": "set_notes", "slide": 1, "text": "Open with the schedule."},
                {"op": "add_slide", "at": 2, "title": "Inserted", "bullets": ["new point"]},
                {"op": "move_slide", "slide": 4, "to": 1},
                {"op": "delete_slide", "slide": 4},
            ])
            self.assertIn("Success: Applied 7 operation(s)", result)
            after = toolset.files.read_file("brief.pptx")
            with zipfile.ZipFile(os.path.join(ws, "brief.pptx")) as z:
                parts = [n for n in z.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")]
        self.assertIn("Presentation: 3 slide(s)", after)
        self.assertEqual(len(parts), 3)  # the deleted slide's part is not left behind in the file
        order = [line.split(": ", 1)[1] for line in after.splitlines() if "(title)" in line or "(center title)" in line]
        self.assertEqual(order, ["Milestones", "Monthly Review", "Inserted"])
        self.assertIn("Site survey | 21 Nov", after)
        self.assertIn("[Speaker Notes]: Open with the schedule.", after)
        self.assertNotIn("Second level", after)  # slide 4 at that step (the edited Status slide) was deleted

    def test_replace_text_keeps_run_formatting(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            prs = Presentation()
            slide = prs.slides.add_slide(prs.slide_layouts[5])
            para = slide.shapes.title.text_frame.paragraphs[0]
            plain, bold = para.add_run(), para.add_run()
            plain.text, bold.text = "Suspense: ", "7 Nov"
            bold.font.bold = True
            split = slide.shapes.add_textbox(Inches(1), Inches(3), Inches(4), Inches(1)).text_frame.paragraphs[0]
            first, second = split.add_run(), split.add_run()
            first.text, second.text = "Owner: Pl", "ans office"
            first.font.italic = True
            prs.save(os.path.join(ws, "f.pptx"))

            self.assertIn("Success", toolset.slides.edit_pptx("f.pptx", [
                {"op": "replace_text", "find": "7 Nov", "replace": "14 Nov"},
                {"op": "replace_text", "find": "Plans office", "replace": "Programs"},
            ]))
            slide = _open(os.path.join(ws, "f.pptx")).slides[0]
        runs = slide.shapes.title.text_frame.paragraphs[0].runs
        self.assertEqual([(r.text, r.font.bold) for r in runs], [("Suspense: ", None), ("14 Nov", True)])
        other = [s for s in slide.shapes if s.has_text_frame and "Owner" in s.text_frame.text][0].text_frame.paragraphs[0]
        self.assertEqual(other.text, "Owner: Programs")  # match spanned two runs
        self.assertTrue(other.runs[0].font.italic)

    def test_replacement_that_contains_the_search_text_is_applied_once(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            prs = Presentation()
            slide = prs.slides.add_slide(prs.slide_layouts[5])
            para = slide.shapes.title.text_frame.paragraphs[0]
            a, b = para.add_run(), para.add_run()
            a.text, b.text = "Fund", "ing and Funding"
            prs.save(os.path.join(ws, "g.pptx"))
            toolset.slides.edit_pptx("g.pptx", [{"op": "replace_text", "find": "Funding", "replace": "Funding approved"}])
            text = _open(os.path.join(ws, "g.pptx")).slides[0].shapes.title.text_frame.text
        self.assertEqual(text, "Funding approved and Funding approved")

    def test_numbers_sent_as_text_are_accepted(self):
        with sandbox(approval=RecordingApproval(default=True)):
            body_id = _ids(self._deck(), 2)["object"]
            result = toolset.slides.edit_pptx("brief.pptx", [{"op": "set_text", "slide": "2", "shape": str(body_id), "text": "Quoted numbers"}])
            self.assertIn("Success", result)
            self.assertIn("Quoted numbers", toolset.files.read_file("brief.pptx"))

    def test_replace_text_can_be_limited_to_one_slide_and_reaches_tables_and_notes(self):
        with sandbox(approval=RecordingApproval(default=True)):
            self._deck()
            toolset.slides.edit_pptx("brief.pptx", [{"op": "set_notes", "slide": 3, "text": "Nov is tight"}])
            toolset.slides.edit_pptx("brief.pptx", [{"op": "replace_text", "find": "Nov", "replace": "Dec", "slide": 3}])
            after = toolset.files.read_file("brief.pptx")
        self.assertIn("Site survey | 14 Dec", after)
        self.assertIn("[Speaker Notes]: Dec is tight", after)

    def test_failed_operation_changes_nothing_and_never_prompts(self):
        approval = RecordingApproval(default=True)
        cases = [
            ([{"op": "replace_text", "find": "not in the deck", "replace": "x"}], "operation 1: text not found"),
            ([{"op": "set_notes", "slide": 1, "text": "ok"}, {"op": "delete_slide", "slide": 9}], "operation 2: 'slide' must be a whole number from 1 to 3"),
            ([{"op": "set_text", "slide": 1, "shape": 9999, "text": "x"}], "no shape with id 9999"),
            ([{"op": "explode"}], "'op' must be one of"),
            ([{"op": "delete_slide"}], "delete_slide takes ['slide']"),
            ([{"op": "delete_slide", "slide": 1, "force": True}], "delete_slide takes ['slide']"),
            ([{"op": "delete_slide", "slide": True}], "whole number"),
            ([{"op": "move_slide", "slide": 1, "to": 0}], "'to' must be"),
            ([{"op": "add_slide", "title": 7}], "'title' must be text"),
            ([{"op": "move_slide", "slide": 2, "to": 2}], "did not change anything"),
            ([], "non-empty list"),
        ]
        with sandbox(approval=approval) as (ws, _):
            self._deck()
            prompts = len(approval.calls)
            with open(os.path.join(ws, "brief.pptx"), "rb") as f:
                original = f.read()
            for ops, expect in cases:
                with self.subTest(expect=expect):
                    result = toolset.slides.edit_pptx("brief.pptx", ops)
                    self.assertIn(expect, result)
            self.assertIn("File not found", toolset.slides.edit_pptx("missing.pptx", [{"op": "delete_slide", "slide": 1}]))
            with open(os.path.join(ws, "brief.pptx"), "rb") as f:
                self.assertEqual(f.read(), original)
            self.assertEqual(len(approval.calls), prompts)

    def test_table_cell_needs_row_and_col(self):
        with sandbox(approval=RecordingApproval(default=True)):
            table_id = _ids(self._deck(), 3)["table"]
            self.assertIn("give 'row' and 'col'", toolset.slides.edit_pptx("brief.pptx", [{"op": "set_text", "slide": 3, "shape": table_id, "text": "x"}]))
            self.assertIn("'row' must be a whole number from 1 to 3", toolset.slides.edit_pptx(
                "brief.pptx", [{"op": "set_text", "slide": 3, "shape": table_id, "row": 9, "col": 1, "text": "x"}]))

    def test_preview_is_the_exact_outline_change_and_denial_saves_nothing(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            self._deck()
            with open(os.path.join(ws, "brief.pptx"), "rb") as f:
                original = f.read()
            security.paths.APPROVAL_HANDLER = denying = RecordingApproval(default=False)
            result = toolset.slides.edit_pptx("brief.pptx", [{"op": "replace_text", "find": "Funding", "replace": "Funding approved"}])
            self.assertIn("Operation aborted", result)
            with open(os.path.join(ws, "brief.pptx"), "rb") as f:
                self.assertEqual(f.read(), original)
        title, _, diff = denying.calls[0]
        self.assertIn("Edit presentation", title)
        changed = [line for line in diff.splitlines() if line[:1] in "+-" and not line.startswith(("+++", "---"))]
        self.assertEqual(changed, ["-    Funding", "+    Funding approved"])

    def test_file_changed_during_approval_aborts(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            self._deck()
            path = os.path.join(ws, "brief.pptx")

            class Racing(RecordingApproval):
                def request_approval(self, *a, **k):
                    with open(path, "ab") as f:
                        f.write(b"x")
                    return True

            security.paths.APPROVAL_HANDLER = Racing()
            self.assertIn("changed between preview and write", toolset.slides.edit_pptx("brief.pptx", [{"op": "delete_slide", "slide": 1}]))

    def test_no_temp_files_left_behind(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            self._deck()
            toolset.slides.edit_pptx("brief.pptx", [{"op": "delete_slide", "slide": 1}])
            self.assertEqual(_files(ws), ["brief.pptx"])


class BlockedLibraryTests(unittest.TestCase):
    """Application control can refuse to load a package's compiled code. That must disable the tools that
    need the package, with a clear reason, and nothing else."""

    BLOCK_MESSAGE = "DLL load failed while importing etree: An Application Control policy has blocked this file."

    def _block(self, *prefixes):
        real = importlib.import_module

        def fake(name, *a, **k):
            if name.split(".")[0] in prefixes:
                raise ImportError(self.BLOCK_MESSAGE)
            return real(name, *a, **k)

        importlib.import_module = fake
        self.addCleanup(setattr, importlib, "import_module", real)

    def test_each_tool_reports_unavailable_without_prompting(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval) as (ws, _):
            toolset.slides.write_pptx("deck.pptx", [{"title": "x"}])
            toolset.office.write_docx("memo.docx", "hello")
            toolset.office.update_excel("book.xlsx", append_rows=[["a"]])
            prompts = len(approval.calls)
            self._block("pptx", "docx", "openpyxl", "pypdf", "win32com")
            calls = {
                "PowerPoint support": [lambda: toolset.slides.write_pptx("new.pptx", [{"title": "x"}]),
                                       lambda: toolset.slides.edit_pptx("deck.pptx", [{"op": "delete_slide", "slide": 1}]),
                                       lambda: toolset.files.read_file("deck.pptx")],
                "Word support": [lambda: toolset.office.write_docx("new.docx", "x"),
                                 lambda: toolset.office.fill_docx_template("memo.docx", "out.docx", {"hello": "bye"}),
                                 lambda: toolset.files.read_file("memo.docx")],
                "Excel support": [lambda: toolset.office.update_excel("book.xlsx", append_rows=[["b"]]),
                                  lambda: toolset.tracker.insert_tracker_row("book.xlsx", "", [{"a": "b"}]),
                                  lambda: toolset.tracker.update_tracker_row("book.xlsx", "", [{"find": {"a": "b"}, "set": {"a": "c"}}]),
                                  lambda: toolset.files.read_file("book.xlsx")],
            }
            if os.name != "nt":   # on Windows, Outlook is reached without pywin32 where pywin32 is refused (toolset.com)
                calls["Outlook support"] = [toolset.outlook.list_inbox, toolset.outlook.get_calendar, toolset.outlook.list_calendars,
                                            lambda: toolset.outlook.get_calendar(calendar="all")]
            for feature, tools in calls.items():
                for i, run in enumerate(tools):
                    with self.subTest(feature=feature, call=i):
                        result = run()
                        self.assertTrue(result.startswith("Error"), result)
                        self.assertIn(f"{feature} is unavailable on this machine", result)
                        self.assertIn("Application Control policy", result)
            self.assertEqual(len(approval.calls), prompts)
            self.assertEqual(_files(ws), ["book.xlsx", "deck.pptx", "memo.docx"])

    def test_unblocked_tools_keep_working_and_search_says_what_it_skipped(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            toolset.slides.write_pptx("deck.pptx", [{"title": "needle in a deck"}])
            with open(os.path.join(ws, "notes.txt"), "w") as f:
                f.write("needle in a text file")
            self._block("pptx")
            self.assertIn("Success", toolset.textio.write_file("other.txt", "still works"))
            found = toolset.search.search_files(".", query="needle")
        self.assertIn("notes.txt", found)
        self.assertNotIn("Match: deck.pptx", found)
        self.assertIn("Note: some documents were not searched: PowerPoint support is unavailable", found)

    @unittest.skipUnless(os.name == "nt", "cli imports only on Windows")
    def test_starting_eustace_loads_no_optional_library(self):
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        code = ("import sys; sys.argv = ['cli']; import cli, eustace; "
                "print(sorted(m for m in ('docx', 'pptx', 'openpyxl', 'pypdf', 'lxml', 'PIL', 'win32com') if m in sys.modules))")
        done = subprocess.run([sys.executable, "-c", code], cwd=repo, capture_output=True, text=True)
        self.assertEqual(done.stdout.strip(), "[]", done.stderr)



def _styled_deck(path="styled.pptx"):
    """A deck as people make them: a status line with a bold word and a link, a centered numbered list, a table with
    a styled header and a merged cell, a custom show and two sections."""
    from pptx.dml.color import RGBColor
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Pt
    prs = Presentation()
    for n in range(1, 5):
        slide = prs.slides.add_slide(prs.slide_layouts[5])
        slide.shapes.title.text = f"Slide {n}"
        slide.notes_slide.notes_text_frame.text = f"notes of slide {n}"
    box = prs.slides[0].shapes.add_textbox(Inches(1), Inches(2), Inches(6), Inches(2)).text_frame
    first = box.paragraphs[0]
    first.alignment = PP_ALIGN.CENTER
    for text, bold in (("Overall status: ", False), ("AMBER", True), (" (see ", False)):
        run = first.add_run()
        run.text, run.font.bold = text, bold
    link = first.add_run()
    link.text = "RFI-212"
    link.hyperlink.address = "https://example.com/rfi/212"
    first.add_run().text = ")"
    second = box.add_paragraph()
    second.alignment = PP_ALIGN.RIGHT
    run = second.add_run()
    run.text, run.font.italic, run.font.size = "Next review: 8 Jan", True, Pt(14)
    table = prs.slides[1].shapes.add_table(3, 3, Inches(1), Inches(2), Inches(6), Inches(2)).table
    for c, head in enumerate(("Item", "Due", "RAG")):
        cell = table.cell(0, c)
        cell.text = head
        para = cell.text_frame.paragraphs[0]
        para.alignment = PP_ALIGN.CENTER
        para.runs[0].font.bold, para.runs[0].font.size, para.runs[0].font.color.rgb = True, Pt(14), RGBColor(255, 255, 255)
    table.cell(1, 0).text = "Survey"
    table.cell(1, 0).merge(table.cell(2, 0))
    main = prs.part._element
    ids = [entry.get("id") for entry in prs.slides._sldIdLst]
    rids = [entry.rId for entry in prs.slides._sldIdLst]
    from lxml import etree
    shows = etree.fromstring(
        '<p:custShowLst xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<p:custShow name="Short" id="0"><p:sldLst><p:sld r:id="{rids[0]}"/><p:sld r:id="{rids[2]}"/></p:sldLst></p:custShow></p:custShowLst>')
    main.append(shows)
    sections = etree.fromstring(
        '<p:extLst xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:ext uri="{521415D9-36F7-43E2-AB2F-B90AF26B5E84}">'
        '<p14:sectionLst xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main">'
        f'<p14:section name="Front" id="{{11111111-1111-1111-1111-111111111111}}"><p14:sldIdLst><p14:sldId id="{ids[0]}"/><p14:sldId id="{ids[1]}"/></p14:sldIdLst></p14:section>'
        f'<p14:section name="Back" id="{{22222222-2222-2222-2222-222222222222}}"><p14:sldIdLst><p14:sldId id="{ids[2]}"/><p14:sldId id="{ids[3]}"/></p14:sldIdLst></p14:section>'
        '</p14:sectionLst></p:ext></p:extLst>')
    main.append(sections)
    prs.save(path)


def _sections(path):
    ns = "{http://schemas.microsoft.com/office/powerpoint/2010/main}"
    prs = _open(path)
    title = {str(entry.id): prs.slides[n].shapes.title.text for n, entry in enumerate(prs.slides._sldIdLst)}
    return {section.get("name"): [title.get(entry.get("id"), "?") for entry in section.iter(ns + "sldId")]
            for section in prs.part._element.iter(ns + "section")}


def _runs(text_frame):
    return [[(run.text, bool(run.font.bold)) for run in para.runs] for para in text_frame.paragraphs]


class NothingIsLostTests(unittest.TestCase):
    """An edit changes what it was asked to change: no other slide, and no formatting, goes with it."""

    def test_a_slide_added_after_a_delete_does_not_replace_another_slide(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            toolset.slides.write_pptx("six.pptx", [{"title": f"Slide {n}", "bullets": [f"body {n}"]} for n in range(1, 7)])
            result = toolset.slides.edit_pptx("six.pptx", [{"op": "delete_slide", "slide": 2}, {"op": "add_slide", "title": "Added"}])
            self.assertIn("Success", result)
            path = os.path.join(ws, "six.pptx")
            names = zipfile.ZipFile(path).namelist()
            self.assertEqual(len(names), len(set(names)))
            self.assertEqual([s.shapes.title.text for s in _open(path).slides], ["Slide 1", "Slide 3", "Slide 4", "Slide 5", "Slide 6", "Added"])

    def test_a_deleted_slide_in_a_custom_show_leaves_the_file(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            _styled_deck()
            self.assertIn("Success", toolset.slides.edit_pptx("styled.pptx", [{"op": "delete_slide", "slide": 3}]))
            path = os.path.join(ws, "styled.pptx")
            with zipfile.ZipFile(path) as z:
                everything = b"".join(z.read(n) for n in z.namelist())
            self.assertNotIn(b"notes of slide 3", everything)
            self.assertEqual(len(_open(path).part._element.xpath("//p:custShow/p:sldLst/p:sld")), 1)
            # ... and a deck used as a template carries none of its old slides along
            self.assertIn("Success", toolset.slides.write_pptx("new.pptx", [{"title": "Fresh"}], template_path="styled.pptx"))
            with zipfile.ZipFile(os.path.join(ws, "new.pptx")) as z:
                names = z.namelist()
                everything = b"".join(z.read(n) for n in names)
            self.assertEqual(len(names), len(set(names)))
            self.assertNotIn(b"notes of slide 1", everything)
            self.assertEqual(sum(n.startswith("ppt/slides/slide") for n in names), 1)

    def test_sections_follow_deleted_added_and_moved_slides(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            _styled_deck()
            path = os.path.join(ws, "styled.pptx")
            self.assertEqual(_sections(path), {"Front": ["Slide 1", "Slide 2"], "Back": ["Slide 3", "Slide 4"]})
            toolset.slides.edit_pptx("styled.pptx", [{"op": "delete_slide", "slide": 2}, {"op": "add_slide", "title": "New", "at": 2},
                                                     {"op": "move_slide", "slide": 4, "to": 1}])
            self.assertEqual(_sections(path), {"Front": ["Slide 4", "Slide 1", "New"], "Back": ["Slide 3"]})

    def test_replace_text_across_runs_keeps_every_run(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            _styled_deck()
            result = toolset.slides.edit_pptx("styled.pptx", [{"op": "replace_text", "find": "status: AMBER (see", "replace": "status: GREEN (ref"}])
            self.assertIn("1 place changed, on slide 1", result)
            frame = _open(os.path.join(ws, "styled.pptx")).slides[0].shapes[-1].text_frame
            self.assertEqual("".join(r.text for r in frame.paragraphs[0].runs), "Overall status: GREEN (ref RFI-212)")
            link = next(r for r in frame.paragraphs[0].runs if r.text == "RFI-212")
            self.assertEqual(link.hyperlink.address, "https://example.com/rfi/212")

    def test_replace_text_says_where_and_refuses_a_line_break(self):
        with sandbox(approval=RecordingApproval(default=True)):
            _styled_deck()
            result = toolset.slides.edit_pptx("styled.pptx", [{"op": "replace_text", "find": "Slide", "replace": "Page"}])
            self.assertIn("4 places changed, on slides 1, 2, 3, 4", result)
            self.assertIn("line break", toolset.slides.edit_pptx("styled.pptx", [{"op": "replace_text", "find": "Page", "replace": "a\nb"}]))

    def test_set_text_keeps_the_look_of_what_it_changes(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            _styled_deck()
            box = _open("styled.pptx").slides[0].shapes[-1].shape_id
            self.assertIn("Success", toolset.slides.edit_pptx("styled.pptx", [
                {"op": "set_text", "slide": 1, "shape": f"[{box}]", "text": "Overall status: GREEN (see RFI-212)\nNext review: 15 Jan\nA new line"}]))
            frame = _open(os.path.join(ws, "styled.pptx")).slides[0].shapes[-1].text_frame
            self.assertEqual(_runs(frame)[0], [("Overall status: ", False), ("GREEN", True), (" (see ", False), ("RFI-212", False), (")", False)])
            self.assertEqual(frame.paragraphs[0].runs[3].hyperlink.address, "https://example.com/rfi/212")
            from pptx.enum.text import PP_ALIGN
            self.assertEqual([p.alignment for p in frame.paragraphs], [PP_ALIGN.CENTER, PP_ALIGN.RIGHT, PP_ALIGN.RIGHT])
            self.assertEqual([(p.runs[0].text, p.runs[0].font.italic) for p in frame.paragraphs[1:]], [("Next review: 15 Jan", True), ("A new line", True)])

    def test_a_table_header_keeps_its_formatting_and_a_covered_cell_is_refused(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            _styled_deck()
            table = next(s for s in _open("styled.pptx").slides[1].shapes if s.has_table).shape_id
            self.assertIn("Success", toolset.slides.edit_pptx("styled.pptx", [{"op": "set_text", "slide": 2, "shape": table, "row": 1, "col": 2, "text": "Due date"}]))
            cell = next(s for s in _open(os.path.join(ws, "styled.pptx")).slides[1].shapes if s.has_table).table.cell(0, 1)
            run = cell.text_frame.paragraphs[0].runs[0]
            self.assertEqual((run.text, run.font.bold, run.font.size.pt, str(run.font.color.rgb)), ("Due date", True, 14.0, "FFFFFF"))
            refused = toolset.slides.edit_pptx("styled.pptx", [{"op": "set_text", "slide": 2, "shape": table, "row": 3, "col": 1, "text": "x"}])
            self.assertIn("covered by a merged cell", refused)

    def test_a_hidden_slide_is_marked(self):
        with sandbox(approval=RecordingApproval(default=True)):
            _styled_deck()
            prs = _open("styled.pptx")
            prs.slides[2]._element.set("show", "0")
            prs.save("styled.pptx")
            self.assertIn("--- Slide 3 (layout: Title Only, hidden) ---", toolset.files.read_file("styled.pptx"))

    def test_a_deck_open_in_powerpoint_is_named_as_the_cause(self):
        from unittest import mock
        with sandbox(approval=RecordingApproval(default=True)):
            _styled_deck()
            with mock.patch.object(toolset.textio, "_swap_in", side_effect=PermissionError(13, "Permission denied")):
                result = toolset.slides.edit_pptx("styled.pptx", [{"op": "set_notes", "slide": 1, "text": "x"}])
            self.assertIn("open in PowerPoint", result)
            self.assertNotIn("Errno", result)

class CopySlidesAndTableRowsTests(unittest.TestCase):
    def setUp(self):
        self.approval = RecordingApproval(default=True)
        ctx = sandbox(approval=self.approval)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        _png("pic.png")
        self.assertIn("Success", toolset.slides.write_pptx("d.pptx", [
            {"title": "Status", "bullets": ["On track", "  Sub point"], "notes": "Say hello"},
            {"title": "Costs", "table": [["Item", "Cost"], ["Survey", "1200"], ["Permit", "300"]]},
            {"title": "Trend", "chart": {"type": "bar", "labels": ["Q1", "Q2"], "series": [{"name": "Orders", "values": [3, 5]}]}},
            {"title": "Site", "image_path": "pic.png"}]))

    def edit(self, *operations):
        return toolset.slides.edit_pptx("d.pptx", list(operations))

    def test_a_copy_has_everything_the_slide_has_and_stands_on_its_own(self):
        said = self.edit({"op": "duplicate_slide", "slide": 1}, {"op": "duplicate_slide", "slide": 4}, {"op": "duplicate_slide", "slide": 6, "to": 1})
        self.assertIn("slide 1 copied; the copy is slide 2.", said)
        self.assertIn("slide 6 copied; the copy is slide 1.", said)
        prs = _open("d.pptx")
        self.assertEqual([s.shapes.title.text for s in prs.slides], ["Site", "Status", "Status", "Costs", "Trend", "Trend", "Site"])
        self.assertEqual([s.notes_slide.notes_text_frame.text for s in (prs.slides[1], prs.slides[2])], ["Say hello", "Say hello"])
        self.assertIsNot(prs.slides[1].notes_slide.part, prs.slides[2].notes_slide.part)
        first, second = (next(sh for sh in prs.slides[n].shapes if sh.has_chart).chart for n in (4, 5))
        self.assertIsNot(first.part, second.part)                                       # each chart has its own data
        self.assertNotEqual(first.part.chart_workbook.xlsx_part.partname, second.part.chart_workbook.xlsx_part.partname)
        pictures = [next(sh for sh in prs.slides[n].shapes if sh.shape_type == 13) for n in (0, 6)]
        self.assertEqual(pictures[0].image.blob, pictures[1].image.blob)
        with zipfile.ZipFile("d.pptx") as z:
            names = z.namelist()
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len([n for n in names if n.startswith("ppt/media/")]), 1)      # the picture is stored once
        # Changing the copy leaves the original alone.
        self.assertIn("Success", self.edit({"op": "set_text", "slide": 3, "shape": 3, "text": "Late\n  Sub point"}, {"op": "set_notes", "slide": 3, "text": "New notes"}))
        prs = _open("d.pptx")
        self.assertEqual([s.placeholders[1].text_frame.text for s in (prs.slides[1], prs.slides[2])], ["On track\nSub point", "Late\nSub point"])
        self.assertEqual(prs.slides[1].notes_slide.notes_text_frame.text, "Say hello")

    def test_a_table_row_is_added_in_the_look_of_its_neighbor_and_removed(self):
        prs = _open("d.pptx")
        table = next(sh for sh in prs.slides[1].shapes if sh.has_table)
        height, shape_id = table.height, table.shape_id
        said = self.edit({"op": "add_row", "slide": 2, "shape": shape_id, "values": ["Trench", "4500"]},
                         {"op": "add_row", "slide": 2, "shape": f"[{shape_id}]", "values": ["First"], "after": 1},
                         {"op": "delete_row", "slide": 2, "shape": shape_id, "row": 4})
        self.assertIn("add_row: added as row 4.", said)
        self.assertIn("add_row: added as row 2.", said)
        prs = _open("d.pptx")
        table = next(sh for sh in prs.slides[1].shapes if sh.has_table)
        self.assertEqual([[c.text for c in row.cells] for row in table.table.rows], [["Item", "Cost"], ["First", ""], ["Survey", "1200"], ["Trench", "4500"]])
        self.assertGreater(table.height, height)
        self.assertEqual(table.table.cell(3, 0).text_frame.paragraphs[0].runs[0].font.size, table.table.cell(2, 0).text_frame.paragraphs[0].runs[0].font.size)
        self.assertIn("    Trench | 4500", self.approval.calls[-1][2])

    def test_what_cannot_be_done_is_said(self):
        prs = _open("d.pptx")
        shape_id = next(sh for sh in prs.slides[1].shapes if sh.has_table).shape_id
        for operation, problem in (({"op": "duplicate_slide", "slide": 9}, "'slide' must be a whole number from 1 to 4"),
                                   ({"op": "add_row", "slide": 1, "shape": 3, "values": ["a"]}, "no table with id 3 on that slide"),
                                   ({"op": "add_row", "slide": 2, "shape": shape_id, "values": ["a", "b", "c"]}, "'values' has 3 texts and the row it is modeled on has 2 cells"),
                                   ({"op": "delete_row", "slide": 2, "shape": shape_id, "row": 7}, "'row' must be a whole number from 1 to 3")):
            with self.subTest(operation=operation):
                self.assertIn(problem, self.edit(operation))
        rows = [{"op": "add_row", "slide": 2, "shape": shape_id, "values": [f"r{n}", "1"]} for n in range(14)]
        self.assertIn("below the bottom edge of the slide", self.edit(*rows))


if __name__ == "__main__":
    unittest.main()
