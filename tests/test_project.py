"""update_project and project_status: one PROJECT.md per project folder mirrors the tracker workbook's tables,
the two are kept in step in one approved write, hand edits on either side are found and folded in, and status
questions are answered from the record with the day counts worked out."""
import datetime as dt
import io
import os
import random
import time
import unittest

import openpyxl

from rich.cells import cell_len
from rich.console import Console

from _harness import RecordingApproval, sandbox
from eustace import core, security, toolset
from test_tracker import banner, grid, make_tracker, merges, table

BOOK = os.path.join("proj", "MSL_Project_Tracker.xlsx")
RECORD = os.path.join("proj", "PROJECT.md")
TABS = ["Overview", "Action Tracker", "Timeline & History", "Specs & Contacts"]


def record():
    with open(RECORD, encoding="utf-8") as f:
        return f.read()


def section(name, text=None):
    """{first cell: [the other cells]} of one table of the record."""
    _, _, tables = toolset.project._pf_parse(record() if text is None else text)
    t = next(t for t in tables if t.title == name)
    return {row[0]: row[1:] for row in t.rows}


def rewrite(old, new):
    """A hand edit of the record, saved a moment later than anything before it."""
    text = record()
    assert old in text, old
    with open(RECORD, "w", encoding="utf-8", newline="\n") as f:
        f.write(text.replace(old, new))
    later(RECORD)


def later(path, seconds=5):
    stamp = max(os.path.getmtime(RECORD) if os.path.exists(RECORD) else 0, os.path.getmtime(BOOK)) + seconds
    os.utime(path, (stamp, stamp))


def in_excel(change):
    """A hand edit of the workbook, saved a moment later than anything before it."""
    wb = openpyxl.load_workbook(BOOK)
    change(wb)
    wb.save(BOOK)
    later(BOOK)


def grid_of(data, sheet):
    """grid() of a workbook held as bytes."""
    import io
    ws = openpyxl.load_workbook(io.BytesIO(data))[sheet]
    return {r: list(row) for r, row in enumerate(ws.iter_rows(values_only=True), 1) if any(v is not None for v in row)}


def step(n, name, start, end, done="", after=""):
    """One change that writes a step of the schedule."""
    return {"table": "Schedule", "values": {"Step": n, "Name": name, "Start": start, "End": end, "Done": done, "Depends on": after}}


def book_bytes():
    with open(BOOK, "rb") as f:
        return f.read()


def in_step(case):
    """The record and the workbook hold the same cells, the layout of every tab is whole, and a further update
    finds nothing to do."""
    wb = openpyxl.load_workbook(BOOK)
    _, _, tables = toolset.project._pf_parse(record())
    notes = []
    links = toolset.project._pf_links(wb, {ws.title: toolset.tracker._xl_rows(ws) for ws in wb.worksheets}, tables, notes)
    case.assertEqual(notes, [])
    case.assertEqual(len(links), 5)
    for t, ws, found, shared in links:
        held = [texts for _, texts, _ in toolset.project._pf_wb_rows(ws, found, [c for _, c in shared])]
        case.assertEqual([[row[i] for i, _ in shared] for row in t.rows], held, t.title)
        rows = toolset.tracker._xl_rows(ws)
        case.assertEqual([n for n in toolset.tracker._xl_layout_notes(rows, toolset.tracker._xl_find_table(rows, [t.headers[i] for i, _ in shared], t.section))
                          if n.startswith("Check")], [], t.title)
    for name in TABS:
        case.assertEqual(len(merges(BOOK, name)), 2, name)      # the banner and the footer
    before = (record(), book_bytes())
    case.assertIn("Nothing to change", toolset.project.update_project("proj"))
    case.assertEqual((record(), book_bytes()), before)


class ProjectCase(unittest.TestCase):
    def setUp(self):
        self.approval = RecordingApproval(default=True)
        ctx = sandbox(approval=self.approval)
        self.ws, _ = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        saved = toolset.project._pf_today
        toolset.project._pf_today = lambda: dt.date(2026, 12, 7)
        self.addCleanup(setattr, toolset.project, "_pf_today", saved)
        os.makedirs("proj")
        make_tracker(BOOK, real_dates=True)

    def start(self):
        self.assertIn("Success: project record created", toolset.project.update_project("proj"))


class CreateTests(ProjectCase):
    def test_a_record_is_made_from_the_tracker_without_touching_it(self):
        before = book_bytes()
        result = toolset.project.update_project("proj")
        self.assertIn("Tracker MSL_Project_Tracker.xlsx: not changed.", result)
        self.assertIn("Action Tracker (3 rows)", result)
        self.assertEqual(book_bytes(), before)
        self.assertEqual(len(self.approval.calls), 1)
        self.assertIn("Create project record", self.approval.calls[0][0])
        meta, _, tables = toolset.project._pf_parse(record())
        self.assertEqual(meta["tracker"], "MSL_Project_Tracker.xlsx")
        self.assertEqual([t.title for t in tables], ["Overview", "Action Tracker", "Timeline & History",
                                                     "Specs & Contacts / Section A: Site and Technical Facts",
                                                     "Specs & Contacts / Section B: Points of Contact"])
        self.assertEqual(section("Timeline & History")["2026-11-10"], ["Site survey", "SCXP", "Survey complete", "Notes"])
        self.assertEqual(section("Overview")["Blockers"], ["None"])
        in_step(self)

    def test_a_second_call_asks_nothing_and_writes_nothing(self):
        self.start()
        before = (record(), book_bytes(), os.path.getmtime(RECORD))
        self.assertIn("Nothing to change", toolset.project.update_project(RECORD))
        self.assertEqual((record(), book_bytes(), os.path.getmtime(RECORD)), before)
        self.assertEqual(len(self.approval.calls), 1)

    def test_declining_leaves_both_files_alone(self):
        self.approval.default = False
        before = book_bytes()
        self.assertIn("User did NOT approve", toolset.project.update_project("proj", [{"table": "Overview", "values": {"Field": "Risk", "Value": "Low"}}]))
        self.assertFalse(os.path.exists(RECORD))
        self.assertEqual(book_bytes(), before)

    def test_a_folder_with_no_tracker_keeps_a_record_alone(self):
        os.makedirs("bare")
        self.assertIn("no PROJECT.md and no tracker workbook", toolset.project.update_project("bare"))
        self.assertIn("no table named 'Schedule'", toolset.project.update_project("bare", [{"table": "Schedule", "values": {"Step": "1"}}]))
        result = toolset.project.update_project("bare", [{"table": "Schedule", "values": {"Step": "1", "Name": "Survey", "Start": "2026-12-01", "End": "2026-12-12", "Done": ""}}], create=True)
        self.assertIn("Success", result)
        with open(os.path.join("bare", "PROJECT.md"), encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn("synced", text)
        self.assertIn("| 1 | Survey | 2026-12-01 | 2026-12-12 |", text)

    def test_which_workbook_is_the_tracker(self):
        openpyxl.Workbook().save(os.path.join("proj", "Budget.xlsx"))
        self.start()                                         # the one with 'tracker' in its name
        self.assertEqual(toolset.project._pf_parse(record())[0]["tracker"], "MSL_Project_Tracker.xlsx")
        os.makedirs("two")
        for name in ("A_Tracker.xlsx", "B_Tracker.xlsx"):
            make_tracker(os.path.join("two", name))
        self.assertIn("has 2 workbooks (A_Tracker.xlsx, B_Tracker.xlsx)", toolset.project.update_project("two"))
        self.assertIn("Success", toolset.project.update_project("two", tracker="B_Tracker.xlsx"))
        with open(os.path.join("two", "PROJECT.md"), encoding="utf-8") as f:
            self.assertIn("tracker: B_Tracker.xlsx", f.read())
        self.assertIn("Nothing to change", toolset.project.update_project("two"))      # the record now says which

    def test_a_tracker_in_another_folder_is_asked_about_by_its_own_path(self):
        change = [{"table": "Action Tracker", "values": {"Action ID": "A-02", "Status": "Closed"}}]
        elsewhere = os.path.join(os.path.dirname(os.getcwd()), "shared", "Other_Tracker.xlsx")
        os.makedirs(os.path.dirname(elsewhere))
        make_tracker(elsewhere)
        os.makedirs("lone")
        before = open(elsewhere, "rb").read()
        # refused at the read: the workbook is another folder's, so the outside-read question comes first
        self.approval.default = False
        self.assertIn("did NOT approve reading the tracker", toolset.project.update_project("lone", change, tracker=elsewhere))
        self.assertEqual([c[0] for c in self.approval.calls], ["Read project tracker outside the working directory"])
        # the record's own question, then one for the workbook by its own path; refusing that one saves nothing
        del self.approval.calls[:]
        self.approval.answers = [True, True, False]
        self.assertIn("did NOT approve changing the tracker workbook", toolset.project.update_project("lone", change, tracker=elsewhere))
        self.assertEqual([c[0].split(":")[0] for c in self.approval.calls],
                         ["Read project tracker outside the working directory", "Create project record and tracker", "Update tracker workbook"])
        self.assertEqual((open(elsewhere, "rb").read(), os.listdir("lone")), (before, []))
        # a rule (or auto mode, or a plan) that covers the record's folder does not cover the workbook
        from test_permissions import write_config
        write_config(core.env.EUSTACE_HOME, allow=[f"update_project({os.path.realpath('lone').replace(os.sep, '/')}/**)"])
        del self.approval.calls[:]
        self.approval.default, self.approval.current_tool = True, "update_project"
        self.assertIn("Success", toolset.project.update_project("lone", change, tracker=elsewhere))
        self.assertEqual([c[0].split(":")[0] for c in self.approval.calls],
                         ["Read project tracker outside the working directory", "Update tracker workbook"])
        self.assertNotEqual(open(elsewhere, "rb").read(), before)
        # a tracker in the project's own folder is covered by the record's question, as before
        del self.approval.calls[:]
        self.approval.current_tool = ""
        self.start()
        self.assertEqual([c[0].split(":")[0] for c in self.approval.calls], ["Create project record"])

    def test_a_renamed_tracker_is_found_again(self):
        self.start()
        os.rename(BOOK, os.path.join("proj", "MSL-100 Tracker v2.xlsx"))
        result = toolset.project.update_project("proj", [{"table": "Overview", "values": {"Field": "Blockers", "Value": "CE permit"}}])
        self.assertIn("Tracker MSL-100 Tracker v2.xlsx: 1 change(s) written", result)
        self.assertIn("tracker: MSL-100 Tracker v2.xlsx", record())


class ChangeTests(ProjectCase):
    def test_one_call_changes_the_record_and_the_tracker_together(self):
        self.start()
        result = toolset.project.update_project("proj", [
            {"table": "Action Tracker", "values": {"Action ID": "A-02", "Status": "Closed", "Action Owner": "CLOSED"}},
            {"table": "Action Tracker", "values": {"Action ID": "A-04", "Task": "Book outage window", "Target/Suspense": "2026-12-15"}},
            {"table": "Timeline & History", "values": {"Date": "15 Nov 2026", "Milestone / Event": "CE meeting", "Details / Impact": "Permit | agreed"}},
            {"table": "Overview", "find": {"Field": "Latest Update (2026-11-20)"}, "values": {"Field": "Latest Update (2026-12-07)", "Value": "Permit agreed"}},
            {"table": "points of contact", "values": {"Name": "SSgt Lee", "Org": "374 CS"}},
            {"table": "Section A", "values": {"Item": "Vault", "Detail": "MH-12"}},
        ])
        self.assertIn("Success: project record updated", result)
        self.assertEqual(len(self.approval.calls), 2)        # one question for both files
        title, detail, diff = self.approval.calls[1]
        self.assertIn("Update project record and tracker", title)
        self.assertIn("MSL_Project_Tracker.xlsx [Specs & Contacts]", diff)
        self.assertIn("PROJECT.md", diff)
        at = grid(BOOK, "Action Tracker")
        self.assertEqual(at[5][:2] + at[5][5:], ["A-02", "CLOSED", "Closed"])
        self.assertEqual(at[7], ["A-04", None, "Book outage window", None, "2026-12-15", None])
        self.assertEqual(at[9][0], "CUI")
        tl = grid(BOOK, "Timeline & History")
        self.assertEqual(tl[6], [dt.datetime(2026, 11, 15), "CE meeting", None, "Permit | agreed", None])     # in date order, a real date
        self.assertEqual(grid(BOOK, "Overview")[7], ["Latest Update (2026-12-07)", "Permit agreed"])
        sc = grid(BOOK, "Specs & Contacts")
        self.assertEqual(sc[7][:2], ["Vault", "MH-12"])                       # Section A grew ...
        self.assertEqual(sc[9][0], "Section B: Points of Contact")           # ... and Section B moved down whole
        self.assertEqual(sc[13][:2], ["SSgt Lee", "374 CS"])
        self.assertEqual(sc[15][0], "CUI")
        self.assertEqual(section("Timeline & History")["2026-11-15"], ["CE meeting", "", "Permit | agreed", ""])
        self.assertIn("Permit &#124; agreed", record())
        self.assertLessEqual({os.path.realpath(RECORD), os.path.realpath(BOOK)}, {p for p, _ in security.checkpoints._ACTIVITY["changed"]})    # /undo covers both
        in_step(self)

    def test_what_the_model_has_to_correct(self):
        self.start()
        before = (record(), book_bytes())
        for wanted, call in {
            "no table named 'Risks'. Tables: Overview; Action Tracker": lambda: toolset.project.update_project("proj", [{"table": "Risks", "values": {"Risk": "x"}}]),
            "'Action Tracker' has no column 'Owner'. Its columns: Action ID | Action Owner": lambda: toolset.project.update_project("proj", [{"table": "Action Tracker", "values": {"Action ID": "A-01", "Owner": "me"}}]),
            "no row of 'Action Tracker' has 'Action ID' = 'A-09'. 'Action ID' holds: A-01; A-02; A-03": lambda: toolset.project.update_project("proj", [{"table": "Action Tracker", "find": {"Action ID": "A-09"}, "values": {"Status": "x"}}]),
            "2 rows of 'Action Tracker' have 'Status' = 'Open'": lambda: toolset.project.update_project("proj", [{"table": "Action Tracker", "find": {"Status": "Open"}, "values": {"Priority": "Low"}}]),
            "2 tables are named like 'Specs & Contacts'": lambda: toolset.project.update_project("proj", [{"table": "Specs & Contacts", "values": {"Item": "x"}}]),
            "'changes' must be a list": lambda: toolset.project.update_project("proj", [{"table": "Overview"}]),
            "more than 50 changes": lambda: toolset.project.update_project("proj", [{"table": "Overview", "values": {"Field": "x"}}] * 51),
            "is not a project folder": lambda: toolset.project.update_project("missing"),
        }.items():
            self.assertIn(wanted, call())
            self.assertEqual((record(), book_bytes()), before, wanted)
        self.assertEqual(len(self.approval.calls), 1)

    def test_a_column_and_a_table_of_the_records_own(self):
        self.start()
        before = book_bytes()
        result = toolset.project.update_project("proj", [
            {"table": "Action Tracker", "values": {"Action ID": "A-02", "Opened": "2026-11-16"}},
            {"table": "Schedule", "values": {"Step": "2", "Name": "Design", "Start": "2026-11-01", "End": "2026-11-20", "Done": ""}},
            {"table": "Schedule", "values": {"Step": "1", "Name": "Survey", "Start": "2026-10-01", "End": "2026-10-20", "Done": "2026-10-18"}},
        ], create=True)
        self.assertIn("Tracker MSL_Project_Tracker.xlsx: not changed.", result)
        self.assertEqual(book_bytes(), before)
        self.assertEqual(section("Action Tracker")["A-02"][-1], "2026-11-16")
        self.assertEqual(section("Schedule"), {"2": ["Design", "2026-11-01", "2026-11-20", ""], "1": ["Survey", "2026-10-01", "2026-10-20", "2026-10-18"]})
        self.assertIn("Check the schedule: 1 step ended before today and is not marked done: 2.", result)
        # ... and they are still there after the tracker changes around them
        in_excel(lambda wb: wb["Action Tracker"].insert_rows(4) or [wb["Action Tracker"].cell(4, c, v) for c, v in enumerate(["A-00", "CLOSED", "Old", "Low", "2026-01-01", "Done"], 1)])
        toolset.project.update_project("proj", [{"table": "Action Tracker", "values": {"Action ID": "A-03", "Status": "Closed"}}])
        self.assertEqual(section("Action Tracker")["A-02"][-1], "2026-11-16")
        self.assertEqual(section("Action Tracker")["A-00"][-1], "")
        self.assertEqual(len(section("Schedule")), 2)

    def test_a_new_record_keeps_the_day_each_action_was_opened(self):
        """Waiting time is counted from Opened, so a record made from a tracker has the column from the start (in
        the record only), and an action added later is opened the day it is added unless the call says when."""
        self.start()
        before = book_bytes()
        self.assertEqual({row[-1] for row in section("Action Tracker").values()}, {""})
        self.assertIn("| Status | Opened |", record())
        toolset.project.update_project("proj", [{"table": "Action Tracker", "values": {"Action ID": "A-04", "Action Owner": "WAITING ON INTERNAL", "Task": "Dig permit"}},
                                    {"table": "Action Tracker", "values": {"Action ID": "A-05", "Task": "Old ask", "Opened": "2026-11-02"}},
                                    {"table": "Action Tracker", "values": {"Action ID": "A-02", "Status": "Chased"}}])
        self.assertEqual([section("Action Tracker")[k][-1] for k in ("A-04", "A-05", "A-02")], ["2026-12-07", "2026-11-02", ""])
        self.assertEqual(grid(BOOK, "Action Tracker")[3], grid_of(before, "Action Tracker")[3])       # no Opened column in the workbook
        in_step(self)
        result = toolset.project.project_status("proj", "actions")              # A-04 was opened today, A-05 on 2 November
        self.assertIn("| Dig permit | 0 days | ", result)
        self.assertIn("| Old ask | 35 days | ", result)

    def test_a_schedule_is_held_to_its_columns(self):
        """A model that invents its own schedule gets told the columns; nothing is saved until it sends them."""
        self.start()
        before = (record(), book_bytes())
        for wanted, changes in {
            "lacks Step, Name, Done": [{"table": "Schedule", "values": {"Start": "2027-01-11", "Description": "Install", "End": "2027-01-25"}}],
            "lacks Done": [{"table": "Schedule", "values": {"Step": "1", "Name": "Install", "Start": "2027-01-11", "End": "2027-01-25"}}],
            "lacks Start, End": [{"table": "Project Schedule", "values": {"Milestone": "Install", "When": "2027-01-11", "Done": ""}}],
            "lacks Step": [{"table": "Plan", "values": {"Start": "2027-01-11", "Task": "Install", "End": "2027-01-25", "Done": ""}}],
            "(columns: End | Name | Start | Done) lacks Step": [{"table": "Schedule", "values": {"End": "2027-01-25", "Name": "Install", "Start": "2027-01-11", "Done": ""}}],
            "kept in the 'Depends on' column of the Schedule table": [{"table": "Critical Path", "values": {"Task": "Install", "Dependency": "Award"}}],
            "not in a table named 'Dependencies'": [{"table": "Dependencies", "values": {"Task": "Install", "Needs": "Award"}}],
        }.items():
            result = toolset.project.update_project("proj", changes, create=True)
            self.assertIn(wanted, result)
            self.assertIn("No changes were made", result)
            self.assertEqual((record(), book_bytes()), before, wanted)
        self.assertIn("Success", toolset.project.update_project("proj", [step("1", "Install", "2027-01-11", "2027-01-25")], create=True))
        self.assertIn("Success", toolset.project.update_project("proj", [{"table": "Lessons", "values": {"Topic": "Dig permits", "Note": "Start early"}}], create=True))

    def test_a_schedule_date_that_cannot_be_right_is_not_saved(self):
        self.start()                                          # the tracker's first logged event is 2026-10-01
        self.assertIn("Success", toolset.project.update_project("proj", [step("1", "Survey", "2026-11-02", "2026-11-10", "2026-11-10"),
                                                             step("2", "Award", "2026-12-10", "2026-12-18", after="1")], create=True))
        before = record()
        for wanted, change in {
            "Step 3 (Install) ends 2026-01-25, before the project's first logged event (2026-10-01), and is not marked done. Check the year":
                step("3", "Install", "2026-01-11", "2026-01-25"),
            "Step 3 (Install) ends 2027-01-05, before it starts (2027-01-11)": step("3", "Install", "2027-01-11", "2027-01-05"),
            "Step 3 (Install): Start 'mid January' is not a date": step("3", "Install", "mid January", "2027-01-25"),
            "Step 3 (Install) depends on 'Funding', which is not a step. Name steps by their Step: 1; 2; 3": step("3", "Install", "2027-01-11", "2027-01-25", after="2, Funding"),
            "Step 3 (Install) depends on itself": step("3", "Install", "2027-01-11", "2027-01-25", after="3"),
            "depend on each other in a circle: 1 > 2 > 1": {"table": "Schedule", "values": {"Step": "1", "Depends on": "2"}},
        }.items():
            result = toolset.project.update_project("proj", [change])
            self.assertIn(wanted, result)
            self.assertTrue(result.startswith("Error: the schedule cannot be saved like this.") and result.endswith(". No changes were made."), result)
            self.assertNotIn("..", result)
            self.assertEqual(record(), before, wanted)
        # a step that finished before the log began is fine once it says so, and a date left open is fine
        self.assertIn("Success", toolset.project.update_project("proj", [step("0", "Requirement", "2026-01-11", "2026-01-25", "2026-01-25"), step("4", "Closeout", "", "")]))
        # what was already wrong does not stop a change elsewhere in the record
        rewrite("| 2 | Award | 2026-12-10 | 2026-12-18 |", "| 2 | Award | 2025-12-10 | 2025-12-18 |")
        self.assertIn("Success", toolset.project.update_project("proj", [{"table": "Overview", "values": {"Field": "Blockers", "Value": "Funding"}}]))
        self.assertIn("Step 2 (Award) ends 2025-12-18, before the project's first logged event", toolset.project.project_status("proj", "schedule"))

    def test_what_a_saved_schedule_still_needs_is_said(self):
        self.start()
        result = toolset.project.update_project("proj", [step("1", "Survey", "2026-11-02", "2026-11-10"), step("2", "Circuit", "2026-12-08", "2027-01-15"),
                                             step("3", "Install", "2027-01-11", "2027-01-25", after="Step 2 and Survey")], create=True)
        self.assertIn("Success", result)
        self.assertIn("Check the schedule: Step 3 (Install) starts 2027-01-11, before Step 2 (Circuit), which it depends on, is planned to end (2027-01-15).", result)
        self.assertIn("Check the schedule: 1 step ended before today and is not marked done: 1. Put the date each finished in Done", result)
        self.assertIn("Check (2):", self.approval.calls[-1][1])                  # the user sees it before approving
        self.assertNotIn("Check the schedule", toolset.project.update_project("proj", [{"table": "Overview", "values": {"Field": "Blockers", "Value": "Funding"}}]))

    def test_a_cell_written_another_way_is_not_a_change(self):
        """A multi-line cell and a real date read differently in the record; neither is written back."""
        in_excel(lambda wb: wb["Overview"].cell(8, 2, "Line one\nLine two"))
        self.start()
        self.assertEqual(section("Overview")["Blockers"], ["Line one Line two"])
        rewrite("| 2026-11-10 | Site survey", "| 10 Nov 2026 | Site survey")
        before = book_bytes()
        toolset.project.update_project("proj")
        self.assertEqual(book_bytes(), before)
        self.assertEqual(grid(BOOK, "Overview")[8][1], "Line one\nLine two")
        self.assertIn("| 2026-11-10 | Site survey", record())

    def test_a_formula_column_is_shown_and_never_written(self):
        def add_formula(wb):
            ws = wb["Action Tracker"]
            ws.unmerge_cells("A1:F1"), ws.unmerge_cells("A8:F8")
            ws["G3"] = "Days Left"
            for r in (4, 5, 6):
                ws.cell(r, 7, f"=E{r}-TODAY()")
        in_excel(add_formula)
        self.start()
        self.assertEqual(section("Action Tracker")["A-01"][-2:], ["=E4-TODAY()", ""])       # then Opened, the record's own
        rewrite("=E4-TODAY()", "12")
        result = toolset.project.update_project("proj", [{"table": "Action Tracker", "values": {"Action ID": "A-04", "Task": "New"}}])
        self.assertIn("is a formula in the tracker and was left alone", result)
        ws = openpyxl.load_workbook(BOOK)["Action Tracker"]
        self.assertEqual([ws.cell(r, 7).value for r in (4, 5, 6, 7)], ["=E4-TODAY()", "=E5-TODAY()", "=E6-TODAY()", "=E7-TODAY()"])
        self.assertEqual(section("Action Tracker")["A-04"][-2:], ["=E7-TODAY()", "2026-12-07"])

    def test_a_record_that_cannot_be_read_is_not_overwritten(self):
        self.start()
        for bad, wanted in (("## Overview\n", "## Overview\n## Overview\n"), ("| Field | Value |", "| Field | Field |"),
                            ("| Blockers | None |", "| Blockers | None | extra |")):
            good = record()
            rewrite(bad, wanted)
            broken, before = record(), book_bytes()
            self.assertIn("No changes were made", toolset.project.update_project("proj", [{"table": "Overview", "values": {"Field": "Risk", "Value": "x"}}]))
            self.assertEqual((record(), book_bytes()), (broken, before))
            with open(RECORD, "w", encoding="utf-8", newline="\n") as f:
                f.write(good)

    def test_notes_and_unknown_facts_in_the_record_are_kept(self):
        self.start()
        rewrite("---\n\n## Overview", "owner: someone\n---\n\nA note before the tables.\n\n## Overview\n\nA note about the overview.")
        toolset.project.update_project("proj", [{"table": "Overview", "values": {"Field": "Blockers", "Value": "CE permit"}}])
        text = record()
        for kept in ("owner: someone", "A note before the tables.", "A note about the overview.", "| Blockers | CE permit |"):
            self.assertIn(kept, text)
        self.assertEqual(toolset.project._pf_render(*toolset.project._pf_parse(text)), text)

    def test_phi_is_not_copied_into_a_record(self):
        in_excel(lambda wb: wb["Overview"].cell(8, 2, "Patient Name: John Doe, Diagnosis: fracture, MRN 1234567"))
        before = book_bytes()
        result = toolset.project.update_project("proj")
        if "Security Policy Block" in result:              # what counts as PHI is the guardrail's own business
            self.assertFalse(os.path.exists(RECORD))
            self.assertEqual(book_bytes(), before)


class HandEditTests(ProjectCase):
    def test_what_was_changed_in_excel_comes_into_the_record(self):
        self.start()

        def edit(wb):
            at = wb["Action Tracker"]
            at["F4"] = "Sent"                                # a cell changed
            at.delete_rows(6)                                # A-03 deleted (the footer moves up with it)
            wb["Overview"]["B6"] = "At risk"
            tl = wb["Timeline & History"]
            tl.insert_rows(7)
            for c, v in enumerate([dt.datetime(2026, 12, 1), "TRB held", "SCXP", "Approved", "Slides"], 1):
                tl.cell(7, c, v)
        in_excel(edit)
        before = book_bytes()
        result = toolset.project.update_project("proj")
        self.assertEqual(book_bytes(), before)               # the tracker is the side that was right
        self.assertIn("Taken from the tracker, where the user had changed it by hand", result)
        self.assertIn("~ Action Tracker, A-01, 'Status': Sent", result)
        self.assertIn("- Action Tracker: A-03 | CLOSED | Site survey | Low | 2026-11-10 | Done (no longer in the tracker)", result)
        self.assertIn("+ Timeline & History: 2026-12-01 | TRB held | SCXP | Approved | Slides", result)
        self.assertNotIn("Both the record and the tracker had changed", result)
        self.assertEqual(section("Action Tracker")["A-01"][4], "Sent")
        self.assertNotIn("A-03", section("Action Tracker"))
        self.assertEqual(section("Overview")["Status"], ["At risk"])
        self.assertIn("2026-12-01", section("Timeline & History"))

    def test_a_hand_edit_in_excel_and_a_change_in_the_same_call(self):
        self.start()
        in_excel(lambda wb: wb["Action Tracker"].cell(4, 4, "Low"))          # A-01's priority, by hand
        result = toolset.project.update_project("proj", [{"table": "Action Tracker", "values": {"Action ID": "A-01", "Status": "Sent"}}])
        self.assertIn("~ Action Tracker, A-01, 'Priority': Low", result)
        self.assertEqual(grid(BOOK, "Action Tracker")[4][3:], ["Low", "2026-11-25", "Sent"])
        self.assertEqual(section("Action Tracker")["A-01"][2:5], ["Low", "2026-11-25", "Sent"])
        in_step(self)

    def test_the_call_wins_over_a_hand_edit_of_the_same_cell(self):
        self.start()
        in_excel(lambda wb: wb["Action Tracker"].cell(4, 6, "Half done"))
        toolset.project.update_project("proj", [{"table": "Action Tracker", "values": {"Action ID": "A-01", "Status": "Sent"}}])
        self.assertEqual(grid(BOOK, "Action Tracker")[4][5], "Sent")
        in_step(self)

    def test_what_was_changed_in_the_record_by_hand_goes_to_the_tracker(self):
        self.start()
        rewrite("| A-02 | WAITING ON INTERNAL | CE dig permit | Med |", "| A-02 | WAITING ON EXTERNAL | CE dig permit | High |")
        rewrite("| 2026-11-20 | PWS draft | CONS | Draft sent | Email |",
                "| 2026-11-20 | PWS draft | CONS | Draft sent | Email |\n| 2026-12-02 | Outage asked | Customer | Window requested | Email |")
        result = toolset.project.update_project("proj")
        self.assertIn("Tracker MSL_Project_Tracker.xlsx: 3 change(s) written", result)
        self.assertNotIn("had changed", result)
        self.assertEqual(grid(BOOK, "Action Tracker")[5][:4], ["A-02", "WAITING ON EXTERNAL", "CE dig permit", "High"])
        self.assertEqual(grid(BOOK, "Timeline & History")[7][:2], [dt.datetime(2026, 12, 2), "Outage asked"])
        in_step(self)

    def test_a_row_deleted_from_the_record_comes_back_with_a_note(self):
        self.start()
        rewrite("| A-03 | CLOSED | Site survey | Low | 2026-11-10 | Done |  |\n", "")
        before = book_bytes()
        result = toolset.project.update_project("proj")
        self.assertIn("is gone from the record but still in the tracker, so it is back in the record: A-03", result)
        self.assertIn("delete it in Excel", result)
        self.assertEqual(book_bytes(), before)
        self.assertIn("A-03", section("Action Tracker"))

    def test_when_both_changed_the_later_save_is_kept_and_named(self):
        self.start()
        rewrite("| A-01 | MY ACTION (TSgt Davis) | Send PWS to CO | High |", "| A-01 | MY ACTION (TSgt Davis) | Send PWS to CO | Medium |")
        rewrite("| Status | On track |", "| Status | Slipping |")
        in_excel(lambda wb: (wb["Action Tracker"].cell(4, 4, "Low"), wb["Action Tracker"].cell(5, 6, "Chased")))     # saved after the record
        result = toolset.project.update_project("proj")
        self.assertIn("Both the record and the tracker had changed", result)
        self.assertIn("Action Tracker, A-01, 'Priority': kept 'Low' from the tracker; the record had 'Medium'", result)
        self.assertIn("Overview, Status, 'Value': kept 'On track' from the tracker; the record had 'Slipping'", result)
        self.assertEqual(section("Action Tracker")["A-01"][2], "Low")
        self.assertEqual(section("Action Tracker")["A-02"][4], "Chased")
        in_step(self)
        # the other way round: the record saved last
        in_excel(lambda wb: wb["Action Tracker"].cell(4, 4, "High"))
        rewrite("| A-01 | MY ACTION (TSgt Davis) | Send PWS to CO | Low |", "| A-01 | MY ACTION (TSgt Davis) | Send PWS to CO | Urgent |")
        result = toolset.project.update_project("proj")
        self.assertIn("Action Tracker, A-01, 'Priority': kept 'Urgent' from the record; the tracker had 'High'", result)
        self.assertEqual(grid(BOOK, "Action Tracker")[4][3], "Urgent")
        in_step(self)

    def test_a_retyped_key_is_the_same_row_not_a_new_one(self):
        self.start()
        toolset.project.update_project("proj", [{"table": "Action Tracker", "values": {"Action ID": "A-02", "Opened": "2026-11-16"}}], create=True)
        in_excel(lambda wb: wb["Action Tracker"].cell(5, 1, "A-2"))          # renumbered in Excel
        toolset.project.update_project("proj")
        self.assertEqual(section("Action Tracker")["A-2"], ["WAITING ON INTERNAL", "CE dig permit", "Med", "2026-12-01", "Open", "2026-11-16"])
        self.assertNotIn("A-02", section("Action Tracker"))
        rewrite("| A-2 | WAITING", "| A-20 | WAITING")                       # and in the record
        toolset.project.update_project("proj")
        self.assertEqual([row[0] for row in grid(BOOK, "Action Tracker").values()][2:5], ["A-01", "A-20", "A-03"])
        in_step(self)

    def test_a_new_column_and_a_new_tab_in_the_tracker_come_into_the_record(self):
        self.start()

        def edit(wb):
            ws = wb["Timeline & History"]
            ws.unmerge_cells("A1:E1"), ws.unmerge_cells("A8:E8")
            ws["F3"] = "Logged By"
            ws["F5"] = "Eustace"
            risks = wb.create_sheet("Risks")
            banner(risks, 1, 2)
            last = table(risks, 3, ["Risk", "Owner"], [["Weather", "CE"]])
            banner(risks, last + 2, 2)
        in_excel(edit)
        before = book_bytes()
        result = toolset.project.update_project("proj", [{"table": "Timeline & History", "find": {"Milestone / Event": "Kickoff"}, "values": {"Logged By": "PM"}}])
        self.assertIn("+ table 'Risks'", result)
        self.assertEqual(section("Timeline & History")["2026-11-10"][-1], "Eustace")
        self.assertEqual(section("Risks"), {"Weather": ["CE"]})
        self.assertEqual(grid(BOOK, "Timeline & History")[4][5], "PM")
        self.assertNotEqual(book_bytes(), before)
        self.assertEqual(len(section("Timeline & History")), 3)

    def test_the_tracker_open_in_excel_stops_the_call_before_anything_is_written(self):
        self.start()
        before = record()
        saved = toolset.tracker._xl_open
        toolset.tracker._xl_open = lambda path, sheet: f"Error: '{path}' cannot be written. It is open in Excel or marked read-only: close it there and try again."
        self.addCleanup(setattr, toolset.tracker, "_xl_open", saved)
        self.assertIn("open in Excel", toolset.project.update_project("proj", [{"table": "Overview", "values": {"Field": "Blockers", "Value": "x"}}]))
        self.assertEqual(record(), before)

    def test_random_edits_on_both_sides_always_end_in_step(self):
        """Whatever a person does to either file between calls, an update leaves the two holding the same cells in
        an intact layout, loses no row the tracker had, and a call's own change is always what both then hold."""
        rng = random.Random(20261207)
        self.start()
        toolset.project.update_project("proj", [{"table": "Action Tracker", "values": {"Action ID": "A-01", "Opened": "2026-11-01"}}], create=True)
        serial = [10]

        def excel_edit(wb):
            for _ in range(rng.randint(1, 3)):
                kind = rng.choice(["cell", "cell", "add", "delete"])
                ws = wb[rng.choice(["Action Tracker", "Timeline & History", "Overview"])]
                rows = toolset.tracker._xl_rows(ws)
                found = toolset.project._pf_sheet_tables(rows)[0][1]
                if kind == "cell" and found.last > found.header:
                    ws.cell(rng.randint(found.header + 1, found.last), rng.randint(2, len(found.names)), f"excel {serial[0]}")
                elif kind == "add":
                    for m in [m.coord for m in ws.merged_cells.ranges if m.min_row > found.last]:
                        ws.unmerge_cells(m)
                    ws.insert_rows(found.last + 1)
                    ws.cell(found.last + 1, 1, f"X-{serial[0]}")
                    ws.cell(found.last + 1, 2, f"added in excel {serial[0]}")
                    ws.merge_cells(start_row=found.last + 3, end_row=found.last + 3, start_column=1, end_column=len(found.names))
                elif kind == "delete" and found.last > found.header + 1:
                    for m in [m.coord for m in ws.merged_cells.ranges if m.min_row > found.last]:
                        ws.unmerge_cells(m)
                    ws.delete_rows(rng.randint(found.header + 1, found.last))
                    ws.merge_cells(start_row=found.last + 1, end_row=found.last + 1, start_column=1, end_column=len(found.names))
                serial[0] += 1

        def record_edit():
            meta, pre, tables = toolset.project._pf_parse(record())
            for _ in range(rng.randint(1, 3)):
                t = rng.choice(tables[:3])
                kind = rng.choice(["cell", "cell", "add", "delete"])
                if kind == "cell" and t.rows:
                    rng.choice(t.rows)[rng.randint(1, len(t.headers) - 1)] = f"record {serial[0]}"
                elif kind == "add":
                    t.rows.append([f"R-{serial[0]}", f"added in record {serial[0]}"] + [""] * (len(t.headers) - 2))
                elif kind == "delete" and len(t.rows) > 1:
                    t.rows.pop(rng.randrange(len(t.rows)))
                serial[0] += 1
            with open(RECORD, "w", encoding="utf-8", newline="\n") as f:
                f.write(toolset.project._pf_render(meta, pre, tables))
            later(RECORD)

        for step in range(60):
            for side in rng.sample(["excel", "record", "none"], rng.randint(1, 2)):
                in_excel(excel_edit) if side == "excel" else record_edit() if side == "record" else None
            keys_before = {name: {row[0] for r, row in grid(BOOK, name).items() if r > 3 and len([v for v in row if v is not None]) > 1}
                           for name in ("Action Tracker", "Timeline & History")}
            changes = []
            if rng.random() < 0.6:
                ids = list(section("Action Tracker"))
                changes.append({"table": "Action Tracker", "values": {"Action ID": rng.choice(ids + [f"N-{step}"]), "Task": f"call {step}"}})
            result = toolset.project.update_project("proj", changes)
            self.assertNotIn("Error", result, f"step {step}")
            in_step(self)
            for name, keys in keys_before.items():
                now = {row[0] for row in grid(BOOK, name).values()}
                self.assertLessEqual(keys, now, f"step {step}: {name} lost a row")
            if changes:
                wanted = changes[0]["values"]
                self.assertEqual(section("Action Tracker")[wanted["Action ID"]][1], wanted["Task"], f"step {step}")
                self.assertIn(wanted["Task"], [row[2] for row in grid(BOOK, "Action Tracker").values()])


class RecordFormatTests(unittest.TestCase):
    def test_what_is_written_reads_back_the_same(self):
        rng = random.Random(7)
        alphabet = ["a", "B", " ", "|", "\\", "&", "#124;", "-", ":", "é", "日", "\t", "<br>", "`", "*", "##", "---"]
        for _ in range(300):
            word = lambda: "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 6)))
            tables = []
            for n in range(rng.randint(0, 4)):
                headers = [f"H{n}{c} {word()}".strip() for c in range(rng.randint(1, 4))]
                t = toolset.project._PfTable(" ".join(f"T{n} {word()}".split()), [" ".join(h.split()) for h in headers])
                t.rows = [[" ".join(word().split()) for _ in t.headers] for _ in range(rng.randint(0, 4))]
                t.rows = [row for row in t.rows if any(row)]
                tables.append(t)
            text = toolset.project._pf_render({"project": "p"}, [], tables)
            meta, pre, back = toolset.project._pf_parse(text)
            self.assertEqual([(t.title, t.headers, t.rows) for t in back], [(t.title, t.headers, t.rows) for t in tables], text)
            self.assertEqual(toolset.project._pf_render(meta, pre, back), text)

    def test_a_hand_written_table_is_read(self):
        text = "﻿---\r\nproject: Demo\r\n---\r\n## Log\r\n|Date|Entry|\r\n|:--|--:|\r\n|2026-12-01|Kickoff|\r\n| 2026-12-02 | --- |\r\n|2026-12-03|\r\n"
        meta, _, tables = toolset.project._pf_parse(text)
        self.assertEqual(meta, {"project": "Demo"})
        self.assertEqual(tables[0].rows, [["2026-12-01", "Kickoff"], ["2026-12-02", "---"], ["2026-12-03", ""]])

    def test_a_date_and_nothing_else(self):
        for text, day in {"2026-12-07": (2026, 12, 7), "7 Dec 2026": (2026, 12, 7), "Mon, 7 Dec 2026": (2026, 12, 7), "12/7/2026": (2026, 12, 7),
                          "2026-12-07 09:30": (2026, 12, 7, 9, 30)}.items():
            self.assertEqual(toolset.project._pf_day(text), dt.datetime(*day), text)
        for text in ("", "TBD", "7 Dec 2026 meeting", "2026-12-07 or later", "Phase 2026", "A-12"):
            self.assertIsNone(toolset.project._pf_day(text), text)


SCHEDULE = [["1", "Survey", "Define", "Cable Shop", "2026-09-21", "2026-10-02", "2026-10-02"],
            ["2", "Design", "Design", "Cable Shop", "2026-10-05", "2026-10-23", "2026-10-23"],
            ["3", "Funding", "Approve", "Resource Advisor", "2026-11-09", "2026-11-27", ""],
            ["4", "Install", "Execute", "Contractor", "2027-03-08", "2027-04-02", ""]]
ACTIONS = [["A-04", "WAITING ON INTERNAL", "Confirm funding line", "Ms. Okafor", "2026-11-16", "2026-11-27", "Open"],
           ["A-05", "MY ACTION (PM)", "Build slides", "PM", "2026-12-01", "2026-12-09", "Open"],
           ["A-06", "WAITING ON INTERNAL", "Ceiling work order", "Mr. Halvorsen", "2026-11-23", "2026-12-04", "Open"],
           ["A-01", "CLOSED", "Site survey", "PM", "2026-09-21", "2026-10-02", "Done"]]


def write_record(folder, name, actions=ACTIONS, log_day="2026-12-03", schedule=SCHEDULE):
    os.makedirs(folder, exist_ok=True)
    tables = [toolset.project._PfTable("Overview", ["Field", "Value"], [["Status", "Waiting on funding"], ["Empty", ""]]),
              toolset.project._PfTable("Action Tracker", ["Action ID", "Action Owner", "Task", "Specific POC", "Opened", "Target/Suspense", "Status"], [list(r) for r in actions]),
              toolset.project._PfTable("Timeline & History", ["Date", "Milestone / Event"], [["2026-09-08", "Requirement received"], [log_day, "Customer added six drops"], ["2027-01-01", "Planned, not yet"]])]
    if schedule:
        tables.append(toolset.project._PfTable("Schedule", ["Step", "Name", "Phase", "Owner", "Start", "End", "Done"], [list(r) for r in schedule]))
    with open(os.path.join(folder, "PROJECT.md"), "w", encoding="utf-8") as f:
        f.write(toolset.project._pf_render({"project": name}, [], tables))


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.approval = RecordingApproval(default=True)
        ctx = sandbox(approval=self.approval)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        saved = toolset.project._pf_today
        toolset.project._pf_today = lambda: dt.date(2026, 12, 7)
        self.addCleanup(setattr, toolset.project, "_pf_today", saved)

    def shown(self):
        return core.term.console.file.getvalue()

    def test_where_a_project_stands(self):
        write_record("p", "Bldg 4410 Cabling")
        result = toolset.project.project_status("p")
        for line in ("Bldg 4410 Cabling: AMBER (A-04 is 10 days past suspense)", "Steps: 2 of 4 done",
                     "Phases: Define (done) > Design (done) > Approve (now) > Execute (later)",
                     "Now: Step 3, Funding (Resource Advisor), 10 days past its planned end",
                     "Actions: 3 open: 1 yours, 2 with others, 2 overdue. Longest wait: Ms. Okafor, 21 days (A-04)",
                     "Last log: 2026-12-03 (4 days ago): Customer added six drops", "Status: Waiting on funding",
                     "Do not repeat it"):
            self.assertIn(line, result)
        self.assertNotIn("Empty", result)
        self.assertIn("██████████████░░░░░░░░░░░░░░  2 of 4 done", self.shown())
        self.assertEqual(self.approval.calls, [])            # reading asks nothing and writes nothing
        self.assertEqual(result, toolset.project.project_status(os.path.join("p", "PROJECT.md")))

    def test_who_owes_what(self):
        write_record("p", "Bldg 4410 Cabling")
        lines = toolset.project.project_status("p", "actions").splitlines()
        self.assertEqual(lines[1:5], ["A-05 | MY ACTION (PM) | PM | Build slides | 6 days | 2026-12-09",
                                      "A-04 | WAITING ON INTERNAL | Ms. Okafor | Confirm funding line | 21 days | overdue 10 days",
                                      "A-06 | WAITING ON INTERNAL | Mr. Halvorsen | Ceiling work order | 14 days | overdue 3 days",
                                      "3 open: 1 yours, 2 with others, 2 overdue."])
        self.assertNotIn("A-01", "\n".join(lines))            # closed
        self.assertIn("Ms. Okafor", self.shown())

    def test_the_schedule(self):
        write_record("p", "Bldg 4410 Cabling")
        result = toolset.project.project_status("p", "schedule")
        self.assertIn("3 | Funding | Resource Advisor | 2026-11-09 | 2026-11-27 | 10 days past its planned end", result)
        self.assertIn("1 | Survey | Cable Shop | 2026-09-21 | 2026-10-02 | done", result)
        self.assertIn("4 | Install | Contractor | 2027-03-08 | 2027-04-02 | not started", result)
        bars = [line for line in self.shown().splitlines() if "█" in line and "Funding" in line]
        self.assertEqual(bars[0].count("█"), 3)              # the weeks of 9, 16 and 23 November
        self.assertEqual(bars[0].count("!"), 2)              # ... and the two weeks since
        write_record("q", "No schedule", schedule=None)
        self.assertIn("has no schedule", toolset.project.project_status("q", "schedule"))

    def test_what_each_step_waits_on(self):
        steps = [["1", "Survey", "2026-09-21", "2026-10-02", "2026-10-02", ""], ["2", "Funding", "2026-11-09", "2026-12-09", "", "1"],
                 ["3", "Test and certify", "2026-11-30", "2026-12-18", "", "none"], ["4", "Award", "2026-12-10", "2026-12-18", "", "Step 2"],
                 ["5", "Install", "2027-01-11", "2027-01-25", "", "4; Test and certify, 1"], ["6", "Step-down test", "2027-01-26", "2027-01-27", "", "5"],
                 ["7", "Closeout", "2027-02-01", "2027-02-02", "", "step-down test & step #5."]]
        os.makedirs("p")
        with open(os.path.join("p", "PROJECT.md"), "w", encoding="utf-8") as f:
            f.write(toolset.project._pf_render({"project": "Deps"}, [], [toolset.project._PfTable("Schedule", ["Step", "Name", "Start", "End", "Done", "Depends on"], steps)]))
        lines = toolset.project.project_status("p", "schedule").splitlines()
        self.assertEqual(lines[1:6], ["1 | Survey |  | 2026-09-21 | 2026-10-02 | done",
                                      "2 | Funding |  | 2026-11-09 | 2026-12-09 | in progress",                     # what it waited on is done
                                      "3 | Test and certify |  | 2026-11-30 | 2026-12-18 | in progress",
                                      "4 | Award |  | 2026-12-10 | 2026-12-18 | not started, waiting on step 2 (Funding)",
                                      "5 | Install |  | 2027-01-11 | 2027-01-25 | not started, waiting on step 4 (Award), step 3 (Test and certify)"])
        self.assertEqual(lines[7], "7 | Closeout |  | 2027-02-01 | 2027-02-02 | not started, waiting on step 6 (Step-down test), step 5 (Install)")
        self.assertFalse(any(line.startswith("Check the schedule") for line in lines))
        shown = self.shown()
        self.assertIn("After", shown)
        self.assertTrue(any("Install" in line and line.rstrip().endswith("< 4, 3") for line in shown.splitlines()), shown)
        self.assertIn("< the unfinished steps a step waits on", " ".join(shown.split()))
        write_record("q", "No links")
        self.assertNotIn("After", toolset.project.project_status("q", "schedule") + self.shown().split("No links")[-1])

    def test_the_record_is_checked_against_the_folder(self):
        os.makedirs(os.path.join("p", "01_Key_Docs"))
        tables = [toolset.project._PfTable("Specs", ["Item", "Detail"], [["Quote amount", "$46,750.00"], ["CE estimate", "about $1,800"], ["Ceiling", "$250K"], ["Fee", "$75.00"]]),
                  toolset.project._PfTable("Action Tracker", ["Action ID", "Action Owner", "Task", "Opened", "Target/Suspense", "Status", "Source"],
                               [["A-1", "WAITING ON INTERNAL", "Circuit", "", "2026-12-20", "Open", "Email 2026-11-05"],
                                ["A-2", "MY ACTION", "SOW", "2026-11-03", "2026-12-20", "Open", "logged call.txt"], ["A-3", "CLOSED", "Survey", "", "", "Done", ""]]),
                  toolset.project._PfTable("Timeline & History", ["Date", "Milestone / Event"], [["2026-09-14", "Kickoff"]]),
                  toolset.project._PfTable("Schedule", ["Step", "Name", "Start", "End"], [["1", "Install", "2026-01-11", "2026-01-25"]])]
        with open(os.path.join("p", "PROJECT.md"), "w", encoding="utf-8") as f:
            f.write(toolset.project._pf_render({"project": "Bldg 1220", "tracker": "T_Tracker.xlsx"}, [], tables))
        for name, text in {"01_Key_Docs/quote.txt": "TOTAL $48,750.00, fee $75", "email one.txt": "the quote is $48,750 and CE says $1,800.",
                           "logged call.txt": "nothing", "a.txt": "", "~$lock.txt": "$46,750.00", "T_Tracker.xlsx": "", "medical_record_x.txt": "$46,750.00",
                           "01_Key_Docs/a/b/c/deep.txt": "$46,750.00"}.items():
            os.makedirs(os.path.dirname(os.path.join("p", name)), exist_ok=True)
            with open(os.path.join("p", name), "w") as f:
                f.write(text)
        lines = toolset.project.project_status("p", "check").splitlines()
        self.assertEqual(lines[0], "Bldg 1220: 5 thing(s) to check.")
        self.assertEqual(lines[1], "Figure: the record has $46,750.00 (Specs, row 'Quote amount'). No document in the folder states that figure. Close to it: "
                                   "$48,750.00 in " + os.path.join("01_Key_Docs", "quote.txt") + " and 1 more. Read the source, correct the record if it is "
                                   "wrong, and tell the user either way.")
        self.assertTrue(lines[2].startswith("Not logged: 3 file(s) in the project root are not named anywhere in the record: a.txt; email one.txt; medical_record_x.txt."), lines[2])
        self.assertTrue(lines[3].startswith("No opened date: 1 open action(s) have no date in 'Opened', so the days they have waited are not counted: A-1."), lines[3])
        self.assertTrue(lines[4].startswith("Schedule: it has no 'Done' column"), lines[4])
        self.assertTrue(lines[5].startswith("Schedule: Step 1 (Install) ends 2026-01-25, before the project's first logged event (2026-09-14)"), lines[5])
        self.assertEqual(lines[6], "Compared with 4 document(s) in the folder; not read: 1 document(s) that are protected, too large or could not be opened.")
        self.assertIn("Do not repeat it. Correct what the documents settle", lines[7])
        self.assertNotIn("$1,800", "\n".join(lines[:6]))              # stated by a document
        self.assertNotIn("$250", "\n".join(lines))                    # a rounded figure is not compared
        self.assertIn("5 to check", self.shown())
        self.assertEqual(self.approval.calls, [])
        write_record("clean", "Clean", schedule=None)
        self.assertEqual(toolset.project.project_status("clean", "check").splitlines(), ["Clean: nothing to correct.", "Compared with 0 document(s) in the folder."])

    def test_the_figures_of_saved_emails_need_a_yes_in_dev_mode(self):
        write_record("p", "P")
        with open(os.path.join("p", "mail.msg"), "wb") as f:
            f.write(b"not an email")
        saved = toolset.outlook._dev_mode_gate
        self.addCleanup(setattr, toolset.outlook, "_dev_mode_gate", saved)
        toolset.outlook._dev_mode_gate = lambda what: "Operation aborted"
        self.assertIn("not read: 1 saved email(s): not approved in dev mode", toolset.project.project_status("p", "check"))
        toolset.outlook._dev_mode_gate = lambda what: None
        self.assertIn("not read: 1 document(s) that are protected, too large or could not be opened", toolset.project.project_status("p", "check"))

    def test_dollar_figures(self):
        self.assertEqual(toolset.project._pf_money("$48,750.00 and $48,750, $ 75.5 then $1,800. Also $40K, $1.5M, $2 million, 48,750 and $3,20"), {4875000, 180000, 300})
        for a, b, close in ((4675000, 4875000, True), (4875000, 4857000, True), (4875000, 5000000, True), (4875000, 180000, False), (7500, 4875000, False)):
            self.assertEqual(toolset.project._pf_money_close(a, b), close, (a, b))

    def test_the_flag(self):
        for (idle, overdue), flag in {(0, 0): "GREEN", (13, 0): "GREEN", (14, 0): "AMBER", (0, 1): "AMBER", (29, 13): "AMBER",
                                      (30, 0): "RED", (0, 14): "RED", (None, 0): "GREEN"}.items():
            self.assertEqual(toolset.project._pf_flag(idle, overdue), flag, (idle, overdue))

    def test_all_projects_at_once(self):
        write_record(os.path.join("all", "Bldg 4410"), "Bldg 4410 Cabling")
        write_record(os.path.join("all", "Dorm 310"), "Dorm 310 Fiber", log_day="2026-11-03", actions=[["B-1", "WAITING ON EXTERNAL", "Dig permit", "CE", "", "2026-11-17", "Open"]])
        write_record(os.path.join("all", "Clinic"), "Clinic Phones", actions=[["C-1", "MY ACTION", "Test plan", "", "2026-12-05", "2026-12-20", "Open"]])
        os.makedirs(os.path.join("all", "New Idea"))
        os.makedirs(os.path.join("all", "Broken"))
        with open(os.path.join("all", "Broken", "PROJECT.md"), "w") as f:
            f.write("---\nproject: x\n")
        lines = toolset.project.project_status("all", "actions").splitlines()
        self.assertEqual(lines[1:4], ["RED | Dorm 310 Fiber | 34 days ago | 20 days | 1 | CE | B-1 is 20 days past suspense; nothing logged for 34 days",
                                      "AMBER | Bldg 4410 Cabling | 4 days ago | 10 days | 3 | Ms. Okafor | A-04 is 10 days past suspense",
                                      "GREEN | Clinic Phones | 4 days ago | none | 1 | you | "])
        self.assertIn("2 of 3 projects need attention.", lines)
        self.assertIn("No PROJECT.md yet: New Idea.", lines)
        self.assertTrue(any(line.startswith("Broken: Error:") and "no closing ---" in line for line in lines))

    def test_the_table_of_all_projects_keeps_one_line_a_project_and_fits_the_window(self):
        who = "TSgt Nicholas Davis / SSgt Levi Montiel (SCXP), TSgt Daniel Delgado Carmona (SCOSA - BECO), SSgt Nathan Brown (SCXX - USM), & TSgt Hunter Futch (SCOO)"
        write_record(os.path.join("all", "Dorm 310"), "Dorm 310 Fiber", log_day="2026-11-03", actions=[["B-1", "WAITING ON EXTERNAL", "Dig permit", who, "", "2026-11-17", "Open"]])
        write_record(os.path.join("all", "Bldg 4410"), "Bldg 4410 Cabling Upgrade and Comm Closet Refit, Phase 2")
        write_record(os.path.join("all", "Clinic"), "Clinic Phones", actions=[["C-1", "MY ACTION", "Test plan", "", "2026-12-05", "2026-12-20", "Open"]])
        for shared in ("_SLIDES", "_Unit Info", ".git", "New Idea"):
            os.makedirs(os.path.join("all", shared))
        for width in (68, 80, 100, 124, 160, 240):
            core.term.console = Console(file=io.StringIO(), width=width, force_terminal=False)
            lines = toolset.project.project_status("all").splitlines()
            shown = self.shown().splitlines()
            rows = [line for line in shown if line.startswith(("  RED", "  AMBER", "  GREEN"))]
            self.assertEqual(len(rows), 3, shown)                                         # a long list of people does not make a row taller
            self.assertTrue(all(cell_len(line) <= width for line in shown), (width, shown))
            self.assertTrue(rows[0].startswith("  RED     Dorm 310") and rows[1].startswith("  AMBER   Bldg 4410"), rows)   # the flag is never cut
            self.assertRegex(rows[0], r"34 days ago   20 days   1      TSgt N")            # nor the day counts; who it waits on, from its start
            self.assertNotIn("(SCXP)", self.shown())                                       # an office in brackets is for the record
            self.assertEqual("B-1 is 20 days" in rows[0], width >= 160)                    # the reason is a column in a wide window,
            self.assertIn("B-1 is 20 days past suspense; nothing", self.shown())           # and a line under the table in any other
            self.assertIn(f"| {who} |", lines[1])                                          # and the model is told all of it
            self.assertIn("No PROJECT.md yet: New Idea.", lines)                          # _SLIDES and _Unit Info are not projects without a record
            self.assertNotIn("_SLIDES", self.shown())
        write_record(os.path.join("all", "_Archive"), "Old Fiber Run")                    # one that has a record is still a project
        self.assertIn("Old Fiber Run", toolset.project.project_status("all"))

    def test_what_cannot_be_shown(self):
        os.makedirs("empty")
        self.assertIn("has no PROJECT.md, and no folder inside it has one", toolset.project.project_status("empty"))
        self.assertIn("'view' must be one of: summary, actions, schedule, check", toolset.project.project_status("empty", "gantt"))
        self.assertIn("is not a project folder", toolset.project.project_status("nowhere"))
        write_record("thin", "Thin")
        with open(os.path.join("thin", "PROJECT.md"), "w") as f:
            f.write("---\nproject: Thin\n---\n")
        self.assertIn("Thin: GREEN", toolset.project.project_status("thin"))
        self.assertIn("no open actions", toolset.project.project_status("thin", "actions"))

    def test_a_tracker_saved_after_the_record_is_pointed_out(self):
        os.makedirs("proj")
        make_tracker(BOOK, real_dates=True)
        toolset.project.update_project("proj")
        self.assertNotIn("saved after this record", toolset.project.project_status("proj"))
        stamp = time.time() + 60
        os.utime(BOOK, (stamp, stamp))
        self.assertIn("The tracker workbook was saved after this record. Call update_project", toolset.project.project_status("proj"))

    def test_columns_are_found_by_their_words(self):
        t = toolset.project._PfTable("x", ["Action ID", "Action Owner", "Vendor", "Specific POC", "Target/Suspense", "Updated", "Start Date", "End"])
        self.assertEqual([t.find("poc", "owner", "who"), t.find("owner"), t.find("end", "finish"), t.find("date"), t.find("suspense", "due"), t.find("nope")],
                         [3, 1, 7, 6, 4, None])

    def test_the_action_owner_column_is_found_under_each_heading_it_has_had(self):
        """A record written before the heading changed still says whose each action is, and which are closed."""
        today = dt.date(2026, 12, 7)
        for heading in ("Action Owner", "Awaiting Action From", "awaiting  action from", "Ball In Whose Court?"):
            with self.subTest(heading):
                actions = toolset.project._PfTable("Action Tracker", ["Action ID", heading, "Task", "Specific POC", "Opened", "Target/Suspense", "Status"],
                                                   [list(r) for r in ACTIONS])
                self.assertIs(toolset.project._pf_role([actions], toolset.project._PF_HOLDER), actions)
                found = toolset.project._pf_facts({"project": "Alpha"}, [actions], today)["actions"]
                self.assertEqual([(a["id"], a["mine"], a["holder"]) for a in found],
                                 [("A-04", False, "WAITING ON INTERNAL"), ("A-05", True, "MY ACTION (PM)"), ("A-06", False, "WAITING ON INTERNAL")])
        # a schedule's Owner column is not the action owner
        schedule = toolset.project._PfTable("Schedule", ["Step", "Name", "Phase", "Owner", "Start", "End", "Done"], [list(r) for r in SCHEDULE])
        self.assertIsNone(toolset.project._pf_role([schedule], toolset.project._PF_HOLDER))

    def test_no_view_or_instruction_uses_the_old_heading(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for folder, kinds in (("eustace", (".py",)), ("skills", (".md",))):
            for where, _, names in os.walk(os.path.join(root, folder)):
                for name in (n for n in names if n.endswith(kinds)):
                    with open(os.path.join(where, name), encoding="utf-8") as f:
                        for line in f:
                            if "whose court" in line.lower() and "_PF_HOLDER" not in line and not line.lstrip().startswith("#"):
                                self.fail(f"{name}: {line.strip()[:120]}")


if __name__ == "__main__":
    unittest.main()
