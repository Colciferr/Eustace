"""insert_tracker_row and update_tracker_row: rows go into and are changed in a table that sits inside a layout
(banner, header row, data, blank spacer, merged footer banner) without row numbers and without disturbing it."""
import os
import random
import stat
import unittest
import zipfile
from datetime import datetime, timedelta

import openpyxl
from openpyxl.comments import Comment
from openpyxl.formatting.rule import CellIsRule, FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.table import Table

from _harness import RecordingApproval, sandbox
from eustace import security, toolset
from test_office import MACRO_MAIN, make_xlsm

THIN = Side(style="thin", color="999999")
BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
BANNER = dict(font=Font(bold=True, color="FFFFFF"), fill=PatternFill("solid", fgColor="502B85"), alignment=Alignment(horizontal="center"))
HEAD = dict(font=Font(bold=True), fill=PatternFill("solid", fgColor="D9E1F2"), border=BOX, alignment=Alignment(wrap_text=True))
BODY = dict(font=Font(name="Calibri", size=10), fill=PatternFill("solid", fgColor="F7F7F7"), border=BOX,
            alignment=Alignment(wrap_text=True, vertical="top"))
ACTIONS = ["Action ID", "Action Owner", "Task", "Priority", "Target/Suspense", "Status"]
TIMELINE = ["Date", "Milestone / Event", "Key Parties", "Details / Impact", "Source"]


def look(cell, style):
    for name, value in style.items():
        setattr(cell, name, value)


def banner(ws, row, width, text="CUI"):
    ws.cell(row, 1, text)
    ws.merge_cells(start_row=row, end_row=row, start_column=1, end_column=width)
    look(ws.cell(row, 1), BANNER)


def table(ws, top, headers, rows, height=30):
    """Header row at `top`, the rows under it. Returns the last row."""
    for c, h in enumerate(headers, 1):
        look(ws.cell(top, c, h), HEAD)
    for r, row in enumerate(rows, top + 1):
        for c, v in enumerate(row, 1):
            look(ws.cell(r, c, v), BODY)
        ws.row_dimensions[r].height = height
    return top + len(rows)


def make_tracker(path="tracker.xlsx", real_dates=False):
    """A workbook laid out like a project tracker: four tabs, each with a merged CUI banner in row 1, a table, one
    blank spacer row and a merged CUI footer."""
    day = (lambda s: datetime.strptime(s, "%Y-%m-%d")) if real_dates else (lambda s: s)
    wb = openpyxl.Workbook()
    ov = wb.active
    ov.title = "Overview"
    banner(ov, 1, 2)
    ov["A3"] = "MSL-100 Removal Project"
    last = table(ov, 5, ["Field", "Value"], [["Status", "On track"], ["Latest Update (2026-11-20)", "Survey done"], ["Blockers", "None"]])
    banner(ov, last + 2, 2)                                                    # rows 5-8, footer 10

    at = wb.create_sheet("Action Tracker")
    banner(at, 1, 6)
    last = table(at, 3, ACTIONS, [["A-01", "MY ACTION (TSgt Davis)", "Send PWS to CO", "High", "2026-11-25", "Open"],
                                  ["A-02", "WAITING ON INTERNAL", "CE dig permit", "Med", "2026-12-01", "Open"],
                                  ["A-03", "CLOSED", "Site survey", "Low", "2026-11-10", "Done"]])
    owners = DataValidation(type="list", formula1='"MY ACTION (TSgt Davis),WAITING ON INTERNAL,CLOSED"')
    owners.add(f"B4:B{last}")
    at.add_data_validation(owners)
    at.conditional_formatting.add(f"A4:F{last}", FormulaRule(formula=['$B4="CLOSED"'], fill=PatternFill("solid", bgColor="DDDDDD")))
    at.conditional_formatting.add(f"D4:D{last}", CellIsRule(operator="equal", formula=['"High"'], font=Font(color="FF0000")))
    banner(at, last + 2, 6)                                                    # rows 3-6, footer 8
    at.print_area = f"A1:F{last + 2}"
    for letter, width in zip("ABCDEF", [10, 24, 40, 10, 16, 12]):
        at.column_dimensions[letter].width = width

    tl = wb.create_sheet("Timeline & History")
    banner(tl, 1, 5)
    last = table(tl, 3, TIMELINE, [[day("2026-10-01"), "Kickoff", "SCXP, CE", "Scope agreed", "Email"],
                                   [day("2026-11-10"), "Site survey", "SCXP", "Survey complete", "Notes"],
                                   [day("2026-11-20"), "PWS draft", "CONS", "Draft sent", "Email"]])
    banner(tl, last + 2, 5)                                                    # rows 3-6, footer 8
    for letter, width in zip("ABCDE", [12, 28, 18, 50, 14]):
        tl.column_dimensions[letter].width = width

    sc = wb.create_sheet("Specs & Contacts")
    banner(sc, 1, 4)
    sc["A3"] = "Section A: Site and Technical Facts"
    last = table(sc, 4, ["Item", "Detail"], [["Building", "4408"], ["Cable", "100-pair copper"]])       # rows 4-6
    sc.cell(last + 2, 1, "Section B: Points of Contact")                                               # row 8
    last = table(sc, last + 3, ["Name", "Org", "Email/DSN", "Role/Notes"],
                 [["Capt Smith", "374 CS/SCX", "DSN 225-0000", "Flight CC"], ["Mr. Tanaka", "374 CES", "DSN 225-1111", "Dig permits"]])
    banner(sc, last + 2, 4)                                                    # rows 9-11, footer 13
    wb.save(path)
    return path


def grid(path, sheet):
    """{row: [values]} of the rows that hold anything, as stored (formulas as formulas)."""
    ws = openpyxl.load_workbook(path)[sheet]
    return {r: list(row) for r, row in enumerate(ws.iter_rows(values_only=True), 1) if any(v is not None for v in row)}


def merges(path, sheet):
    return sorted(m.coord for m in openpyxl.load_workbook(path)[sheet].merged_cells.ranges)


def written_rows(result):
    return [int(line[1:line.index(":")]) for line in result.splitlines() if line.startswith("R")]


class TrackerCase(unittest.TestCase):
    def setUp(self):
        self.approval = RecordingApproval(default=True)
        ctx = sandbox(approval=self.approval)
        self.ws, _ = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)


class InsertIntoTrackerTests(TrackerCase):
    def test_timeline_rows_go_in_date_order_above_the_spacer_and_the_footer(self):
        make_tracker()
        result = toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [
            {"Date": "2026-11-15", "Milestone / Event": "CE meeting", "Details / Impact": "Dig window agreed"},
            {"Date": "2026-12-05", "Milestone / Event": "Award"},
            {"Date": "2026-09-01", "Milestone / Event": "Idea"}])
        self.assertIn("Success: added 3 row(s)", result)
        self.assertIn("in date order by 'Date'", result)
        self.assertEqual(written_rows(result), [4, 7, 9])
        self.assertIn("R7: 2026-11-15 | CE meeting |  | Dig window agreed | ", result)
        self.assertIn("header row 3, data rows 4 to 9", result)
        self.assertIn("Footer banner: row 11.", result)
        self.assertNotIn("Check the layout", result)
        rows = grid("tracker.xlsx", "Timeline & History")
        self.assertEqual(sorted(rows), [1, 3, 4, 5, 6, 7, 8, 9, 11])              # row 2 and the spacer (10) stay blank
        self.assertEqual(rows[1][0], "CUI")
        self.assertEqual(rows[3], TIMELINE)
        self.assertEqual([rows[r][0] for r in range(4, 10)],
                         ["2026-09-01", "2026-10-01", "2026-11-10", "2026-11-15", "2026-11-20", "2026-12-05"])
        self.assertEqual(rows[6], ["2026-11-10", "Site survey", "SCXP", "Survey complete", "Notes"])
        self.assertEqual(rows[11], ["CUI", None, None, None, None])
        self.assertEqual(merges("tracker.xlsx", "Timeline & History"), ["A11:E11", "A1:E1"])
        for sheet in ("Overview", "Action Tracker", "Specs & Contacts"):          # the other tabs are untouched
            with self.subTest(sheet=sheet):
                make_tracker("fresh.xlsx")
                self.assertEqual(grid("tracker.xlsx", sheet), grid("fresh.xlsx", sheet))
                self.assertEqual(merges("tracker.xlsx", sheet), merges("fresh.xlsx", sheet))

    def test_a_new_row_looks_like_its_neighbor(self):
        make_tracker()
        toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [
            {"Date": "2026-12-05", "Milestone / Event": "Award", "Details / Impact": "Contract awarded to the incumbent. " * 12}])
        ws = openpyxl.load_workbook("tracker.xlsx")["Timeline & History"]
        for col in range(1, 6):
            new, old = ws.cell(7, col), ws.cell(6, col)
            self.assertEqual((new.font.name, new.font.sz, new.fill.fgColor.rgb, new.border.left.style, new.alignment.wrap_text),
                             (old.font.name, old.font.sz, old.fill.fgColor.rgb, old.border.left.style, old.alignment.wrap_text))
        self.assertEqual(ws.cell(3, 1).font.b, True)                               # the header keeps its own look
        self.assertEqual(ws.row_dimensions[6].height, 30)
        self.assertGreater(ws.row_dimensions[7].height, 60)                        # tall enough to show the long entry
        self.assertEqual(ws.cell(9, 1).fill.fgColor.rgb, ws.cell(1, 1).fill.fgColor.rgb)   # the footer moved with its fill
        toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [{"Date": "2026-12-06", "Milestone / Event": "Short"}])
        self.assertEqual(openpyxl.load_workbook("tracker.xlsx")["Timeline & History"].row_dimensions[8].height, 30)

    def test_real_dates_are_kept_as_dates(self):
        make_tracker(real_dates=True)
        result = toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [{"Date": "15 Nov 2026", "Milestone / Event": "CE meeting"}])
        self.assertEqual(written_rows(result), [6])
        ws = openpyxl.load_workbook("tracker.xlsx")["Timeline & History"]
        self.assertEqual(ws["A6"].value, datetime(2026, 11, 15))
        self.assertEqual(ws["A6"].number_format, ws["A5"].number_format)
        self.assertIn("R6: 2026-11-15 | CE meeting", result)

    def test_newest_first_tables_stay_newest_first(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        table(ws, 1, ["Date", "Event"], [["20 Nov 2026", "c"], ["10 Nov 2026", "b"], ["1 Oct 2026", "a"]])
        wb.save("log.xlsx")
        result = toolset.tracker.insert_tracker_row("log.xlsx", "", [{"Date": "15 Nov 2026", "Event": "x"}, {"Date": "1 Dec 2026", "Event": "y"},
                                                         {"Date": "1 Jan 2026", "Event": "z"}])
        self.assertEqual(written_rows(result), [2, 4, 7])
        self.assertEqual([row[1] for row in grid("log.xlsx", "Sheet").values()], ["Event", "y", "c", "x", "b", "a", "z"])

    def test_a_table_that_is_not_in_date_order_gets_new_rows_at_the_end_unless_asked(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        table(ws, 1, ["Date", "Event"], [["2026-11-20", "c"], ["2026-10-01", "a"], ["2026-11-10", "b"]])
        wb.save("log.xlsx")
        result = toolset.tracker.insert_tracker_row("log.xlsx", "Sheet", [{"Date": "2026-10-15", "Event": "x"}])
        self.assertIn("at the end of the table", result)
        self.assertEqual(written_rows(result), [5])
        result = toolset.tracker.insert_tracker_row("log.xlsx", "Sheet", [{"Date": "2026-10-16", "Event": "y"}], order_by="Date")
        self.assertIn("not in order by 'Date'", result)
        self.assertEqual(written_rows(result), [6])                                # after 2026-10-15, the last earlier date
        self.assertIn("no date in 'Date'", toolset.tracker.insert_tracker_row("log.xlsx", "Sheet", [{"Date": "TBD", "Event": "z"}], order_by="date"))

    def test_order_by_none_adds_at_the_end(self):
        make_tracker()
        result = toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [{"Date": "2026-01-01", "Milestone / Event": "Old"}], order_by="none")
        self.assertEqual(written_rows(result), [7])
        self.assertIn("at the end of the table", result)

    def test_action_tracker_rows_take_the_dropdown_the_conditional_formats_and_the_print_area(self):
        make_tracker()
        result = toolset.tracker.insert_tracker_row("tracker.xlsx", "action tracker", [
            {"Action ID": "A-04", "action  owner": "MY ACTION (TSgt Davis)", "Task": "Call the CO"}])
        self.assertEqual(written_rows(result), [7])
        self.assertIn("at the end of the table", result)
        ws = openpyxl.load_workbook("tracker.xlsx")["Action Tracker"]
        self.assertEqual([c.value for c in ws[7]], ["A-04", "MY ACTION (TSgt Davis)", "Call the CO", None, None, None])
        self.assertEqual(str(ws.data_validations.dataValidation[0].sqref), "B4:B7")
        self.assertEqual({str(cf.sqref): [r.formula for r in cf.rules] for cf in ws.conditional_formatting},
                         {"A4:F7": [['$B4="CLOSED"']], "D4:D7": [['"High"']]})
        self.assertEqual(ws.print_area, "'Action Tracker'!$A$1:$F$9")
        self.assertEqual(sorted(m.coord for m in ws.merged_cells.ranges), ["A1:F1", "A9:F9"])

    def test_a_row_above_the_first_keeps_formats_whose_formulas_would_point_at_the_wrong_row(self):
        make_tracker()
        ws_name = "Action Tracker"
        result = toolset.tracker.insert_tracker_row("tracker.xlsx", ws_name, [{"Action ID": "A-00", "Target/Suspense": "2026-01-01"}], order_by="Target/Suspense")
        self.assertIn("not in order", result)
        self.assertEqual(written_rows(result), [4])
        ws = openpyxl.load_workbook("tracker.xlsx")[ws_name]
        self.assertEqual(str(ws.data_validations.dataValidation[0].sqref), "B4:B7")         # no row numbers in it: stretched up
        self.assertEqual({str(cf.sqref): [r.formula for r in cf.rules] for cf in ws.conditional_formatting},
                         {"A5:F7": [['$B5="CLOSED"']], "D4:D7": [['"High"']]})              # still reads its own row
        self.assertEqual(ws["A4"].fill.fgColor.rgb, ws["A5"].fill.fgColor.rgb)

    def test_a_row_in_the_upper_table_moves_the_lower_table_and_the_footer_down(self):
        make_tracker()
        result = toolset.tracker.insert_tracker_row("tracker.xlsx", "Specs & Contacts", [{"Item": "Vault", "Detail": "MH-12"}])
        self.assertEqual(written_rows(result), [7])
        result = toolset.tracker.insert_tracker_row("tracker.xlsx", "Specs & Contacts", [{"Name": "SSgt Lee", "Org": "374 CS"}])
        self.assertEqual(written_rows(result), [13])
        rows = grid("tracker.xlsx", "Specs & Contacts")
        self.assertEqual(sorted(rows), [1, 3, 4, 5, 6, 7, 9, 10, 11, 12, 13, 15])
        self.assertEqual(rows[7][:2], ["Vault", "MH-12"])
        self.assertEqual(rows[9][0], "Section B: Points of Contact")
        self.assertEqual(rows[10], ["Name", "Org", "Email/DSN", "Role/Notes"])
        self.assertEqual(rows[12][0], "Mr. Tanaka")
        self.assertEqual(rows[13], ["SSgt Lee", "374 CS", None, None])
        self.assertEqual(merges("tracker.xlsx", "Specs & Contacts"), ["A15:D15", "A1:D1"])

    def test_tables_with_the_same_headers_need_a_section(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws["A1"] = "Site facts"
        table(ws, 2, ["Item", "Detail"], [["Building", "4408"]])
        ws["A5"] = "Contract facts"
        table(ws, 6, ["Item", "Detail"], [["Type", "FFP"]])
        wb.save("specs.xlsx")
        result = toolset.tracker.insert_tracker_row("specs.xlsx", "Sheet", [{"Item": "Vault", "Detail": "MH-12"}])
        self.assertIn("2 tables on this sheet have these columns (header rows 2, 6)", result)
        self.assertIn("'section'", result)
        self.assertEqual(self.approval.calls, [])
        self.assertEqual(written_rows(toolset.tracker.insert_tracker_row("specs.xlsx", "Sheet", [{"Item": "CLIN", "Detail": "0001"}], section="contract facts")), [8])
        self.assertEqual(written_rows(toolset.tracker.insert_tracker_row("specs.xlsx", "Sheet", [{"Item": "Vault", "Detail": "MH-12"}], section="Site")), [4])
        self.assertEqual([r[0] for r in grid("specs.xlsx", "Sheet").values()],
                         ["Site facts", "Item", "Building", "Vault", "Contract facts", "Item", "Type", "CLIN"])
        self.assertIn("no cell on this sheet contains the section title 'Budget'",
                      toolset.tracker.insert_tracker_row("specs.xlsx", "Sheet", [{"Item": "x"}], section="Budget"))

    def test_mistakes_are_explained_before_the_user_is_asked_anything(self):
        make_tracker()
        with open("tracker.xlsx", "rb") as f:
            before = f.read()
        cases = {
            "it has no column 'Owner'": lambda: toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [{"Date": "2026-12-01", "Owner": "me"}]),
            "Row 3 has: Date | Milestone / Event": lambda: toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [{"Date": "2026-12-01", "Owner": "me"}]),
            "no row of column headers on this sheet has 'Owner'": lambda: toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [{"Owner": "me"}]),
            "no sheet named 'Timeline'. Sheets: Overview, Action Tracker": lambda: toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline", [{"Date": "x"}]),
            "File not found": lambda: toolset.tracker.insert_tracker_row("missing.xlsx", "Timeline & History", [{"Date": "x"}]),
            "'rows' must be a non-empty list": lambda: toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [["2026-12-01", "x"]]),
            "more than 50 rows": lambda: toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [{"Date": "x"}] * 51),
            "at most 32767 characters": lambda: toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [{"Date": "x" * 40000}]),
        }
        for expected, run in cases.items():
            with self.subTest(expected=expected):
                result = run()
                self.assertTrue(result.startswith("Error"), result)
                self.assertIn(expected, result)
        self.assertEqual(self.approval.calls, [])
        with open("tracker.xlsx", "rb") as f:
            self.assertEqual(f.read(), before)

    def test_the_user_sees_the_rows_and_a_diff_and_a_refusal_changes_nothing(self):
        make_tracker()
        with open("tracker.xlsx", "rb") as f:
            before = f.read()
        self.approval.default = False
        result = toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [{"Date": "2026-11-15", "Milestone / Event": "CE meeting"}])
        self.assertIn("Operation aborted", result)
        title, detail, diff = self.approval.calls[0]
        self.assertIn("Add 1 row to sheet 'Timeline & History'", title)
        self.assertIn("+ R6: 2026-11-15 | CE meeting", detail)
        self.assertNotIn("Note:", detail)     # nothing in this workbook is lost by a save, so nothing is said
        self.assertIn("\n+2026-11-15 | CE meeting |  |  | \n", diff)
        self.assertEqual([line for line in diff.splitlines() if line.startswith("-") and not line.startswith("---")], [])
        with open("tracker.xlsx", "rb") as f:
            self.assertEqual(f.read(), before)

    def test_a_file_that_changes_while_the_user_decides_is_not_overwritten(self):
        make_tracker()

        class EditsMeanwhile(RecordingApproval):
            def request_approval(self, *args, **kwargs):
                make_tracker("tracker.xlsx", real_dates=True)
                return super().request_approval(*args, **kwargs)

        security.paths.APPROVAL_HANDLER = EditsMeanwhile(default=True)
        result = toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [{"Date": "2026-11-15", "Milestone / Event": "CE meeting"}])
        self.assertIn("changed between preview and write", result)
        self.assertEqual(len(grid("tracker.xlsx", "Timeline & History")), 6)

    def test_text_that_starts_with_an_equals_sign_stays_text(self):
        make_tracker()
        toolset.tracker.insert_tracker_row("tracker.xlsx", "Action Tracker", [{"Action ID": "A-04", "Task": "=HYPERLINK(\"http://x\")"}])
        cell = openpyxl.load_workbook("tracker.xlsx")["Action Tracker"]["C7"]
        self.assertEqual((cell.value, cell.data_type), ('=HYPERLINK("http://x")', "s"))

    def test_an_empty_table_and_a_sheet_without_banners(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        banner(ws, 1, 2)
        table(ws, 3, ["Name", "Role"], [])
        banner(ws, 5, 2)
        plain = wb.create_sheet("Plain")
        plain.append(["Name", "Role"])
        plain.append(["a", "b"])
        wb.save("book.xlsx")
        result = toolset.tracker.insert_tracker_row("book.xlsx", "Sheet", [{"Name": "Lee", "Role": "PM"}])
        self.assertEqual(written_rows(result), [4])
        self.assertEqual(grid("book.xlsx", "Sheet"), {1: ["CUI", None], 3: ["Name", "Role"], 4: ["Lee", "PM"], 6: ["CUI", None]})
        self.assertEqual(merges("book.xlsx", "Sheet"), ["A1:B1", "A6:B6"])
        result = toolset.tracker.insert_tracker_row("book.xlsx", "Plain", [{"Name": "c"}, {"Role": "d"}])
        self.assertEqual(written_rows(result), [3, 4])
        self.assertNotIn("Footer banner", result)
        self.assertEqual(grid("book.xlsx", "Plain"), {1: ["Name", "Role"], 2: ["a", "b"], 3: ["c", None], 4: [None, "d"]})

    def test_a_damaged_layout_is_reported_and_not_made_worse(self):
        make_tracker()
        wb = openpyxl.load_workbook("tracker.xlsx")
        ws = wb["Timeline & History"]
        ws.append(["2026-11-30", "Appended below the footer by mistake"])           # row 9
        ws["H7"] = "a note beside the spacer row"
        wb.save("tracker.xlsx")
        result = toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [{"Date": "2026-12-05", "Milestone / Event": "Award"}])
        self.assertEqual(written_rows(result), [7])
        self.assertIn("Footer banner: row 9.", result)
        self.assertIn("Check the layout: rows 10 to 10 hold content below the footer banner.", result)
        rows = grid("tracker.xlsx", "Timeline & History")
        self.assertEqual(rows[7][:2], ["2026-12-05", "Award"])
        self.assertEqual(rows[8][7], "a note beside the spacer row")
        self.assertEqual(rows[10][1], "Appended below the footer by mistake")
        wb = openpyxl.load_workbook("tracker.xlsx")
        wb["Overview"].delete_rows(9)                                               # the spacer is gone: footer right under the table
        wb.save("tracker.xlsx")
        result = toolset.tracker.insert_tracker_row("tracker.xlsx", "Overview", [{"Field": "Risk", "Value": "Low"}])
        self.assertEqual(written_rows(result), [9])
        self.assertIn("Check the layout: 0 blank rows between the table and the footer banner", result)

    def test_formulas_names_links_and_comments_follow_the_rows_they_belong_to(self):
        make_tracker()
        wb = openpyxl.load_workbook("tracker.xlsx")
        tl, ov = wb["Timeline & History"], wb["Overview"]
        tl["G1"], tl["G2"], tl["G5"] = "=COUNTA(A4:A6)", "=B6&B3", "=A5&$A$6"
        ov["D5"], ov["D6"], ov["D7"] = "='Timeline & History'!B6", "=COUNTA('timeline & history'!A4:A6)+ROW(A6)", '="Timeline & History!A6"'
        wb.defined_names["LastEvent"] = DefinedName("LastEvent", attr_text="'Timeline & History'!$B$6")
        tl["B6"].hyperlink = "https://example.com/pws"
        tl["C6"].comment = Comment("who is CONS", "me")
        tl["B4"].hyperlink = "https://example.com/kickoff"
        wb.save("tracker.xlsx")
        result = toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [{"Date": "2026-11-15", "Milestone / Event": "CE meeting"}])
        self.assertEqual(written_rows(result), [6])
        wb = openpyxl.load_workbook("tracker.xlsx")
        tl, ov = wb["Timeline & History"], wb["Overview"]
        self.assertEqual((tl["G1"].value, tl["G2"].value, tl["G5"].value), ("=COUNTA(A4:A7)", "=B7&B3", "=A5&$A$7"))
        self.assertEqual((ov["D5"].value, ov["D6"].value, ov["D7"].value),
                         ("='Timeline & History'!B7", "=COUNTA('timeline & history'!A4:A7)+ROW(A6)", '="Timeline & History!A6"'))
        self.assertEqual(wb.defined_names["LastEvent"].attr_text, "'Timeline & History'!$B$7")
        self.assertEqual((tl["B7"].hyperlink.ref, tl["B7"].hyperlink.target), ("B7", "https://example.com/pws"))
        self.assertEqual((tl["B4"].hyperlink.ref, tl["B4"].hyperlink.target), ("B4", "https://example.com/kickoff"))
        self.assertIsNone(tl["B6"].hyperlink)
        self.assertEqual(tl["C7"].comment.text, "who is CONS")
        self.assertIsNone(tl["C6"].comment)

    def test_a_formula_that_cannot_be_followed_stops_the_insert(self):
        make_tracker()
        wb = openpyxl.load_workbook("tracker.xlsx")
        wb["Overview"]["D5"] = "=SUM(Overview:'Timeline & History'!A6)"
        wb.save("tracker.xlsx")
        result = toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [{"Date": "2026-11-15"}])
        self.assertIn("rows cannot be inserted safely because of the formula in 'Overview'!D5", result)
        self.assertIn("Add the row in Excel instead", result)
        self.assertEqual(self.approval.calls, [])
        # ... and it does not get in the way of a sheet it does not mention
        self.assertIn("Success", toolset.tracker.insert_tracker_row("tracker.xlsx", "Action Tracker", [{"Action ID": "A-04"}]))

    def test_merged_cells_tables_and_row_heights_move_with_their_rows(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        banner(ws, 1, 4)
        last = table(ws, 2, ["Date", "Event", "Notes", "More notes"], [["2026-01-01", "a", "n1", None], ["2026-02-01", "b", "n2", None],
                                                                       ["2026-03-01", "c", "n3", None]], height=20)
        for r in range(3, last + 1):
            ws.merge_cells(start_row=r, end_row=r, start_column=3, end_column=4)     # every data row merges its two note cells
        ws.merge_cells("F3:F5")                                                     # a label down the side of the table
        ws["F3"] = "FY26"
        ws.add_table(Table(displayName="Log", ref="A2:D5"))
        ws.row_dimensions[7].height = 44
        banner(ws, 7, 4)
        wb.save("log.xlsx")
        result = toolset.tracker.insert_tracker_row("log.xlsx", "Sheet", [{"Date": "2026-02-15", "Event": "x", "More notes": "lands in the merged pair"},
                                                              {"Date": "2026-04-01", "Event": "y"}])
        self.assertEqual(written_rows(result), [5, 7])
        ws = openpyxl.load_workbook("log.xlsx")["Sheet"]
        self.assertEqual(sorted(m.coord for m in ws.merged_cells.ranges),
                         ["A1:D1", "A9:D9", "C3:D3", "C4:D4", "C5:D5", "C6:D6", "C7:D7", "F3:F6"])
        self.assertEqual(ws["C5"].value, "lands in the merged pair")
        self.assertEqual(ws.tables["Log"].ref, "A2:D7")
        self.assertEqual(ws.row_dimensions[9].height, 44)
        self.assertEqual(ws.row_dimensions[6].height, 20)

    def test_a_computed_column_carries_on_into_the_new_row(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        banner(ws, 1, 4)
        last = table(ws, 3, ["ID", "Opened", "Days Open", 2026], [["A-1", datetime(2026, 11, 1), "=TODAY()-B4", 5],
                                                                 ["A-2", datetime(2026, 11, 5), "=TODAY()-B5", 7]])
        banner(ws, last + 2, 4)
        wb.save("log.xlsx")
        result = toolset.tracker.insert_tracker_row("log.xlsx", "Sheet", [{"ID": "A-3", "Opened": "7 Dec 2026", "2026": "9"},
                                                              {"ID": "A-4", "Days Open": "n/a"}])
        self.assertIn("R6: A-3 | 2026-12-07 | =TODAY()-B6 | 9", result)
        ws = openpyxl.load_workbook("log.xlsx")["Sheet"]
        self.assertEqual([c.value for c in ws[6]], ["A-3", datetime(2026, 12, 7), "=TODAY()-B6", 9])       # a number like its neighbor
        self.assertEqual([c.value for c in ws[7]], ["A-4", None, "n/a", None])                              # a value given wins

    def test_a_macro_workbook_keeps_its_macros(self):
        make_xlsm("tracker.xlsm")
        result = toolset.tracker.insert_tracker_row("tracker.xlsm", "", [{"name": "PWS", "status": "open"}])
        self.assertIn("Success", result)
        with zipfile.ZipFile("tracker.xlsm") as z:
            self.assertEqual(z.read("xl/vbaProject.bin"), b"FAKE-VBA-PROJECT")
            self.assertIn(MACRO_MAIN, z.read("[Content_Types].xml"))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root may write to a read-only file")
    def test_a_workbook_that_cannot_be_written_is_refused_before_the_user_is_asked(self):
        make_tracker()
        os.chmod("tracker.xlsx", stat.S_IREAD)
        self.addCleanup(os.chmod, "tracker.xlsx", stat.S_IREAD | stat.S_IWRITE)
        result = toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [{"Date": "2026-12-01"}])
        self.assertIn("open in Excel or marked read-only", result)
        self.assertEqual(self.approval.calls, [])

    def test_a_result_that_is_not_what_was_asked_for_is_never_saved(self):
        """The check before saving is what stands between a mistake in the row-moving code and a damaged tracker."""
        make_tracker()
        with open("tracker.xlsx", "rb") as f:
            before = f.read()
        real = toolset.tracker._xl_insert_rows

        def loses_the_footer_merge(wb, ws, idx, n, grow=0, **more):
            for m in [m.coord for m in ws.merged_cells.ranges if m.max_row >= idx]:
                ws.unmerge_cells(m)
            ws.insert_rows(idx, n)

        def moves_one_row_too_few(wb, ws, idx, n, grow=0, **more):
            real(wb, ws, idx + 1, n, grow)

        for broken in (loses_the_footer_merge, moves_one_row_too_few):
            with self.subTest(broken=broken.__name__):
                toolset.tracker._xl_insert_rows = broken
                self.addCleanup(setattr, toolset.tracker, "_xl_insert_rows", real)
                result = toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [{"Date": "2026-11-15", "Milestone / Event": "CE meeting"}])
                self.assertIn("failed its check, so nothing was saved", result)
                self.assertEqual(self.approval.calls, [])
                with open("tracker.xlsx", "rb") as f:
                    self.assertEqual(f.read(), before)

    def test_undo_brings_the_old_workbook_back(self):
        make_tracker()
        with open("tracker.xlsx", "rb") as f:
            before = f.read()
        security.checkpoints._TURN["id"] += 1
        toolset.tracker.insert_tracker_row("tracker.xlsx", "Timeline & History", [{"Date": "2026-12-05", "Milestone / Event": "Award"}])
        with open("tracker.xlsx", "rb") as f:
            self.assertNotEqual(f.read(), before)
        security.checkpoints.undo_last_turn()
        with open("tracker.xlsx", "rb") as f:
            self.assertEqual(f.read(), before)

    def test_random_layouts_agree_with_a_plain_list(self):
        """Whatever the layout, taking the new rows back out must leave exactly the sheet that was there before."""
        rng = random.Random(20261207)
        for trial in range(60):
            wb = openpyxl.Workbook()
            ws = wb.active
            width = rng.randint(2, 6)
            top = 1
            if rng.random() < 0.8:
                banner(ws, 1, width, rng.choice(["CUI", "CUI//SP-CTI", "UNCLASSIFIED"]))
                top = rng.choice([2, 3, 4])
            order = rng.choice(["rising", "falling", "none", "real"])
            days = [datetime(2026, 1, 1) + timedelta(days=rng.randint(0, 300)) for _ in range(rng.randint(0, 8))]
            if order != "none":
                days.sort(reverse=order == "falling")
            style = rng.choice(["%Y-%m-%d", "%d %b %Y", "%d-%b-%y", "%m/%d/%Y", "%b %d, %Y"])
            last = table(ws, top, ["Date"] + [f"Col {c}" for c in range(2, width + 1)],
                         [[d if order == "real" else d.strftime(style)] + [rng.choice(["x", "=text", 5, 2.5, "two\nlines", None]) for _ in range(width - 1)]
                          for d in days])
            if rng.random() < 0.85:
                banner(ws, last + 1 + rng.choice([0, 1, 1, 1, 2]), width, ws["A1"].value if top > 1 else "CUI")
            if rng.random() < 0.3:
                ws.cell(last + 6, 2, "a note far below")
            wb.save("f.xlsx")
            before = grid("f.xlsx", "Sheet")
            new = [{"Date": (datetime(2026, 1, 1) + timedelta(days=rng.randint(-20, 320))).strftime(rng.choice(["%Y-%m-%d", "%d %b %Y"])),
                    "col  2": f"new {trial}.{n}"} for n in range(rng.randint(1, 4))]
            result = toolset.tracker.insert_tracker_row("f.xlsx", "Sheet", new, order_by=rng.choice(["", "", "Date", "none"]))
            with self.subTest(trial=trial, order=order):
                self.assertIn("Success", result)
                rows = written_rows(result)
                self.assertEqual(len(rows), len(new))
                self.assertTrue(all(top < r <= last + len(new) for r in rows), (rows, top, last))
                after = grid("f.xlsx", "Sheet")
                self.assertEqual({r - sum(n < r for n in rows): v for r, v in after.items() if r not in rows}, before)
                self.assertEqual(sorted(after[r][1] for r in rows), sorted(n["col  2"] for n in new))
                if "in date order" in result and order != "none":
                    dates = [toolset.tracker._xl_date(after[r][0]) for r in range(top + 1, last + len(new) + 1)]
                    self.assertIn(dates, (sorted(dates), sorted(dates, reverse=True)))


class UpdateTrackerRowTests(TrackerCase):
    def test_a_row_is_found_by_its_action_id(self):
        make_tracker()
        result = toolset.tracker.update_tracker_row("tracker.xlsx", "Action Tracker", [
            {"find": {"Action ID": "a-02"}, "set": {"Status": "Closed", "Action Owner": "CLOSED"}}])
        self.assertIn("Success: updated 1 row (2 cells)", result)
        self.assertIn("R5: A-02 | CLOSED | CE dig permit | Med | 2026-12-01 | Closed", result)
        make_tracker("fresh.xlsx")
        expected = grid("fresh.xlsx", "Action Tracker")
        expected[5][1], expected[5][5] = "CLOSED", "Closed"
        self.assertEqual(grid("tracker.xlsx", "Action Tracker"), expected)
        self.assertEqual(merges("tracker.xlsx", "Action Tracker"), ["A1:F1", "A8:F8"])
        ws = openpyxl.load_workbook("tracker.xlsx")["Action Tracker"]
        self.assertEqual((ws["F5"].font.sz, ws["F5"].border.left.style, ws["F5"].alignment.wrap_text), (10, "thin", True))
        title, detail, diff = self.approval.calls[0]
        self.assertIn("Update 1 row on sheet 'Action Tracker'", title)
        self.assertIn("-A-02 | WAITING ON INTERNAL | CE dig permit | Med | 2026-12-01 | Open", diff)
        self.assertIn("+A-02 | CLOSED | CE dig permit | Med | 2026-12-01 | Closed", diff)

    def test_overview_fields_pocs_and_several_rows_in_one_call(self):
        make_tracker()
        result = toolset.tracker.update_tracker_row("tracker.xlsx", "Overview", [
            {"find": {"Field": "Latest Update (2026-11-20)"}, "set": {"Field": "Latest Update (2026-12-07)", "Value": "Award made"}},
            {"find": {"Field": "blockers"}, "set": {"Value": ""}}])
        self.assertIn("updated 2 rows (3 cells)", result)
        rows = grid("tracker.xlsx", "Overview")
        self.assertEqual((rows[7], rows[8]), (["Latest Update (2026-12-07)", "Award made"], ["Blockers", None]))
        result = toolset.tracker.update_tracker_row("tracker.xlsx", "Specs & Contacts", [{"find": {"Name": "Mr. Tanaka"}, "set": {"Email/DSN": "DSN 225-2222"}}])
        self.assertIn("R11: Mr. Tanaka | 374 CES | DSN 225-2222 | Dig permits", result)

    def test_no_row_or_several_rows_is_an_error_that_says_what_is_there(self):
        make_tracker()
        result = toolset.tracker.update_tracker_row("tracker.xlsx", "Action Tracker", [{"find": {"Action ID": "A-1"}, "set": {"Status": "Closed"}}])
        self.assertIn("update 1: no row has 'Action ID' = 'A-1'. 'Action ID' holds: A-01; A-02; A-03", result)
        result = toolset.tracker.update_tracker_row("tracker.xlsx", "Action Tracker", [{"find": {"Status": "Open"}, "set": {"Priority": "Low"}}])
        self.assertIn("rows 4, 5 all have 'Status' = 'Open'. Add another column to 'find'", result)
        result = toolset.tracker.update_tracker_row("tracker.xlsx", "Action Tracker", [{"find": {"Status": "Open", "Priority": "med"}, "set": {"Priority": "Low"}}])
        self.assertIn("R5: A-02 | WAITING ON INTERNAL | CE dig permit | Low", result)
        result = toolset.tracker.update_tracker_row("tracker.xlsx", "Action Tracker", [{"find": {"Action ID": "A-02"}, "set": {"Priority": "Low"}}])
        self.assertIn("the sheet already holds these values", result)
        result = toolset.tracker.update_tracker_row("tracker.xlsx", "Action Tracker", [{"find": {"Action ID": "A-02"}, "set": {"Owner": "me"}}])
        self.assertIn("it has no column 'Owner'", result)
        self.assertIn("must be a non-empty list of objects with a 'find' object and a 'set' object",
                      toolset.tracker.update_tracker_row("tracker.xlsx", "Action Tracker", [{"Action ID": "A-02", "Status": "Closed"}]))
        self.assertEqual(len(self.approval.calls), 1)                              # only the one change that could be made

    def test_dates_numbers_and_formulas(self):
        make_tracker(real_dates=True)
        wb = openpyxl.load_workbook("tracker.xlsx")
        ws = wb["Timeline & History"]
        ws["F3"], ws["F4"], ws["F5"], ws["G3"], ws["G5"] = "Days", 3, "=F4+1", "Check", "=LEN(B5)"
        wb.save("tracker.xlsx")
        result = toolset.tracker.update_tracker_row("tracker.xlsx", "Timeline & History", [
            {"find": {"Date": "10 Nov 2026"}, "set": {"Date": "2026-11-12", "Milestone / Event": "Site survey (slipped)"}},
            {"find": {"Days": "3"}, "set": {"Days": "14"}}])
        self.assertIn("Success", result)
        ws = openpyxl.load_workbook("tracker.xlsx")["Timeline & History"]
        self.assertEqual((ws["A5"].value, ws["B5"].value, ws["F4"].value, ws["F5"].value), (datetime(2026, 11, 12), "Site survey (slipped)", 14, "=F4+1"))
        result = toolset.tracker.update_tracker_row("tracker.xlsx", "Timeline & History", [{"find": {"Milestone / Event": "Site survey (slipped)"}, "set": {"Check": "x"}}])
        self.assertIn("'Check' in row 5 holds a formula, which this tool does not replace", result)

    def test_a_long_entry_makes_its_row_taller_and_never_shorter(self):
        make_tracker()
        toolset.tracker.update_tracker_row("tracker.xlsx", "Timeline & History", [{"find": {"Milestone / Event": "Kickoff"}, "set": {"Details / Impact": "Scope agreed with CE. " * 20}},
                                                                      {"find": {"Milestone / Event": "PWS draft"}, "set": {"Source": "Call"}}])
        ws = openpyxl.load_workbook("tracker.xlsx")["Timeline & History"]
        self.assertGreater(ws.row_dimensions[4].height, 80)
        self.assertEqual((ws.row_dimensions[5].height, ws.row_dimensions[6].height), (30, 30))


class AppendBelowAFooterTests(TrackerCase):
    def test_update_excel_will_not_append_below_a_banner(self):
        make_tracker()
        with open("tracker.xlsx", "rb") as f:
            before = f.read()
        result = toolset.office.update_excel("tracker.xlsx", "Timeline & History", append_rows=[["2026-12-05", "Award"]])
        self.assertIn("ends with a footer row (row 8: CUI)", result)
        self.assertIn("insert_tracker_row", result)
        self.assertEqual(self.approval.calls, [])
        with open("tracker.xlsx", "rb") as f:
            self.assertEqual(f.read(), before)
        # setting cells, new sheets and plain sheets are as before
        self.assertIn("Success", toolset.office.update_excel("tracker.xlsx", "Timeline & History", cell_updates={"H1": "x"}))
        self.assertIn("Success", toolset.office.update_excel("tracker.xlsx", "Scratch", append_rows=[["a"]]))
        self.assertIn("Success", toolset.office.update_excel("tracker.xlsx", "Scratch", append_rows=[["CUI training due"]]))
        self.assertIn("Success", toolset.office.update_excel("tracker.xlsx", "Scratch", append_rows=[["b"]]))


class TrackerHelperTests(unittest.TestCase):
    def test_dates_are_read_however_they_are_written(self):
        for text, expected in {
            "2026-11-05": (2026, 11, 5), "2026/11/5": (2026, 11, 5), "20261105": (2026, 11, 5), "5 Nov 2026": (2026, 11, 5),
            "05-Nov-26": (2026, 11, 5), "5Nov26": (2026, 11, 5), "5 November 2026": (2026, 11, 5), "Nov 5, 2026": (2026, 11, 5),
            "November 5th 2026": (2026, 11, 5), "11/5/2026": (2026, 11, 5), "11/5/26": (2026, 11, 5), "Nov 2026": (2026, 11, 1),
            "Thu, 5 Nov 2026": (2026, 11, 5), "2026-11-05 1430": (2026, 11, 5, 14, 30), "5 Nov 2026 14:30 JST": (2026, 11, 5, 14, 30),
            "2026-11-05T09:05:00": (2026, 11, 5, 9, 5), " 2026-11-05 (est.)": (2026, 11, 5),
        }.items():
            with self.subTest(text=text):
                self.assertEqual(toolset.tracker._xl_date(text), datetime(*expected))
        for text in ("", "TBD", "Week of 5 Nov", "2026-13-45", "31 Feb 2026", "5 Foo 2026", "12345", "Q1 FY27", None, 46000):
            with self.subTest(text=text):
                self.assertIsNone(toolset.tracker._xl_date(text))

    def test_formulas_follow_inserted_rows_the_way_excel_moves_them(self):
        def shift(formula, home=True, title="Log", idx=5, n=2):
            return toolset.tracker._xl_shift_formula(formula, home, title, idx, n)

        for formula, expected in {
            "=A4+A5+A6": "=A4+A7+A8", "=SUM(A1:A4)": "=SUM(A1:A4)", "=SUM(A1:A5)": "=SUM(A1:A7)", "=SUM(A5:A9)": "=SUM(A7:A11)",
            "=SUM($A$2:$A$9)": "=SUM($A$2:$A$11)", "=SUM(5:9)": "=SUM(7:11)", "=SUM(A:A)": "=SUM(A:A)", "=A5:INDEX(B:B,9)": "=A7:INDEX(B:B,9)",
            '=IF(A5="A5",LOG10(5),ROW())': '=IF(A7="A5",LOG10(5),ROW())', "=Other!A5+A5": "=Other!A5+A7", "=Log!A5": "=Log!A7",
            "='Log'!A5": "='Log'!A7", "=Tbl[Col]+MyName5+ZZZ9": "=Tbl[Col]+MyName5+ZZZ9", "=[1]Log!A5": "=[1]Log!A5",
            "='[Book 2.xlsx]Log'!A5": "='[Book 2.xlsx]Log'!A5", "=XFD5+XFE5": "=XFD7+XFE5", "=A1048576": "=A1048576", "= A5 + B6 ": "= A7 + B8 ",
        }.items():
            with self.subTest(formula=formula):
                self.assertEqual(shift(formula), expected)
        self.assertEqual(shift("=A5+Log!A5+'log'!$B$9", home=False), "=A5+Log!A7+'log'!$B$11")       # on another sheet
        self.assertEqual(shift("=A5+Other!A5", home=False), "=A5+Other!A5")
        self.assertEqual(shift("='It''s'!A5", home=False, title="It's"), "='It''s'!A7")
        self.assertEqual(shift("Log!$A$5:$A$9", home=False), "Log!$A$7:$A$11")                       # stored without "=": names, dropdowns
        for formula in ("=SUM(Log:Other!A5)", "=Log!A5:Log!A9", "=A5#"):
            with self.subTest(formula=formula):
                with self.assertRaises(ValueError):
                    shift(formula)

    def test_ranges_move_stretch_and_grow(self):
        for (coord, grow), expected in {
            ("A1:B4", 0): "A1:B4", ("A1:B5", 0): "A1:B7", ("A5:B9", 0): "A7:B11", ("C7", 0): "C9", ("C4", 0): "C4",
            ("A2:B4", 4): "A2:B6",      # ends on the row above the new ones: takes them in
            ("A2:B3", 4): "A2:B3", ("A5:B9", 5): "A5:B11",      # starts on the row below the new ones: takes them in
            ("A6:B9", 5): "A8:B11", ("A1:A1048576", 0): "A1:A1048576", ("D:D", 4): "D:D",
        }.items():
            with self.subTest(coord=coord, grow=grow):
                self.assertEqual(toolset.tracker._xl_shift_coord(coord, 5, 2, grow), expected)

BUDGET = ["Item", "Owner", "Cost", "Status"]


def make_budget(path="budget.xlsx", strict=False):
    """A table that ends in a Total row, with the things around it that point at its rows: a second total out to
    the side, a name, a summary sheet, a dropdown fed from a list sheet and a chart."""
    from openpyxl.chart import BarChart, Reference
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Budget"
    last = table(ws, 1, BUDGET, [["Survey", "Lee", 1200, "Open"], ["Permit", "Ortiz", 300, "Closed"], ["Trench", "Lee", 4500, "Open"]])   # rows 2-4
    ws.cell(5, 1, "Total").font = Font(bold=True)
    ws.cell(5, 3, "=SUM(C2:C4)").font = Font(bold=True)
    ws.cell(5, 3).border = Border(top=Side(style="double"))
    ws["F1"], ws["F2"] = "Open items", '=COUNTIF($D$2:$D$4,"Open")'
    wb.defined_names["Costs"] = DefinedName("Costs", attr_text="Budget!$C$2:$C$4")
    lists = wb.create_sheet("Lists")
    for r, word in enumerate(["Open", "In work", "Closed"], 1):
        lists.cell(r, 1, word)
    status = DataValidation(type="list", formula1="=Lists!$A$1:$A$3", showErrorMessage=strict)
    status.add(f"D2:D{last}")
    ws.add_data_validation(status)
    summary = wb.create_sheet("Summary")
    summary["A1"], summary["B1"] = "Spent", "=SUM(Budget!C2:C4)"
    pick = DataValidation(type="list", formula1="=Budget!$A$2:$A$4")
    pick.add("A5")
    summary.add_data_validation(pick)
    chart = BarChart()
    chart.add_data(Reference(ws, min_col=3, min_row=1, max_row=4), titles_from_data=True)
    chart.set_categories(Reference(ws, min_col=1, min_row=2, max_row=4))
    summary.add_chart(chart, "D2")
    wb.save(path)
    return path


class TotalsAndWhatPointsAtTheTableTests(TrackerCase):
    """A new row belongs above the Total row, and what adds the table up has to take it in: what a careful person
    does by hand after Excel inserts the row."""

    def add(self, rows, path="budget.xlsx", **more):
        return toolset.tracker.insert_tracker_row(path, "Budget", rows, **more)

    def test_a_new_row_goes_above_the_total_row_and_looks_like_a_data_row(self):
        make_budget()
        result = self.add([{"Item": "Backfill", "Owner": "Ortiz", "Cost": "$900", "Status": "open"}])
        self.assertIn("Success", result)
        self.assertIn("R5: Backfill | Ortiz | 900 | Open", result)
        self.assertIn("Totals row: row 6.", result)
        ws = openpyxl.load_workbook("budget.xlsx")["Budget"]
        self.assertEqual([c.value for c in ws[5][:4]], ["Backfill", "Ortiz", 900, "Open"])     # a number, and the list's spelling
        self.assertEqual((ws["A6"].value, ws["C6"].value), ("Total", "=SUM(C2:C5)"))
        self.assertFalse(ws["C5"].font.bold)                    # the data rows' look, not the Total row's
        self.assertTrue(ws["C6"].font.bold)
        self.assertEqual(ws["C5"].fill.fgColor.rgb, ws["C4"].fill.fgColor.rgb)

    def test_everything_that_took_in_the_last_data_row_takes_in_the_new_one(self):
        make_budget()
        result = self.add([{"Item": "Backfill", "Cost": 900}, {"Item": "Seed", "Cost": 50}])
        self.assertIn("Stretched to take in the new rows:", result)
        self.assertIn("C2:C6 (was C2:C4)", result)
        wb = openpyxl.load_workbook("budget.xlsx")
        ws = wb["Budget"]
        self.assertEqual(ws["C7"].value, "=SUM(C2:C6)")
        self.assertEqual(ws["F2"].value, '=COUNTIF($D$2:$D$6,"Open")')
        self.assertEqual(wb.defined_names["Costs"].attr_text, "Budget!$C$2:$C$6")
        self.assertEqual(wb["Summary"]["B1"].value, "=SUM(Budget!C2:C6)")
        self.assertEqual(wb["Summary"].data_validations.dataValidation[0].formula1, "=Budget!$A$2:$A$6")
        self.assertEqual(str(ws.data_validations.dataValidation[0].sqref), "D2:D6")            # the new rows have the dropdown
        with zipfile.ZipFile("budget.xlsx") as z:
            chart = next(z.read(n).decode() for n in z.namelist() if "charts/chart" in n)
        self.assertIn("$C$2:$C$6", chart)
        self.assertIn("$A$2:$A$6", chart)
        self.assertIn("Stretched to take in the new rows:", self.approval.calls[0][1])

    def test_a_range_that_ends_on_its_own_row_is_a_running_total_and_is_left_alone(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Budget"
        table(ws, 1, ["Item", "Cost", "So far"], [["a", 1, "=SUM(B$2:B2)"], ["b", 2, "=SUM(B$2:B3)"], ["c", 3, "=SUM(B$2:B4)"]])
        wb.save("budget.xlsx")
        self.assertIn("Success", self.add([{"Item": "d", "Cost": 4}]))
        ws = openpyxl.load_workbook("budget.xlsx")["Budget"]
        self.assertEqual([ws.cell(r, 3).value for r in range(2, 6)], ["=SUM(B$2:B2)", "=SUM(B$2:B3)", "=SUM(B$2:B4)", "=SUM(B$2:B5)"])
        self.assertEqual(ws["A5"].value, "d")              # every row adds something up, and none of them is a totals row

    def test_a_row_in_date_order_in_the_middle_stretches_nothing_twice(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Budget"
        table(ws, 1, ["Date", "Cost"], [[datetime(2026, 1, 5), 1], [datetime(2026, 2, 5), 2], [datetime(2026, 3, 5), 3]])
        ws["A5"], ws["B5"] = "Total", "=SUM(B2:B4)"
        wb.save("budget.xlsx")
        result = self.add([{"Date": "2026-01-20", "Cost": 9}, {"Date": "2026-04-01", "Cost": 7}])
        self.assertIn("Success", result)
        ws = openpyxl.load_workbook("budget.xlsx")["Budget"]
        self.assertEqual([ws.cell(r, 2).value for r in range(2, 8)], [1, 9, 2, 3, 7, "=SUM(B2:B6)"])

    def test_a_value_that_is_not_on_a_strict_dropdown_is_refused_with_the_choices(self):
        make_budget(strict=True)
        with open("budget.xlsx", "rb") as f:
            before = f.read()
        result = self.add([{"Item": "Backfill", "Status": "Done"}])
        self.assertIn("'Status' has a dropdown in this table and 'Done' is not on its list. Use one of: Open; In work; Closed", result)
        self.assertEqual(self.approval.calls, [])
        result = toolset.tracker.update_tracker_row("budget.xlsx", "Budget", [{"find": {"Item": "Permit"}, "set": {"Status": "finished"}}])
        self.assertIn("update 1: 'Status' has a dropdown", result)
        with open("budget.xlsx", "rb") as f:
            self.assertEqual(f.read(), before)
        result = toolset.tracker.update_tracker_row("budget.xlsx", "Budget", [{"find": {"Item": "Survey"}, "set": {"Status": "in WORK"}}])
        self.assertIn("Success", result)
        self.assertEqual(openpyxl.load_workbook("budget.xlsx")["Budget"]["D2"].value, "In work")

    def test_a_value_that_is_not_on_a_lenient_dropdown_is_saved_and_said(self):
        make_budget()
        result = self.add([{"Item": "Backfill", "Status": "Done"}])
        self.assertIn("Success", result)
        self.assertIn("'Status' has a dropdown (Open; In work; Closed); 'Done' is not on its list.", result)
        self.assertIn("'Done' is not on its list", self.approval.calls[0][1])

    def test_two_values_for_one_merged_cell_are_both_kept(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Budget"
        table(ws, 1, ["Item", "Note", "More"], [["a", "one note across both", None]])
        ws.merge_cells("B2:C2")
        wb.save("budget.xlsx")
        self.assertIn("Success", self.add([{"Item": "b", "Note": "spans"}]))
        ws = openpyxl.load_workbook("budget.xlsx")["Budget"]
        self.assertEqual(sorted(m.coord for m in ws.merged_cells.ranges), ["B2:C2", "B3:C3"])     # one value: merged like its neighbor
        self.assertIn("Success", self.add([{"Item": "c", "Note": "left", "More": "right"}]))
        ws = openpyxl.load_workbook("budget.xlsx")["Budget"]
        self.assertEqual([c.value for c in ws[4]], ["c", "left", "right"])
        self.assertEqual(sorted(m.coord for m in ws.merged_cells.ranges), ["B2:C2", "B3:C3"])
        result = toolset.tracker.update_tracker_row("budget.xlsx", "Budget", [{"find": {"Item": "a"}, "set": {"Note": "x", "More": "y"}}])
        self.assertIn("'Note' and 'More' are one merged cell in row 2 (B2); give it one value", result)

    def test_a_table_with_another_beside_it_is_its_own_table_and_is_never_cut_through(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Budget"
        table(ws, 1, ["Name", "Role"], [["Lee", "PM"], ["Ortiz", "CE"]])
        for r, row in enumerate([["Vendor", "Value"], ["Acme", 1], ["Bolt", 2], ["Cask", 3], ["Dune", 4], ["Total", "=SUM(E2:E5)"]], 1):
            ws.cell(r, 4, row[0]), ws.cell(r, 5, row[1])
        wb.save("budget.xlsx")
        with open("budget.xlsx", "rb") as f:
            before = f.read()
        result = self.add([{"Name": "Park", "Role": "QA"}])
        self.assertIn("columns D to E hold something else beside this table down to row 6, and a new sheet row at row 4 would cut through it", result)
        self.assertEqual(self.approval.calls, [])
        with open("budget.xlsx", "rb") as f:
            self.assertEqual(f.read(), before)
        result = self.add([{"Vendor": "Echo", "Value": 5}])                 # the longer table has nothing beside its end
        self.assertIn("R6: Echo | 5", result)
        ws = openpyxl.load_workbook("budget.xlsx")["Budget"]
        self.assertEqual((ws["D7"].value, ws["E7"].value, ws["A3"].value), ("Total", "=SUM(E2:E6)", "Ortiz"))
        result = toolset.tracker.update_tracker_row("budget.xlsx", "Budget", [{"find": {"Name": "Ortiz"}, "set": {"Role": "Lead"}}])
        self.assertIn("R3: Ortiz | Lead", result)
        self.assertNotIn("Bolt", result)

    def test_a_blank_row_inside_the_data_is_pointed_out(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Budget"
        table(ws, 1, ["Item", "Cost"], [["a", 1], ["b", 2], [None, None], ["c", 3], ["d", 4]])
        wb.save("budget.xlsx")
        result = self.add([{"Item": "e", "Cost": 5}])
        self.assertIn("Check the layout: row 5 is blank and rows 6 to 7 below it hold more entries under these columns.", result)
        self.assertIn("Check the layout: row 5 is blank", self.approval.calls[0][1])
        self.assertEqual(openpyxl.load_workbook("budget.xlsx")["Budget"]["A4"].value, "e")

    def test_a_date_with_slashes_is_read_the_way_the_column_shows_its_dates(self):
        for number_format, typed, expected in (("dd/mm/yyyy", "03/04/2026", datetime(2026, 4, 3)), ("m/d/yyyy", "03/04/2026", datetime(2026, 3, 4)),
                                               ("m/d/yyyy", "25/12/2026", datetime(2026, 12, 25)), ('[$-809]d "of" mmmm yyyy', "3.4.2026", datetime(2026, 4, 3))):
            with self.subTest(number_format=number_format, typed=typed):
                wb = openpyxl.Workbook()
                ws = wb.active
                ws.title = "Budget"
                table(ws, 1, ["Date", "Item"], [[datetime(2026, 1, 5), "a"]])
                ws["A2"].number_format = number_format
                wb.save("budget.xlsx")
                self.assertIn("Success", self.add([{"Date": typed, "Item": "b"}], order_by="none"))
                ws = openpyxl.load_workbook("budget.xlsx")["Budget"]
                self.assertEqual((ws["A3"].value, ws["A3"].number_format), (expected, number_format))


if __name__ == "__main__":
    unittest.main()
