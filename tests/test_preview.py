"""The preview pane (2.25): the workbook, deck or document Eustace is working on, drawn beside the conversation.
What is read from a file, what counts as changed, how it is drawn at any size, that the file is never held open or
written, what a hostile or broken file does, /preview, and the pane in the Textual view."""
from unittest import mock
import datetime
import importlib
import io
import os
import random
import shutil
import stat
import time
import unittest
import zipfile

from _harness import RecordingApproval, sandbox
from rich.cells import cell_len
import docx
import openpyxl
from openpyxl.styles import Font, PatternFill
from eustace import core, security, toolset, ui

import test_textual as T
from test_textual import tv

p = ui.preview
FUZZ = int(os.environ.get("EUSTACE_FUZZ", "1"))


def workbook(path, rows=8):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Tracker"
    ws["A1"] = "Bldg 1220 Cabling Upgrade: Project Tracker"
    for c, head in enumerate(["#", "Task", "Due", "Status", "Cost", "Done"], 1):
        cell = ws.cell(3, c, head)
        cell.font, cell.fill = Font(bold=True), PatternFill("solid", fgColor="1F4E78")
    for r in range(4, 4 + rows):
        ws.cell(r, 1, r - 3)
        ws.cell(r, 2, f"Task number {r - 3}")
        ws.cell(r, 3, datetime.date(2026, 11, 30) + datetime.timedelta(days=r)).number_format = "d-mmm-yy"
        ws.cell(r, 4, "Not started")
        ws.cell(r, 5, 1250.5 * (r - 3)).number_format = '"$"#,##0.00'
        ws.cell(r, 6, 0.25).number_format = "0%"
    ws.cell(4 + rows, 5, f"=SUM(E4:E{3 + rows})")
    ws.freeze_panes = "A4"
    wb.create_sheet("Contacts").append(["Name", "Phone"])
    wb.create_sheet("Hidden").sheet_state = "hidden"
    wb.save(path)
    return path


def deck(path, slides=3):
    prs = toolset.slides._open_presentation(None)
    for n in range(slides):
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = f"Slide title {n + 1}"
        frame = slide.placeholders[1].text_frame
        frame.text = f"First point of slide {n + 1}"
        frame.add_paragraph().text = "Second point"
    prs.save(path)
    return path


def document(path):
    doc = docx.Document()
    doc.add_heading("Trip report", 0)
    doc.add_heading("Summary", 1)
    doc.add_paragraph("The site survey found two closets without a dedicated circuit.")
    doc.add_paragraph("Order the breaker", style="List Bullet")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text, table.cell(1, 0).text, table.cell(1, 1).text = "Item", "Cost", "Breaker", "$120"
    doc.save(path)
    return path


def raw(path):
    with open(path, "rb") as f:
        return f.read()


def state(path, before=None):
    shot = p.load(path)
    return {"path": path, "shot": shot, "error": "", "changed": p.changes(before, shot), "new": False}


def plain(rows):
    return "\n".join(row.plain for row in rows)


def fed(feed, seconds=10.0):
    """Polls until the feed has read what is watched."""
    end = time.monotonic() + seconds
    serial = feed.serial
    while time.monotonic() < end:
        if feed.serial != serial:
            return feed.state
        feed.poll()
        time.sleep(0.02)
    raise AssertionError("the feed never read the file")


class ReadingTests(unittest.TestCase):
    def test_a_workbook_is_read_with_its_formats_fills_frozen_rows_and_formulas(self):
        with sandbox() as (ws, _):
            shot = p.load(workbook(os.path.join(ws, "t.xlsx")))
            self.assertEqual([s.name for s in shot.sheets], ["Tracker", "Contacts"])   # the hidden sheet is left out, and said
            self.assertIn("1 hidden sheet", shot.left_out)
            sheet = shot.sheets[0]
            self.assertEqual(sheet.frozen, 3)
            self.assertEqual(sheet.cells[(4, 3)].text, "4-Dec-26")
            self.assertEqual(sheet.cells[(5, 5)].text, "$2,501.00")
            self.assertEqual(sheet.cells[(4, 6)].text, "25%")
            self.assertTrue(sheet.cells[(4, 5)].right and not sheet.cells[(4, 2)].right)
            self.assertEqual((sheet.cells[(3, 2)].bold, sheet.cells[(3, 2)].fill), (True, "#1f4e78"))
            total = sheet.cells[(12, 5)]   # saved by a library that does not work formulas out: the formula is shown
            self.assertEqual((total.text, total.formula), ("=SUM(E4:E11)", True))
            self.assertEqual(sheet.widths[1], 3)   # the long title in A1 runs on to the right and does not widen column A

    def test_number_and_date_formats(self):
        day = datetime.datetime(2026, 3, 9, 14, 5, 7)
        for value, code, want in ((1234.5, "#,##0.00", "1,234.50"), (0.125, "0.0%", "12.5%"), (-5, '"$"#,##0', "-$5"), (3, "General", "3"),
                                  (2.5, "General", "2.5"), (1e20, "General", "1e+20"), (7, "0000", "0007"), (True, "General", "TRUE"),
                                  (day, "mm/dd/yyyy", "03/09/2026"), (day, "d-mmm-yy", "9-Mar-26"), (day, "yyyy-mm-dd hh:mm", "2026-03-09 14:05"),
                                  (day, "h:mm AM/PM", "2:05 PM"), (day, "General", "2026-03-09 14:05"), (day.date(), "mmmm d, yyyy", "March 9, 2026"),
                                  (day.time(), "hh:mm:ss", "14:05:07"), (day.date(), "[$-409]dddd", "Monday"), (5, "@@@@weird", "5"),
                                  (float("nan"), "0.00", "nan"), (float("inf"), "#,##0", "inf"), (None, "General", "")):
            with self.subTest(value=value, code=code):
                self.assertEqual(p._show(value, code)[0], want)

    def test_theme_and_indexed_fills_become_colors_and_a_white_fill_is_the_page(self):
        theme = ["ffffff", "000000", "e7e6e6", "44546a", "4472c4", "ed7d31", "a5a5a5", "ffc000", "5b9bd5", "70ad47"]
        from openpyxl.styles.colors import Color
        self.assertEqual(p._fill_color(PatternFill("solid", fgColor=Color(theme=4)), theme), "#4472c4")
        self.assertEqual(p._fill_color(PatternFill("solid", fgColor=Color(theme=4, tint=-0.5)), theme), "#223962")
        self.assertEqual(p._fill_color(PatternFill("solid", fgColor=Color(indexed=2)), theme), "#ff0000")
        self.assertIsNone(p._fill_color(PatternFill("solid", fgColor="FFFFFF"), theme))
        self.assertIsNone(p._fill_color(PatternFill("solid", fgColor=Color(theme=99)), theme))
        self.assertIsNone(p._fill_color(PatternFill(fill_type=None), theme))

    def test_hidden_rows_and_columns_are_left_out_and_set_widths_are_kept(self):
        with sandbox() as (ws, _):
            wb = openpyxl.Workbook()
            sheet = wb.active
            for r in range(1, 6):
                for c in range(1, 6):
                    sheet.cell(r, c, f"r{r}c{c}")
            sheet.row_dimensions[2].hidden = True
            sheet.column_dimensions["C"].hidden = True
            sheet.column_dimensions["D"].width = 17
            wb.save(os.path.join(ws, "h.xlsx"))
            got = p.load(os.path.join(ws, "h.xlsx")).sheets[0]
            self.assertEqual((got.rows, got.cols), ([1, 3, 4, 5], [1, 2, 4, 5]))
            self.assertEqual(got.widths[4], 17)
            self.assertNotIn("r2c1", plain(p.draw_sheet(got, 80, 10, 0, 0, set())[0]))

    def test_a_large_workbook_is_read_row_by_row_and_cut(self):
        with sandbox() as (ws, _), mock.patch.object(p, "FULL_UNPACKED_BYTES", 0), mock.patch.object(p, "MAX_ROWS", 50):
            wb = openpyxl.Workbook()
            for r in range(1, 201):
                wb.active.append([r, f"row {r}", "=A1"])
            wb.save(os.path.join(ws, "big.xlsx"))
            shot = p.load(os.path.join(ws, "big.xlsx"))
            sheet = shot.sheets[0]
            self.assertEqual((sheet.max_row, sheet.cut), (50, True))
            self.assertTrue(sheet.cells[(3, 3)].formula)
            self.assertIn("large workbook", shot.left_out)

    def test_csv_and_tsv_files_are_sheets(self):
        with sandbox() as (ws, _):
            for name, text in (("a.csv", "Name,Cost\n\"Greer, M\",\"1,200\"\nOkafor,35%\n"), ("a.tsv", "Name\tCost\nGreer, M\t1,200\nOkafor\t35%\n")):
                with open(os.path.join(ws, name), "w", encoding="utf-8-sig", newline="") as f:
                    f.write(text)
                sheet = p.load(os.path.join(ws, name)).sheets[0]
                self.assertEqual((sheet.cells[(2, 1)].text, sheet.cells[(2, 2)].text, sheet.cells[(2, 2)].right), ("Greer, M", "1,200", True))
                self.assertEqual(sheet.frozen, 1)
            with open(os.path.join(ws, "b.csv"), "wb") as f:
                f.write("Café,naïve\n".encode("cp1252"))
            self.assertEqual(p.load(os.path.join(ws, "b.csv")).sheets[0].cells[(1, 1)].text, "Café")

    def test_a_deck_is_read_with_where_each_shape_is(self):
        with sandbox() as (ws, _):
            prs = toolset.slides._open_presentation(deck(os.path.join(ws, "d.pptx")))
            slide = prs.slides[0]
            slide.notes_slide.notes_text_frame.text = "Say this first"
            table = slide.shapes.add_table(2, 2, 914400, 4572000, 4572000, 914400).table
            table.cell(0, 0).text, table.cell(1, 1).text = "Item", "Cost"
            group = slide.shapes.add_group_shape()
            box = group.shapes.add_textbox(6096000, 3429000, 2438400, 685800)   # the middle of a 16:9 slide
            box.text_frame.text = "in a group"
            prs.save(os.path.join(ws, "d.pptx"))
            shot = p.load(os.path.join(ws, "d.pptx"))
            self.assertEqual(len(shot.slides), 3)
            self.assertAlmostEqual(shot.ratio, 9 / 16, 3)
            first = shot.slides[0]
            self.assertEqual((first.title(), first.notes), ("Slide title 1", "Say this first"))
            kinds = {s.kind: s for s in first.shapes}
            self.assertEqual(set(kinds), {"title", "text", "table"})
            self.assertEqual(kinds["table"].rows, [["Item", ""], ["", "Cost"]])
            grouped = next(s for s in first.shapes if s.lines and s.lines[0][1] == "in a group")
            self.assertAlmostEqual(grouped.box[0], 0.5, 2)
            self.assertAlmostEqual(grouped.box[1], 0.5, 2)
            self.assertTrue(all(0 <= v <= 1.01 for s in first.shapes for v in s.box))

    def test_a_word_document_is_read_as_headings_text_bullets_and_table_rows(self):
        with sandbox() as (ws, _):
            shot = p.load(document(os.path.join(ws, "r.docx")))
            self.assertEqual(shot.paragraphs, [("title", "Trip report"), ("h1", "Summary"),
                                               ("body", "The site survey found two closets without a dedicated circuit."),
                                               ("bullet", "Order the breaker"), ("table", "Item │ Cost"), ("table", "Breaker │ $120")])

    def test_only_the_kinds_the_pane_draws_are_watched(self):
        for name, kind in (("a.xlsx", "sheet"), ("A.XLSM", "sheet"), ("a.csv", "sheet"), ("a.pptx", "slides"), ("a.docx", "text"),
                           ("a.xlsx. ", "sheet"), ("a.pdf", None), ("a.xls", None), ("a.ps1", None), ("xlsx", None), ("", None)):
            self.assertEqual(p.kind_of(name), kind, name)


class NeverHeldNeverWrittenTests(unittest.TestCase):
    """The preview only ever reads, and lets go of the file before it looks at what it read."""

    def test_the_file_is_the_same_bytes_and_date_afterward_and_free_to_replace_or_delete(self):
        with sandbox() as (ws, _):
            for make, name in ((workbook, "t.xlsx"), (deck, "d.pptx"), (document, "r.docx")):
                path = make(os.path.join(ws, name))
                os.utime(path, (1_700_000_000, 1_700_000_000))
                before = (raw(path), os.stat(path).st_mtime_ns)
                pane = p.Pane()
                pane.show(state(path))
                pane.draw(60, 30)
                self.assertEqual((raw(path), os.stat(path).st_mtime_ns), before)
                self.assertEqual(sorted(os.listdir(ws)), sorted(set(os.listdir(ws))))
                # On Windows a handle left open would make each of these fail
                shutil.copy(path, path + ".new")
                os.replace(path + ".new", path)
                os.rename(path, path + ".moved")
                os.remove(path + ".moved")
            self.assertEqual(os.listdir(ws), [])   # and nothing was left beside the files

    def test_every_open_is_for_reading_and_is_closed_before_parsing(self):
        with sandbox() as (ws, _):
            path = workbook(os.path.join(ws, "t.xlsx"))
            real_open, opened = open, []

            def watched(file, mode="r", *args, **kwargs):
                handle = real_open(file, mode, *args, **kwargs)
                if isinstance(file, str) and os.path.normcase(file) == os.path.normcase(path):
                    opened.append((mode, handle))
                return handle
            real_shot = p.shot_of

            def parsing(*args, **kwargs):
                self.assertTrue(opened and all(handle.closed for _, handle in opened))   # let go of before anything is parsed
                return real_shot(*args, **kwargs)
            with mock.patch("builtins.open", watched), mock.patch.object(p, "shot_of", parsing):
                p.load(path)
            self.assertEqual([mode for mode, _ in opened], ["rb"])

    def test_a_file_another_program_holds_shut_is_said_so_and_not_an_error(self):
        with sandbox() as (ws, _):
            path = workbook(os.path.join(ws, "t.xlsx"))
            with mock.patch("builtins.open", side_effect=PermissionError(13, "Permission denied")):
                with self.assertRaises(p.PreviewError) as raised:
                    p.load(path)
            self.assertIn("locked", str(raised.exception))

    def test_a_copy_to_look_at_is_read_only_elsewhere_and_cleared_away(self):
        with sandbox() as (ws, home):
            path = workbook(os.path.join(ws, "t.xlsx"))
            before = raw(path)
            started = []
            with mock.patch.object(os, "startfile", started.append, create=True):
                opened, said = p.open_copy(path)
                self.assertTrue(opened, said)
                copy = started[0]
                self.assertEqual(os.path.dirname(copy), os.path.join(home, "preview"))
                self.assertEqual(raw(copy), before)
                self.assertFalse(os.stat(copy).st_mode & stat.S_IWRITE)
                self.assertIn("read-only copy", said)
                opened, _ = p.open_copy(path)          # the next one clears the one before
                self.assertEqual(len(os.listdir(os.path.join(home, "preview"))), 1)
                p.clear_copies()
                self.assertFalse(os.path.exists(os.path.join(home, "preview")))
                self.assertEqual(raw(path), before)
                macro = os.path.join(ws, "m.xlsm")
                shutil.copy(path, macro)
                self.assertFalse(p.open_copy(macro)[0])   # only the document types /open opens
                self.assertEqual(len(started), 2)


class BrokenAndHostileFileTests(unittest.TestCase):
    def refused(self, path):
        with self.assertRaises(p.PreviewError) as raised:
            p.load(path)
        return str(raised.exception)

    def test_files_that_are_not_what_their_name_says(self):
        with sandbox() as (ws, _):
            good = raw(workbook(os.path.join(ws, "good.xlsx")))
            cases = {"empty": b"", "text": b"just some text", "ole": bytes.fromhex("d0cf11e0a1b11ae1") + b"\0" * 600,
                     "half": good[:len(good) // 2], "tail": good[len(good) // 2:], "zeros": b"\0" * 4096}
            for name, data in cases.items():
                for ext in (".xlsx", ".pptx", ".docx"):
                    with self.subTest(name=name, ext=ext):
                        path = os.path.join(ws, name + ext)
                        with open(path, "wb") as f:
                            f.write(data)
                        said = self.refused(path)   # half a zip can still have its table of contents: then its parts fail
                        self.assertTrue("not a file the preview can open" in said or (name == "tail" and "could not be read" in said), said)
            for ext, what in ((".pptx", "presentation"), (".docx", "document")):   # a real zip of the wrong kind
                shutil.copy(os.path.join(ws, "good.xlsx"), os.path.join(ws, "wrong" + ext))
                self.assertIn(f"The {what} could not be read", self.refused(os.path.join(ws, "wrong" + ext)))
            self.assertIn("could not be read", self.refused(os.path.join(ws, "missing.xlsx")))
            os.mkdir(os.path.join(ws, "folder.xlsx"))
            self.assertIn("could not be read", self.refused(os.path.join(ws, "folder.xlsx")))

    def test_broken_parts_inside_a_real_file(self):
        with sandbox() as (ws, _):
            good = workbook(os.path.join(ws, "good.xlsx"))
            for n, (part, data) in enumerate((("xl/worksheets/sheet1.xml", b"<worksheet><sheetData><row><c r='ZZZZZZ99999999999'><v>1"),
                                              ("xl/workbook.xml", b"not xml at all"), ("xl/styles.xml", b"<styleSheet"),
                                              ("xl/worksheets/sheet1.xml", b""))):
                path = os.path.join(ws, f"broken{n}.xlsx")
                with zipfile.ZipFile(good) as src, zipfile.ZipFile(path, "w") as dst:
                    for info in src.infolist():
                        dst.writestr(info, data if info.filename == part else src.read(info.filename))
                with self.subTest(part=part, n=n):
                    self.assertIn("could not be read", self.refused(path))

    def test_a_file_that_unpacks_to_far_more_than_it_is_and_one_that_is_too_large(self):
        with sandbox() as (ws, _):
            bomb = os.path.join(ws, "bomb.xlsx")
            with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("xl/worksheets/sheet1.xml", b"0" * (3 * 1024 * 1024))
            self.assertLess(os.path.getsize(bomb), 20_000)
            with mock.patch.object(p, "MAX_UNPACKED_BYTES", 1024 * 1024):
                self.assertIn("too large", self.refused(bomb))
            path = workbook(os.path.join(ws, "t.xlsx"))
            with mock.patch.object(p, "MAX_PREVIEW_BYTES", 100), mock.patch("builtins.open", side_effect=AssertionError("not opened at all")):
                self.assertIn("more than the preview draws", self.refused(path))

    def test_text_from_a_file_cannot_drive_the_console_or_the_markup(self):
        with sandbox() as (ws, _):
            wb = openpyxl.Workbook()
            sheet = wb.active
            sheet.title = "Tab\u202e & more"
            sheet["A1"], sheet["B1"], sheet["A2"] = "[bold red]not markup[/]", "two\nlines\tand a tab", "‮gnp.exe"
            sheet["A3"] = "=HYPERLINK(\"http://example.invalid\",\"x\")"
            path = os.path.join(ws, "name with [brackets].xlsx")
            wb.save(path)
            pane = p.Pane()
            pane.show(state(path))
            text = plain(pane.draw(80, 12))
            self.assertIn("[bold red]not markup[/]", text)
            self.assertIn("& more", text)
            self.assertIn("name with [brackets].xlsx", text)
            self.assertIn("two / lines and a tab", text)
            for ch in ("\x1b", "‮", "\t", "\r", "\x07"):
                self.assertNotIn(ch, text)
        self.assertNotIn("\x1b", p._clean("a\x1b[2Jb\x00c\x7f"))

    def test_random_bytes_and_random_edits_never_get_past_a_plain_refusal(self):
        rng = random.Random(20261213)
        with sandbox() as (ws, _):
            sources = [raw(make(os.path.join(ws, name))) for make, name in ((workbook, "t.xlsx"), (deck, "d.pptx"), (document, "r.docx"))]
            for n in range(60 * FUZZ):
                data = bytearray(rng.choice(sources))
                for _ in range(rng.randint(1, 30)):
                    at = rng.randrange(len(data))
                    data[at:at + rng.randint(0, 40)] = rng.randbytes(rng.randint(0, 40))
                path = os.path.join(ws, f"fuzz{n}" + rng.choice((".xlsx", ".pptx", ".docx", ".csv")))
                with open(path, "wb") as f:
                    f.write(bytes(data))
                try:
                    pane = p.Pane()
                    pane.show(state(path))
                    pane.draw(rng.randint(20, 90), rng.randint(4, 40))
                except p.PreviewError:
                    pass   # anything else fails the test


class ChangeTests(unittest.TestCase):
    def test_changed_added_and_emptied_cells_are_found_sheet_by_sheet(self):
        with sandbox() as (ws, _):
            path = workbook(os.path.join(ws, "t.xlsx"))
            before = p.load(path)
            wb = openpyxl.load_workbook(path)
            sheet = wb["Tracker"]
            sheet["D5"], sheet["B20"], sheet["D6"] = "Complete", "New row", None
            sheet["E5"].number_format = "0.0"        # the same number written another way is a change to what is seen
            wb["Contacts"]["A1"] = "Name"            # the same value again is not
            wb.create_sheet("Added")["A1"] = "x"     # a new sheet has nothing to be compared with
            wb.save(path)
            changed = p.changes(before, p.load(path))
            self.assertEqual(changed, {"cells": {"Tracker": {(5, 4), (20, 2), (6, 4), (5, 5)}}})
            self.assertEqual(p.count_said(changed), "4 cells changed")
            self.assertEqual(p.changes(None, before), {})
            self.assertEqual(p.changes(before, before), {})

    def test_an_inserted_slide_does_not_make_every_later_one_count_and_lines_are_told_apart(self):
        with sandbox() as (ws, _):
            path = deck(os.path.join(ws, "d.pptx"), slides=4)
            before = p.load(path)
            prs = toolset.slides._open_presentation(path)
            new = prs.slides.add_slide(prs.slide_layouts[1])
            new.shapes.title.text = "Inserted"
            toolset.slides._pptx_move_slide(prs, 4, 1)
            prs.slides[3].placeholders[1].text_frame.paragraphs[1].runs[0].text = "Second point, reworded"
            prs.save(path)
            after = p.load(path)
            changed = p.changes(before, after)
            self.assertEqual(changed["slides"], {1, 3})
            body = next(s for s in after.slides[3].shapes if s.kind == "text")
            self.assertEqual(changed["shapes"][3], {body.id: {1}})
            self.assertEqual(set(changed["shapes"][1].values()), {None})
            self.assertEqual(p.count_said(changed), "2 slides changed")

    def test_changed_paragraphs_of_a_document(self):
        with sandbox() as (ws, _):
            path = document(os.path.join(ws, "r.docx"))
            before = p.load(path)
            doc = docx.Document(path)
            doc.paragraphs[2].insert_paragraph_before("A new opening paragraph.")
            doc.save(path)
            self.assertEqual(p.changes(before, p.load(path)), {"paragraphs": {2}})


class DrawingTests(unittest.TestCase):
    def test_a_sheet_is_drawn_with_letters_numbers_frozen_rows_and_text_running_on(self):
        with sandbox() as (ws, _):
            sheet = p.load(workbook(os.path.join(ws, "t.xlsx"), rows=40)).sheets[0]
            rows, info = p.draw_sheet(sheet, 70, 12, 20, 0, {(27, 4)})
            text = plain(rows).split("\n")
            self.assertEqual(text[0].split(), ["A", "B", "C", "D", "E", "F"])
            self.assertIn("Bldg 1220 Cabling Upgrade: Project Tracker", text[1])   # runs on over B, C and D
            self.assertEqual(text[3].split()[:3], ["3", "#", "Task"])               # the frozen rows stay
            self.assertEqual(text[4].split()[:2], ["24", "21"])                     # then the rows scrolled to
            self.assertEqual(info["rows"], (24, 31, 44))
            self.assertTrue(info["more_down"] and not info["more_right"])
            marked = [span for span in rows[7].spans if span.style.bgcolor == p.CHANGED.bgcolor]
            self.assertEqual("".join(rows[7].plain[span.start:span.end] for span in marked).strip(), "Not started")
            narrow, info = p.draw_sheet(sheet, 30, 12, 0, 0, set())
            self.assertTrue(info["more_right"])
            self.assertLess(info["cols"][1], 6)

    def test_a_number_too_wide_for_its_column_is_not_cut_into_another_number(self):
        sheet = p.Sheet("s")
        sheet.cells[(1, 1)] = p.Cell("1,234,567.89", right=True)
        sheet.cells[(1, 2)] = p.Cell("x")
        sheet.finish()
        sheet.widths[1] = 5
        self.assertIn("#####", p.draw_sheet(sheet, 40, 3, 0, 0, set())[0][1].plain)

    def test_a_slide_is_drawn_in_its_shape_with_each_thing_where_it_is(self):
        with sandbox() as (ws, _):
            shot = p.load(deck(os.path.join(ws, "d.pptx")))
            rows = p.draw_slide(shot.slides[0], shot.ratio, 62, 30, {})
            text = plain(rows).split("\n")
            self.assertEqual(len(text), 19)                       # 60 cells across, 16:9, a cell twice as tall as wide
            self.assertTrue(text[0].startswith("┌") and text[-1].startswith("└"))
            title = next(n for n, row in enumerate(text) if "Slide title 1" in row)
            point = next(n for n, row in enumerate(text) if "• First point of slide 1" in row)
            self.assertLess(title, point)
            short = p.draw_slide(shot.slides[0], shot.ratio, 62, 10, {})
            self.assertEqual(len(short), 10)                      # a low pane gets a smaller picture of the same shape
            self.assertLess(cell_len(short[0].plain.strip()), 40)
            square = p.draw_slide(shot.slides[0], 3 / 4, 62, 40, {})
            self.assertGreater(len(square), len(rows))            # a 4:3 deck is taller
            empty = plain(p.draw_slide(p.Slide([]), 9 / 16, 40, 20, {}))
            self.assertIn("(empty slide)", empty)

    def test_a_slide_of_many_small_shapes_is_listed_row_by_row_instead_of_drawn_over_itself(self):
        shapes = [p.Shape(1, "title", (0.05, 0.02, 0.9, 0.08), lines=[(0, "Schedule")])]
        for row in range(6):
            for col, text in enumerate((str(row + 1), f"Step number {row + 1}", "Owner name", "18 Dec 26", "Under way")):
                shapes.append(p.Shape(10 + row * 5 + col, "text", (0.02 + col * 0.11, 0.2 + row * 0.04, 0.1, 0.035), lines=[(0, text)]))
        text = plain(p.draw_slide(p.Slide(shapes), 9 / 16, 62, 30, {22: None})).split("\n")
        self.assertIn("Schedule", text[1])
        self.assertIn("1  Step number 1  Owner name  18 Dec 26  Under way", text[2])
        self.assertIn("6  Step number 6  Owner name  18 Dec 26  Under way", text[7])
        marked = p.draw_slide(p.Slide(shapes), 9 / 16, 62, 30, {22: None})[4]
        self.assertEqual("".join(marked.plain[s.start:s.end] for s in marked.spans if s.style.bgcolor == p.CHANGED.bgcolor), "Owner name")
        low = plain(p.draw_slide(p.Slide(shapes), 9 / 16, 62, 8, {}))
        self.assertIn("… and", low)                                # what a low pane cannot list is counted

    def test_the_last_column_in_sight_is_shown_as_far_as_it_goes(self):
        sheet = p.Sheet("s")
        for r in range(1, 4):
            sheet.cells[(r, 1)] = p.Cell("field name " + "x" * 10)
            sheet.cells[(r, 2)] = p.Cell("a long value that goes on and on " * 2)
            sheet.cells[(r, 3)] = p.Cell("third")
        sheet.finish()
        rows, info = p.draw_sheet(sheet, 40, 5, 0, 0, set())
        self.assertIn("a long value… ", rows[1].plain)
        self.assertEqual((info["cols"][:2], info["more_right"]), ((1, 2), True))
        self.assertTrue(all(cell_len(row.plain) <= 40 for row in rows))

    def test_every_size_gives_exactly_that_many_rows_none_too_wide(self):
        rng = random.Random(7)
        with sandbox() as (ws, _):
            wb = openpyxl.Workbook()
            sheet = wb.active
            for r in range(1, 60):
                for c in range(1, 14):
                    if rng.random() < 0.6:
                        sheet.cell(r, c, rng.choice(["表計算ソフト", "a" * rng.randint(1, 60), 12345.678, "é́x", "", "👍 ok", -3]))
            wb.save(os.path.join(ws, "w.xlsx"))
            prs = toolset.slides._open_presentation(deck(os.path.join(ws, "d.pptx")))
            prs.slides[0].shapes.title.text = "日本語のタイトル " * 6
            prs.slides[1].shapes.add_picture(io.BytesIO(_PNG), 0, 0, 3000000, 3000000)
            prs.save(os.path.join(ws, "d.pptx"))
            document(os.path.join(ws, "r.docx"))
            panes = []
            for name in ("w.xlsx", "d.pptx", "r.docx"):
                pane = p.Pane()
                pane.show(state(os.path.join(ws, name)))
                panes.append(pane)
            empty, failed = p.Pane(), p.Pane()
            failed.show({"path": "x.xlsx", "shot": None, "error": "It could not be read.", "changed": {}, "new": False})
            for _ in range(300 * FUZZ):
                pane = rng.choice(panes + [empty, failed])
                width, height = rng.randint(1, 140), rng.randint(1, 60)
                pane.scroll(rng.randint(-50, 50), rng.randint(-20, 20))
                if rng.random() < 0.3:
                    pane.go(rng.randint(-1, 4))
                rows = pane.draw(width, height)
                with self.subTest(width=width, height=height, tab=pane.tab, top=pane.top, left=pane.left):
                    self.assertEqual(len(rows), max(height, 4))
                    self.assertTrue(all("\n" not in row.plain for row in rows))
                    self.assertLessEqual(max(cell_len(row.plain) for row in rows), max(width, 20))
                    pane.click(rng.randint(0, width), rng.randint(0, height))

    def test_the_stand_in_characters_for_a_console_font(self):
        slide = p.Slide([p.Shape(1, "text", None, lines=[(0, "point")], bullets=True)])
        with mock.patch.dict(ui.star._STAR, plain=True):
            self.assertIn("- point", plain(p.draw_slide(slide, 9 / 16, 40, 20, {})))
            self.assertIn("- item", plain(p.draw_text([("bullet", "item")], 30, set())[0]))
        self.assertIn("• point", plain(p.draw_slide(slide, 9 / 16, 40, 20, {})))


_PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360606060000000050001a5f645400000000049454e44ae426082")


class PaneTests(unittest.TestCase):
    def test_new_changes_are_brought_into_sight_and_scrolling_is_then_left_alone(self):
        with sandbox() as (ws, _):
            path = workbook(os.path.join(ws, "t.xlsx"), rows=60)
            before = p.load(path)
            wb = openpyxl.load_workbook(path)
            wb["Tracker"]["F50"] = 1
            wb.save(path)
            pane = p.Pane()
            pane.show(state(path))
            self.assertIn("Task number 1 ", plain(pane.draw(40, 14)))
            pane.show(state(path, before))
            text = plain(pane.draw(40, 14))
            self.assertIn("1 cell changed", text)
            self.assertIn("\n 47  Not started", text)             # row 50, with a few rows kept above it
            self.assertIn("100%", text)                           # and its column, in a pane too narrow for A to F
            self.assertEqual(text.split("\n")[2].split(), ["D", "E", "F"])
            pane.scroll(down=-100)
            pane.show(state(path, before))                        # the same file read again, the same changes
            self.assertIn("\n  4  Not started", plain(pane.draw(40, 14)))
            self.assertTrue(pane.click(*_spot(pane, "changes")))  # the way back to them
            self.assertIn("\n 47  Not started", plain(pane.draw(40, 14)))

    def test_clicks_go_to_sheets_and_slides_and_the_ends_hold(self):
        with sandbox() as (ws, _):
            pane = p.Pane()
            pane.show(state(workbook(os.path.join(ws, "t.xlsx"))))
            pane.draw(60, 14)
            self.assertTrue(pane.click(*_spot(pane, "Contacts")))
            self.assertIn("Name", plain(pane.draw(60, 14)))
            self.assertFalse(pane.go(5) or pane.go(-1))
            self.assertFalse(pane.click(3, 6))                    # a click on the grid does nothing
            pane.show(state(deck(os.path.join(ws, "d.pptx"))))
            self.assertEqual(pane.tab, 0)                         # another file starts at its beginning
            self.assertIn("Slide 1 of 3", plain(pane.draw(60, 24)))
            self.assertTrue(pane.click(*_spot(pane, " > ")))
            self.assertIn("Slide 2 of 3", plain(pane.draw(60, 24)))
            pane.scroll(down=3)
            pane.scroll(down=3)
            pane.scroll(down=3)                                   # the wheel turns one slide a notch and stops at the last
            self.assertIn("Slide 3 of 3", plain(pane.draw(60, 24)))
            self.assertFalse(pane.step(1))
            self.assertFalse(pane.click(pane._drawn[1].plain.rindex(">"), 1))   # the arrow past the last slide is not live

    def test_many_sheets_keep_the_one_shown_on_the_row(self):
        shot = p.Shot("sheet")
        for n in range(30):
            sheet = p.Sheet(f"Sheet number {n}")
            sheet.cells[(1, 1)] = p.Cell(f"on {n}")
            sheet.finish()
            shot.sheets.append(sheet)
        pane = p.Pane()
        pane.show({"path": "many.xlsx", "shot": shot, "error": "", "changed": {}, "new": False})
        for tab in (0, 7, 29, 15):
            pane.go(tab)
            rows = pane.draw(50, 8)
            self.assertIn(f"Sheet number {tab} ", rows[1].plain)
            self.assertLessEqual(cell_len(rows[1].plain), 50)
            self.assertIn(f"on {tab}", plain(rows))

    def test_what_cannot_be_drawn_and_what_is_new_are_said(self):
        pane = p.Pane()
        self.assertIn("shows here while Eustace works on it", plain(pane.draw(60, 8)).replace("\n ", " "))
        pane.show({"path": os.path.join("c:", "x", "t.xlsx"), "shot": None, "error": "Another program has it locked just now.", "changed": {}, "new": False})
        text = plain(pane.draw(60, 8))
        self.assertIn("PREVIEW t.xlsx", text)
        self.assertIn("Another program has it locked just now.", text)
        with sandbox() as (ws, _):
            pane.show({**state(workbook(os.path.join(ws, "t.xlsx"))), "new": True})
            self.assertIn("new file", pane.draw(60, 8)[0].plain)


def _spot(pane, label):
    """Where in the pane as last drawn the clickable thing that says label is."""
    rows = pane._drawn
    for y, row in enumerate(rows):
        at = row.plain.find(label)
        if at >= 0 and any(start <= cell_len(row.plain[:at]) + 1 < end for start, end, _ in pane._spots[y]):
            return cell_len(row.plain[:at]) + 1, y
    raise AssertionError(f"nothing to click says {label!r}:\n{plain(rows)}")


class FeedTests(unittest.TestCase):
    def test_it_reads_the_watched_file_again_when_it_changes_and_marks_against_the_copy_from_before(self):
        with sandbox() as (ws, _):
            path = workbook(os.path.join(ws, "t.xlsx"))
            kept = os.path.join(ws, "0000.bin")
            shutil.copy(path, kept)
            woken, feed = [], p.Feed()
            feed.wake = lambda: woken.append(1)
            feed.poll()
            self.assertIsNone(feed.state)                # nothing is watched
            self.assertTrue(p.watch(path, before=kept))
            first = fed(feed)
            self.assertEqual((first["path"], first["changed"], first["new"]), (path, {}, False))
            self.assertTrue(woken)
            serial = feed.serial
            for _ in range(5):
                feed.poll()                              # nothing changed: nothing is read again
            time.sleep(0.1)
            self.assertEqual(feed.serial, serial)
            wb = openpyxl.load_workbook(path)
            wb["Tracker"]["D4"] = "Complete"
            wb.save(path)
            os.utime(path, ns=(time.time_ns() + 10**9, time.time_ns() + 10**9))
            self.assertEqual(fed(feed)["changed"], {"cells": {"Tracker": {(4, 4)}}})
            os.remove(path)
            feed.poll()
            time.sleep(0.05)
            self.assertEqual(feed.state["changed"], {"cells": {"Tracker": {(4, 4)}}})   # gone for a moment, as during a save: what was shown stays
            p.reset()
            feed.poll()
            self.assertIsNone(feed.state)

    def test_a_file_caught_half_way_through_a_save_is_read_again_and_a_broken_one_is_said(self):
        with sandbox() as (ws, _):
            path = os.path.join(ws, "t.xlsx")
            with open(path, "wb") as f:
                f.write(b"PK half a file")
            p.watch(path)
            feed = p.Feed()
            feed.poll()
            end = time.monotonic() + 5
            while feed._busy and time.monotonic() < end:
                time.sleep(0.01)
            self.assertIsNone(feed.state)                # just saved and unreadable: waited on, not announced
            workbook(path)
            os.utime(path, ns=(time.time_ns() + 10**9, time.time_ns() + 10**9))
            self.assertIsNotNone(fed(feed)["shot"])
            with open(path, "wb") as f:
                f.write(b"PK broken for good")
            os.utime(path, (time.time() - 60, time.time() - 60))
            broken = fed(feed)
            self.assertIsNone(broken["shot"])
            self.assertIn("not a file the preview can open", broken["error"])

    def test_the_tools_tell_the_pane_what_they_read_and_change(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, home):
            path = workbook(os.path.join(ws, "t.xlsx"))
            security.checkpoints._TURN["id"] += 1
            self.assertIn("Sheet: Tracker", toolset.files.read_file("t.xlsx"))
            security.checkpoints._note_reading("read_file", {"path": "t.xlsx"}, "### Sheet: Tracker")
            self.assertIsNone(p._WATCH["path"])          # reading alone does not bring the pane up
            other = deck(os.path.join(ws, "d.pptx"))
            p.watch(other)
            result = toolset.office.update_excel("t.xlsx", sheet_name="Tracker", cell_updates={"D4": "Complete"})
            self.assertIn("Success", result)
            self.assertEqual(p._WATCH["path"], path)
            kept = p._BEFORE[os.path.normcase(path)]
            self.assertTrue(kept.startswith(os.path.join(home, "checkpoints")))
            self.assertEqual(fed(p.Feed())["changed"], {"cells": {"Tracker": {(4, 4)}}})
            toolset.office.update_excel("t.xlsx", sheet_name="Tracker", cell_updates={"D5": "Complete"})    # the same request: still against its start
            self.assertEqual(p._BEFORE[os.path.normcase(path)], kept)
            self.assertEqual(fed(p.Feed())["changed"], {"cells": {"Tracker": {(4, 4), (5, 4)}}})
            toolset.office.update_excel("made.xlsx", cell_updates={"A1": "x"})
            self.assertEqual(p._BEFORE[os.path.normcase(os.path.join(ws, "made.xlsx"))], "")
            self.assertTrue(fed(p.Feed())["new"])
            toolset.textio.write_file("notes.txt", "hello")
            self.assertEqual(p._WATCH["path"], os.path.join(ws, "made.xlsx"))
            ui.commands._open_conversation({"messages": []}, [{"role": "system", "content": ""}])
            self.assertEqual((p._WATCH["path"], p._BEFORE), (None, {}))

    def test_nothing_about_the_pane_is_a_tool_or_reaches_the_model(self):
        names = [tool["function"]["name"] for tool in toolset.registry.TOOLS] if hasattr(toolset.registry, "TOOLS") else []
        self.assertFalse([name for name in names if "preview" in name])
        import json
        from _harness import REPO
        with open(os.path.join(REPO, "tests", "tools_schema.json"), encoding="utf-8") as f:
            self.assertNotIn("preview pane", json.dumps(json.load(f)).lower())
        with open(os.path.join(REPO, "system_prompt.md"), encoding="utf-8") as f:
            self.assertNotIn("/preview", f.read())


class CommandTests(unittest.TestCase):
    def run_command(self, arg):
        core.term.console.file.seek(0)
        core.term.console.file.truncate()
        ui.commands._cmd_preview({"messages": []}, arg)
        return " ".join(core.term.console.file.getvalue().split())

    def test_a_file_is_shown_by_name_and_only_a_kind_the_pane_draws(self):
        with sandbox() as (ws, home):
            path = workbook(os.path.join(ws, "my tracker.xlsx"))
            self.assertIn("Showing my tracker.xlsx", self.run_command('"my tracker.xlsx"'))
            self.assertEqual(p._WATCH["path"], path)
            self.assertIn("cannot show the pane", self.run_command("my tracker.xlsx"))   # no full-screen view in this test
            with open(os.path.join(ws, "notes.txt"), "w") as f:
                f.write("x")
            self.assertIn("notes.txt is none of those", self.run_command("notes.txt"))
            self.assertIn("There is no file nothing.xlsx", self.run_command("nothing.xlsx"))
            with open(security.guard.DENY_LIST_PATH, "w", encoding="utf-8") as f:
                f.write("*payroll*\n")
            shutil.copy(path, os.path.join(ws, "payroll 2026.xlsx"))
            self.assertIn("protected file", self.run_command("payroll 2026.xlsx"))
            if os.name == "nt":
                self.assertIn("cannot be used", self.run_command("\\\\server\\share\\t.xlsx"))
            self.assertEqual(p._WATCH["path"], path)

    def test_on_and_off_are_kept_and_moving_about_names_sheets_and_slides(self):
        with sandbox() as (ws, _):
            self.assertTrue(p.preview_wanted())
            self.assertIn("put away", self.run_command("off"))
            self.assertEqual((p.preview_wanted(), core.config._read_config()["preview"]), (False, False))
            self.assertIn("The preview is on", self.run_command(""))      # by itself it switches
            self.assertTrue(core.config._read_config()["preview"])
            self.assertIn("nothing in the preview to move about in", self.run_command("next"))
            self.assertIn("no file in the preview yet", self.run_command("open"))
            path = workbook(os.path.join(ws, "t.xlsx"))
            p.watch(path)
            p.PANE.show(fed(p.FEED))
            self.run_command("next")
            self.assertEqual(p.PANE.tab, 1)
            self.assertIn("no such sheet: the file has 2", self.run_command("next"))
            self.run_command("1")
            self.assertEqual(p.PANE.tab, 0)
            self.run_command("contacts")
            self.assertEqual(p.PANE.tab, 1)
            self.run_command("prev")
            self.assertEqual(p.PANE.tab, 0)
            self.assertIn("no one sheet by that name", self.run_command("budget"))
            with mock.patch.object(os, "startfile", lambda path: None, create=True):
                self.assertIn("Opened a read-only copy of t.xlsx", self.run_command("open"))
            p.clear_copies()
            self.assertIn("/preview <file>", self.run_command("help"))

    def test_it_is_listed_and_its_files_are_completed(self):
        self.assertIn("/preview", ui.tips.COMMANDS)
        with sandbox() as (ws, _):
            workbook(os.path.join(ws, "tracker.xlsx"))
            os.mkdir(os.path.join(ws, "decks"))
            for name in ("notes.txt", "tool.ps1"):
                with open(os.path.join(ws, name), "w") as f:
                    f.write("x")
            offered = [value for value, _, _ in ui.widgets._completions_for("/preview ")]
            self.assertEqual(offered, ["decks" + os.sep, "tracker.xlsx"])
            self.assertEqual(ui.widgets._completions_for("/preview tr")[0][:2], ("tracker.xlsx", -2))


class InTheViewTests(unittest.TestCase):
    """The pane in the Textual view: it comes when there is a file, takes the top of a wider side column, and
    goes with Ctrl+P, a narrow window, or another conversation."""

    def setUp(self):
        self.activity = {k: list(v) for k, v in security.checkpoints._ACTIVITY.items()}
        security.checkpoints._ACTIVITY.update(using=[], changed=[])

    def tearDown(self):
        toolset.plan.set_tasks([])
        security.checkpoints._ACTIVITY.update(self.activity)

    def sit(self, script, size=(130, 36)):
        async def waited(pilot, view):
            await T.until(pilot, view, lambda: view.mode == "input")
            await script(pilot, view)
        box = {}
        with mock.patch.object(T.tv, "PREVIEW_POLL_SECONDS", 0.05):
            return T.sitting(lambda: T.waiting(box)(), waited, size=size)

    async def up(self, pilot, view, path=None):
        await T.until(pilot, view, lambda: p.PANE.state is not None and (path is None or p.PANE.state["path"] == path) and view._part("#pane").display)
        await pilot.pause(0.1)

    def test_the_pane_comes_with_a_file_widens_the_column_and_shares_it_with_the_panel(self):
        async def script(pilot, view):
            self.assertIsNone(T.shown(view, "#side"))
            full = view.body_size()[0]
            toolset.plan.set_tasks([{"text": "Read the tracker", "status": "in_progress"}])
            view.invalidate()
            await pilot.pause(0.1)
            self.assertEqual(view._part("#side").size.width, 32)
            self.assertFalse(view._part("#pane").display)
            p.watch(self.book)
            await self.up(pilot, view)
            side, pane = view._part("#side"), view._part("#pane")
            self.assertEqual(side.size.width, round(130 * 0.45))
            self.assertEqual(view.body_size()[0], full - side.size.width - 1)
            self.assertEqual(tv.SIDE_PANEL_WIDTH, side.size.width)
            text = str(pane.render())
            self.assertIn("PREVIEW t.xlsx", text)
            self.assertIn("Task number 1", text)
            self.assertIn("PROGRESS · 0 OF 1", T.shown(view, "#side-progress"))
            self.assertGreaterEqual(pane.size.height, 36 * 3 // 5)
            self.assertEqual(pane.size.height + view._part("#side-progress").size.height, side.size.height)
            await pilot.press("ctrl+p")
            await pilot.pause(0.1)
            self.assertFalse(pane.display)
            self.assertEqual((side.size.width, tv.SIDE_PANEL_WIDTH), (32, 32))
            self.assertFalse(core.config._read_config()["preview"])
            self.assertIn("Preview off", T.shown(view, "#hints"))
            toolset.plan.set_tasks([])
            view.invalidate()
            await pilot.pause(0.1)
            self.assertIsNone(T.shown(view, "#side"))             # with the pane away and nothing else, no column
            await pilot.press("ctrl+p")
            await self.up(pilot, view)
            self.assertEqual(pane.size.height, side.size.height)  # nothing in the panel: the pane has the column
            await pilot.resize_terminal(90, 36)
            await pilot.pause(0.4)
            self.assertIsNone(T.shown(view, "#side"))             # too narrow a window
            await pilot.resize_terminal(130, 36)
            await pilot.pause(0.4)
            self.assertTrue(pane.display)
            await pilot.press("ctrl+b")
            await pilot.pause(0.1)
            self.assertIsNone(T.shown(view, "#side"))             # Ctrl+B puts the whole column away, pane and all

        with sandbox() as (ws, _):
            self.book = workbook(os.path.join(ws, "t.xlsx"))
            self.sit(script)

    def test_a_change_on_disk_shows_by_itself_and_clicks_the_wheel_and_keys_move_about(self):
        async def script(pilot, view):
            p.watch(self.book, before=self.kept)
            await self.up(pilot, view)
            pane = view._part("#pane")
            self.assertNotIn("changed", str(pane.render()))
            wb = openpyxl.load_workbook(self.book)
            wb["Tracker"]["D5"] = "Complete"
            wb.save(self.book)
            os.utime(self.book, ns=(time.time_ns() + 10**9, time.time_ns() + 10**9))
            await T.until(pilot, view, lambda: p.PANE.state["changed"])
            await pilot.pause(0.1)
            drawn = pane.render()
            self.assertIn("1 cell changed", drawn.plain)
            at = drawn.plain.index("Complete")
            styles = {str(span.style) for span in drawn.spans if span.start <= at < span.end}
            self.assertTrue(any("#12361a" in style for style in styles), styles)
            x, y = _spot(p.PANE, "Contacts")
            await pilot.click(pane, offset=(x, y))
            await pilot.pause(0.1)
            self.assertIn("Phone", str(pane.render()))
            await pilot.press("alt+left")
            await pilot.pause(0.1)
            self.assertIn("Task number 1 ", str(pane.render()))
            top, side_at = p.PANE.top, view._part("#side").scroll_y
            await pilot._post_mouse_events([T.tv.events.MouseScrollDown], pane, offset=(5, 8))
            await pilot.pause(0.1)
            self.assertGreater(p.PANE.top, top)
            self.assertEqual(view._part("#side").scroll_y, side_at)   # the wheel over the pane moves the sheet, not the column
            view.app.action_theme()
            await pilot.pause(0.1)
            light = {str(span.style) for span in pane.render().spans}
            self.assertFalse(any("#12361a" in style or "#161618" in style for style in light), light)
            p.watch(self.deck)
            await self.up(pilot, view, self.deck)
            self.assertIn("Slide 1 of 3", str(pane.render()))
            await pilot.press("alt+right")
            await pilot.pause(0.1)
            self.assertIn("Slide 2 of 3", str(pane.render()))
            self.assertEqual(view.composer.text, "")              # none of it typed into the box

        with sandbox() as (ws, _):
            self.book, self.deck = workbook(os.path.join(ws, "t.xlsx"), rows=60), deck(os.path.join(ws, "d.pptx"))
            self.kept = os.path.join(ws, "kept.bin")
            shutil.copy(self.book, self.kept)
            self.sit(script)

    def test_the_edge_sets_the_panes_own_width_and_a_new_conversation_empties_it(self):
        async def script(pilot, view):
            p.watch(self.book)
            await self.up(pilot, view)
            divider, side = view._part("#divider"), view._part("#side")
            at = divider.region.x
            await pilot.mouse_down(divider)
            await pilot.hover(offset=(at + 8, 5))
            await pilot.mouse_up(offset=(at + 8, 5))
            await pilot.pause(0.1)
            self.assertEqual(side.size.width, round(130 * 0.45) - 8)
            config = core.config._read_config()
            self.assertEqual((config["preview_width"], config.get("side_width")), (round(130 * 0.45) - 8, None))
            self.assertEqual(view.panel_width, 32)                # the panel's own width is not touched
            at = divider.region.x
            await pilot.mouse_down(divider)
            await pilot.hover(offset=(at - 60, 5))                # the conversation keeps its columns
            await pilot.mouse_up(offset=(at - 60, 5))
            await pilot.pause(0.1)
            self.assertEqual(side.size.width, 130 - T.tv.PREVIEW_MAIN_COLUMNS)
            view._ui_reset_side_width()
            await pilot.pause(0.1)
            self.assertEqual(side.size.width, round(130 * 0.45))
            ui.commands._open_conversation({"messages": []}, [{"role": "system", "content": ""}])
            view.invalidate()
            await T.until(pilot, view, lambda: p.PANE.state is None)
            await pilot.pause(0.1)
            self.assertIsNone(T.shown(view, "#side"))

        with sandbox() as (ws, _):
            self.book = workbook(os.path.join(ws, "t.xlsx"))
            self.sit(script)



class TrueMarksTests(unittest.TestCase):
    """The marks show what a change changed, and nothing else."""

    def _book(self, change=lambda sheet: None, cached=True):
        import openpyxl
        wb = openpyxl.Workbook()
        sheet = wb.active
        sheet.title = "Actions"
        sheet.append(["ID", "Task", "Budget", "Spent", "Left"])
        for n in range(1, 9):
            sheet.append([f"A-{n:02}", f"Task {n}", 1000 * n, 100 * n, f"=C{n + 1}-D{n + 1}"])
        sheet.append(["Total", None, "=SUM(C2:C9)", "=SUM(D2:D9)", "=SUM(E2:E9)"])
        change(sheet)
        buf = io.BytesIO()
        wb.save(buf)
        data = buf.getvalue()
        if cached:      # as Excel saves it: every formula with its result
            import re as _re
            out = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as dst:
                for item in src.infolist():
                    blob = src.read(item.filename)
                    if item.filename == "xl/worksheets/sheet1.xml":
                        blob = _re.sub(rb"<f>([^<]*)</f><v\s*/>|<f>([^<]*)</f><v></v>", lambda m: b"<f>" + (m.group(1) or m.group(2)) + b"</f><v>7</v>", blob)
                    dst.writestr(item, blob)
            data = out.getvalue()
        return p.shot_of(data, "sheet")

    def test_a_save_that_drops_formula_results_marks_only_the_cell_that_changed(self):
        before = self._book()
        self.assertFalse(before.sheets[0].cells[(2, 5)].formula)       # Excel's file shows results
        after = self._book(lambda sheet: sheet.__setitem__("B3", "Task two, renamed"), cached=False)
        self.assertTrue(after.sheets[0].cells[(2, 5)].formula)         # ours shows the formulas
        changed = p.changes(before, after)
        self.assertEqual(changed, {"cells": {"Actions": {(3, 2)}}})
        self.assertEqual(p.count_said(changed), "1 cell changed")

    def test_a_row_put_in_marks_that_row_and_a_changed_formula_is_still_seen(self):
        def insert(sheet):
            sheet.insert_rows(5)
            for c, value in enumerate(["A-NEW", "New task", 50, 5, "=C5-D5"], start=1):
                sheet.cell(5, c, value)
            for n in range(6, 11):
                sheet.cell(n, 5, f"=C{n}-D{n}")
            for c, letter in ((3, "C"), (4, "D"), (5, "E")):
                sheet.cell(11, c, f"=SUM({letter}2:{letter}10)")
        changed = p.changes(self._book(), self._book(insert, cached=False))
        self.assertEqual(changed, {"cells": {"Actions": {(5, 1), (5, 2), (5, 3), (5, 4), (5, 5)}}})
        grown = p.changes(self._book(), self._book(lambda sheet: sheet.__setitem__("C10", "=SUM(C2:C8)"), cached=False))
        self.assertEqual(grown, {"cells": {"Actions": {(10, 3)}}})

    def test_a_removed_row_slide_and_paragraph_are_counted(self):
        changed = p.changes(self._book(), self._book(lambda sheet: sheet.delete_rows(4), cached=True))
        self.assertEqual(changed.get("removed"), (1, "row"))
        before, after = p.Shot("slides"), p.Shot("slides")
        make = lambda title: p.Slide([p.Shape(2, "title", (0, 0, 1, 1), lines=[(0, title)])])
        before.slides, after.slides = [make("One"), make("Two"), make("Three")], [make("One"), make("Three")]
        self.assertEqual(p.count_said(p.changes(before, after)), "1 slide removed")
        one, two = p.Shot("text"), p.Shot("text")
        one.paragraphs, two.paragraphs = [("body", "a"), ("body", "b"), ("body", "c")], [("body", "a"), ("body", "c")]
        self.assertEqual(p.count_said(p.changes(one, two)), "1 paragraph removed")

    def test_a_changed_table_cell_on_a_slide_is_marked(self):
        before, after = p.Shot("slides"), p.Shot("slides")
        table = lambda cost: p.Slide([p.Shape(3, "table", (0, 0, 1, 1), rows=[["Unit", "Cost"], ["IT", cost]])])
        before.slides, after.slides = [table("$60,000")], [table("$65,900")]
        self.assertEqual(p.changes(before, after), {"slides": {0}, "shapes": {0: {3: {1}}}})

    def test_a_file_that_is_gone_is_said_to_be_gone(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            import openpyxl
            path = os.path.join(ws, "t.xlsx")
            wb = openpyxl.Workbook()
            wb.active["A1"] = "x"
            wb.save(path)
            p.watch(path)
            feed = p.Feed()
            self.assertIsNotNone(fed(feed)["shot"])
            os.remove(path)
            with mock.patch.object(p, "GONE_SECONDS", 0.0):
                state = fed(feed)
            self.assertIsNone(state["shot"])
            self.assertIn("no longer there", state["error"])


if __name__ == "__main__":
    unittest.main()
