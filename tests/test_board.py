"""Today, the projects board and a project's page (agent.board), and the commands that print them."""

import datetime as dt
import json
import os
import unittest

from _harness import output, typed
from eustace import agent, core, toolset, ui
from test_projects import Case, keep_in, make_project, new_state, put

DAY = dt.date(2026, 12, 7)

BUSY = """---
project: {name}
tracker: {name} Tracker.xlsx
---

## Overview
| Field | Value |
| --- | --- |
| Sponsor | Facilities |

## Action Tracker
| ID | Task | Action Owner | POC | Suspense | Status | Opened |
| --- | --- | --- | --- | --- | --- | --- |
| A-01 | Get the quote | Vendor | J. Doe | 2026-11-16 | Open | 2026-11-02 |
| A-02 | Sign the scope | Me | | 2026-12-07 | Open | 2026-12-01 |
| A-03 | Book the room | Me | | 2026-12-10 | Open | 2026-12-01 |
| A-04 | Approve the drawings | Customer | R. Roe | 2026-12-30 | Open | 2026-11-10 |
| A-05 | Order cable | Me | | 2026-11-20 | Closed | 2026-11-01 |
| A-06 | Far off thing | Me | | 2027-03-01 | Open | 2026-12-05 |

## Schedule
| Step | Name | Owner | Start | End | Done |
| --- | --- | --- | --- | --- | --- |
| 1 | Survey | Me | 2026-11-01 | 2026-11-10 | Yes |
| 2 | Design | R. Roe | 2026-11-11 | 2026-12-04 | No |
| 3 | Install | Vendor | 2026-12-05 | 2026-12-12 | No |
| 4 | Test | Me | 2027-01-05 | 2027-01-09 | No |

## Timeline & History
| Date | Milestone |
| --- | --- |
| 2026-12-02 | Kickoff held, minutes in kickoff-minutes.docx |
"""


def what(items):
    return [i["what"] for i in items]


class BoardCase(Case):
    def setUp(self):
        super().setUp()
        agent.board._SEEN.update(loaded=False, entries={})
        keep_in(self.kept)

    def busy(self, name="Alpha"):
        folder = make_project(self.kept, name, text=BUSY)
        put(os.path.join(folder, f"{name} Tracker.xlsx"), "")
        return folder


class DigestTests(BoardCase):
    def test_a_digest_says_what_the_record_says_today(self):
        folder = self.busy()
        put(os.path.join(folder, "kickoff-minutes.docx"), "")        # named in the log: filed
        put(os.path.join(folder, "vendor quote rev2.pdf"), "")       # named nowhere
        put(os.path.join(folder, "~$Alpha Tracker.xlsx"), "")
        put(os.path.join(folder, "desktop.ini"), "")
        put(os.path.join(folder, "02_Docs", "inside.pdf"), "")       # not loose: it is in a folder
        (project,), unread = agent.board.digests(DAY)
        d = project["digest"]
        self.assertEqual((unread, project["number"], project["name"]), ([], 1, "Alpha"))
        self.assertEqual((d["flag"], d["tracker"], d["unfiled"]), ("RED", "Alpha Tracker.xlsx", ["vendor quote rev2.pdf"]))
        self.assertEqual([a["id"] for a in d["actions"]], ["A-01", "A-02", "A-03", "A-04", "A-06"])
        self.assertEqual(d["actions"][0], {"id": "A-01", "task": "Get the quote", "mine": False, "who": "J. Doe", "due": "2026-11-16",
                                           "waiting": 35, "overdue": 21})
        self.assertEqual([(s["n"], s["state"], s["late"]) for s in d["steps"]], [("1", "done", 0), ("2", "now", 3), ("3", "now", 0), ("4", "planned", 0)])
        self.assertEqual(d["last"], ["2026-12-02", "Kickoff held, minutes in kickoff-minutes.docx"])
        self.assertEqual(d["overview"], [["Sponsor", "Facilities"]])
        self.assertEqual(json.loads(json.dumps(d)), d)               # plain data: a window can be handed it as it is

    def test_a_record_is_read_again_only_when_something_changed(self):
        folder = self.busy()
        reads = []
        real = toolset.project._pf_read
        toolset.project._pf_read = lambda *a: reads.append(a) or real(*a)
        self.addCleanup(setattr, toolset.project, "_pf_read", real)
        first = agent.board.digests(DAY)[0][0]["digest"]
        self.assertEqual(agent.board.digests(DAY)[0][0]["digest"], first)
        self.assertEqual(len(reads), 1)
        agent.board._SEEN.update(loaded=False, entries={})           # another start of Eustace: the kept file answers
        self.assertEqual(agent.board.digests(DAY)[0][0]["digest"], first)
        self.assertEqual(len(reads), 1)
        self.assertEqual(agent.board.digests(DAY + dt.timedelta(days=1))[0][0]["digest"]["actions"][0]["overdue"], 22)     # a new day
        self.assertEqual(len(reads), 2)
        record = os.path.join(folder, "PROJECT.md")
        with open(record, encoding="utf-8") as f:
            text = f.read()
        put(record, text.replace("| A-03 | Book the room | Me | | 2026-12-10 | Open |", "| A-03 | Book the room | Me | | 2026-12-10 | Closed |"))
        day2 = DAY + dt.timedelta(days=1)
        self.assertNotIn("A-03", [a["id"] for a in agent.board.digests(day2)[0][0]["digest"]["actions"]])                # the record was saved
        self.assertEqual(len(reads), 3)
        put(os.path.join(folder, "a brand new memo.docx"), "")
        self.assertEqual(agent.board.digests(day2)[0][0]["digest"]["unfiled"], ["a brand new memo.docx"])                # a file arrived
        self.assertEqual(len(reads), 4)

    def test_a_broken_kept_file_is_no_trouble(self):
        self.busy()
        for junk in ("{not json", "[1, 2]", '{"x": 3, "y": {"digest": 4}, "z": {"digest": {}, "stamp": []}}'):
            put(agent.board._seen_path(), junk)
            agent.board._SEEN.update(loaded=False, entries={})
            self.assertEqual(agent.board.digests(DAY)[0][0]["digest"]["flag"], "RED")
            with open(agent.board._seen_path(), encoding="utf-8") as f:
                self.assertEqual(len(json.load(f)), 1)

    def test_a_record_that_cannot_be_read_is_one_projects_line(self):
        make_project(self.kept, "Alpha", text="---\nproject: {name}\n---\n\n## Notes\n| A | B |\n| --- |\n| 1 | 2 | 3 |\n")
        put(os.path.join(self.kept, "Bravo", "PROJECT.md"), "---\nproject: Bravo\n")       # the block at the top never closes
        self.busy("Charlie")
        make_project(self.kept, "Delta")
        self.busy("Echo")
        real = toolset.project._pf_facts
        toolset.project._pf_facts = lambda meta, *a: 1 / 0 if meta.get("project") == "Delta" else real(meta, *a)
        self.addCleanup(setattr, toolset.project, "_pf_facts", real)
        projects = agent.board.digests(DAY)[0]
        self.assertIn("3 cells under the 2 column headers", projects[0]["digest"]["error"])
        self.assertIn("division by zero", projects[3]["digest"]["error"])
        self.assertEqual([p["digest"].get("flag") for p in projects if p["name"] in ("Charlie", "Echo")], ["RED", "RED"])
        found = agent.board.today(DAY, meetings=False)
        self.assertEqual([name for name, _ in found["problems"]], [p["name"] for p in projects if p["digest"] and p["digest"].get("error")])
        self.assertEqual(found["problems"][1], ("Bravo", "The record cannot be read: the block at the top that starts with --- has no closing --- line."))
        self.assertEqual([name for name, _ in found["problems"]], ["Alpha", "Bravo", "Delta"])
        self.assertTrue(found["overdue"])

    def test_text_from_a_record_is_shown_with_nothing_hidden_in_it(self):
        make_project(self.kept, "Alpha", text=BUSY.replace("Get the quote", "Get\x1b[2J the \u202equote").replace("J. Doe", "J.\u200bDoe"))
        a = agent.board.digests(DAY)[0][0]["digest"]["actions"][0]
        self.assertNotIn("\x1b", a["task"])
        self.assertNotIn("\u202e", a["task"])
        self.assertNotIn("\u200b", a["who"])

    def test_a_drive_that_is_gone_keeps_what_was_last_seen(self):
        self.busy()
        other = os.path.join(self.ws, "Shared")
        make_project(other, "Zulu")
        keep_in(self.kept, other)
        self.assertEqual([p["name"] for p in agent.board.digests(DAY)[0]], ["Alpha", "Zulu"])
        real = os.listdir

        def listdir(path="."):
            if os.path.normcase(str(path)) == os.path.normcase(other):
                raise OSError("the drive is not connected")
            return real(path)
        os.listdir = listdir
        self.addCleanup(setattr, os, "listdir", real)
        later = DAY + dt.timedelta(days=2)
        projects, unread = agent.board.digests(later)
        self.assertEqual(unread, [other])
        self.assertEqual([(p["name"], p["number"], p["as_of"]) for p in projects], [("Alpha", 1, ""), ("Zulu", 0, "2026-12-07")])
        self.assertEqual(agent.board.digests(later)[0][1]["as_of"], "2026-12-07")       # and again: it was not forgotten by being shown
        self.assertIn(("Zulu", "its folder cannot be reached now (last seen 2026-12-07)"), agent.board.today(later, meetings=False)["problems"])
        self.assertEqual(agent.board.board(later)["rows"][1]["as_of"], DAY)
        os.listdir = real
        self.assertEqual([(p["name"], p["as_of"]) for p in agent.board.digests(later)[0]], [("Alpha", ""), ("Zulu", "")])

    def test_a_project_that_is_deleted_or_no_longer_kept_is_forgotten(self):
        self.busy()
        self.busy("Bravo")
        agent.board.digests(DAY)
        keep_in()
        self.assertEqual(agent.board.digests(DAY), ([], []))
        with open(agent.board._seen_path(), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {})


class TodayTests(BoardCase):
    def test_each_thing_is_in_the_list_it_belongs_to(self):
        self.busy()
        make_project(self.kept, "Bravo")       # A-01 six days late with the vendor, A-02 mine on the 20th
        put(os.path.join(self.kept, "Charlie", "Charlie Tracker.xlsx"), "")
        put(os.path.join(self.kept, "Alpha", "loose one.txt"), "")
        found = agent.board.today(DAY, meetings=False)
        self.assertEqual(what(found["overdue"]), ["A-01 Get the quote", "A-01 Get the quote", "Step 2, Design"])
        self.assertEqual([(i["project"], i["days"], i["mine"], i["who"]) for i in found["overdue"]],
                         [("Alpha", 21, False, "J. Doe"), ("Bravo", 6, False, "J. Doe"), ("Alpha", 3, False, "R. Roe")])
        self.assertEqual(what(found["due_today"]), ["A-02 Sign the scope"])
        self.assertEqual(what(found["week"]), ["A-03 Book the room", "Step 3, Install"])
        self.assertEqual([i["days"] for i in found["week"]], [3, 5])
        self.assertEqual([(i["what"], i["days"]) for i in found["waiting"]], [("A-04 Approve the drawings", 27)])     # A-01 is overdue: said once
        self.assertEqual(found["unfiled"], [("Alpha", 1)])
        self.assertEqual(found["not_set_up"], ["Charlie"])
        self.assertEqual((found["problems"], found["meetings"], found["day"]), ([], None, DAY))
        self.assertEqual(found["overdue"][0]["number"], 1)
        self.assertEqual(found["overdue"][1]["folder"], os.path.join(self.kept, "Bravo"))

    def test_the_edges_of_the_week(self):
        rows = "".join(f"| B-{n:02d} | Day {n} | Me | | {DAY + dt.timedelta(days=n)} | Open | 2026-12-01 |\n" for n in (-1, 0, 1, 7, 8))
        make_project(self.kept, "Alpha", text="---\nproject: {name}\n---\n\n## Action Tracker\n| ID | Task | Action Owner | POC | Suspense | Status | Opened |\n"
                                              "| --- | --- | --- | --- | --- | --- | --- |\n" + rows)
        found = agent.board.today(DAY, meetings=False)
        self.assertEqual(what(found["overdue"]), ["B--1 Day -1"])
        self.assertEqual(what(found["due_today"]), ["B-00 Day 0"])
        self.assertEqual(what(found["week"]), ["B-01 Day 1", "B-07 Day 7"])

    def test_with_no_projects_every_list_is_empty(self):
        keep_in()
        found = agent.board.today(DAY, meetings=False)
        self.assertFalse(any(found[k] for k in ("overdue", "due_today", "waiting", "week", "unfiled", "problems", "not_set_up")))

    def test_the_calendar_is_left_alone_unless_outlook_is_already_open(self):
        calls = []

        class Client:
            @staticmethod
            def GetActiveObject(name):
                calls.append(name)
                raise OSError("Operation unavailable")

            @staticmethod
            def Dispatch(name):
                raise AssertionError("Outlook must never be started for this")
        real = toolset.files._need
        toolset.files._need = lambda module, feature: Client
        self.addCleanup(setattr, toolset.files, "_need", real)
        self.assertIsNone(agent.board.meetings_today())
        self.assertEqual(calls, ["Outlook.Application"])

        class Folder:
            pass

        class App:
            def GetNamespace(self, kind):
                return self

            def GetDefaultFolder(self, number):
                calls.append(number)
                return Folder()
        Client.GetActiveObject = staticmethod(lambda name: App())
        events, real_events = [("2026-12-07 13:00", "- 2026-12-07 13:00 to 2026-12-07 14:00 (Busy): **Design\x1b review** @ Room 2"),
                               ("2026-12-07 09:00", "- 2026-12-07 09:00 to 2026-12-07 09:30 (Busy): **Stand-up**")], toolset.outlook._calendar_events
        toolset.outlook._calendar_events = lambda folder, start, end, limit: (events, 0)
        self.addCleanup(setattr, toolset.outlook, "_calendar_events", real_events)
        found = agent.board.meetings_today()
        self.assertEqual(calls[-1], 9)
        self.assertEqual(found[0], "2026-12-07 09:00 to 2026-12-07 09:30: Stand-up")
        self.assertNotIn("\x1b", found[1])
        saved = core.env.DEV_MODE
        core.env.DEV_MODE = True
        self.addCleanup(setattr, core.env, "DEV_MODE", saved)
        self.assertIsNone(agent.board.meetings_today())


class AheadTests(BoardCase):
    def test_the_coming_days_count_what_is_due_and_whose_it_is(self):
        self.busy()
        put(os.path.join(self.kept, "Charlie", "Charlie Tracker.xlsx"), "")     # not set up: nothing of it is counted
        found = agent.board.ahead(DAY)
        self.assertEqual((found["day"], len(found["days"]), found["days"][0]["date"], found["days"][-1]["date"]),
                         (DAY, agent.board.AHEAD_DAYS, DAY, DAY + dt.timedelta(days=agent.board.AHEAD_DAYS - 1)))
        due = {d["date"].day: (d["mine"], d["others"]) for d in found["days"] if d["mine"] or d["others"]}
        self.assertEqual(due, {7: (1, 0), 10: (1, 0), 12: (0, 1)})    # A-02, A-03, step 3; the late ones and A-04 on the 30th are not in these days
        self.assertEqual(len(found["plans"]), 1)
        plan = found["plans"][0]
        self.assertEqual((plan["number"], plan["name"]), (1, "Alpha"))
        self.assertEqual([(s["n"], s["name"], s["start"], s["end"], s["done"], s["late"], s["state"]) for s in plan["steps"]],
                         [("1", "Survey", "2026-11-01", "2026-11-10", True, 0, "done"), ("2", "Design", "2026-11-11", "2026-12-04", False, 3, "now"),
                          ("3", "Install", "2026-12-05", "2026-12-12", False, 0, "now"), ("4", "Test", "2027-01-05", "2027-01-09", False, 0, "planned")])
        json.dumps(found, default=str)

    def test_an_action_and_the_step_for_the_same_work_count_once(self):
        make_project(self.kept, "Alpha", text="---\nproject: {name}\n---\n\n## Action Tracker\n| ID | Task | Action Owner | POC | Suspense | Status | Opened |\n"
                     "| --- | --- | --- | --- | --- | --- | --- |\n| A-01 | Install | Me | | 2026-12-12 | Open | 2026-12-01 |\n\n"
                     "## Schedule\n| Step | Name | Owner | Start | End | Done |\n| --- | --- | --- | --- | --- | --- |\n| 1 | install | Vendor | 2026-12-05 | 2026-12-12 | No |\n"
                     "| 2 | Hand over | Vendor | | 2026-12-12 | No |\n")
        found = agent.board.ahead(DAY)
        self.assertEqual([(d["mine"], d["others"]) for d in found["days"] if d["date"].day == 12], [(1, 1)])
        self.assertEqual([(s["start"], s["end"]) for s in found["plans"][0]["steps"]], [("2026-12-05", "2026-12-12"), ("2026-12-12", "2026-12-12")])

    def test_a_task_that_comes_round_again_counts_on_each_of_its_days(self):
        make_project(self.kept, "Alpha", text="---\nproject: {name}\n---\n\n## Action Tracker\n| ID | Task | Action Owner | POC | Suspense | Status | Opened |\n"
                     "| --- | --- | --- | --- | --- | --- | --- |\n| A-01 | Send weekly report | Me | | 2026-12-09 | Open | 2026-12-01 |\n"
                     "| A-02 | Send weekly report | Me | | 2026-12-16 | Open | 2026-12-01 |\n"
                     "| A-03 | Follow up | Me | | 2026-12-10 | Open | 2026-12-01 |\n| A-04 | Follow up | Vendor | J. Doe | 2026-12-10 | Open | 2026-12-01 |\n"
                     "| A-05 | Purchase order | Me | | 2026-12-11 | Open | 2026-12-01 |\n\n"
                     "## Schedule\n| Step | Name | Owner | Start | End | Done |\n| --- | --- | --- | --- | --- | --- |\n| 1 | Purchase order | Vendor | 2026-12-05 | 2026-12-14 | No |\n"
                     "| 2 | follow up | Vendor | 2026-12-08 | 2026-12-10 | No |\n")
        found = agent.board.ahead(DAY)
        due = {d["date"].day: (d["mine"], d["others"]) for d in found["days"] if d["mine"] or d["others"]}
        # the report on both its days; two actions with the same words on the 10th are two, and the step of that name due that day is the same
        # work as one of them; the purchase order's action on the 11th and its step, which ends on the 14th, are two days' work
        self.assertEqual(due, {9: (1, 0), 10: (1, 1), 11: (1, 0), 14: (0, 1), 16: (1, 0)})
        week = agent.board.today(DAY, meetings=False)["week"]            # the lists hold the same things: the page pairs them the same way
        self.assertEqual(sorted((i["date"].day, i["kind"], i["task"].lower()) for i in week),
                         [(9, "action", "send weekly report"), (10, "action", "follow up"), (10, "action", "follow up"),      # the step of that name and day is the action's own (agent.board._covers)
                          (11, "action", "purchase order"), (14, "step", "purchase order")])

    def test_a_project_that_cannot_be_reached_keeps_its_last_seen_schedule_and_counts_nothing(self):
        other = os.path.join(self.ws, "Shared")
        make_project(other, "Zulu", text=BUSY)
        keep_in(self.kept, other)
        before = agent.board.ahead(DAY)
        self.assertEqual([(p["number"], p["as_of"]) for p in before["plans"]], [(1, None)])
        self.assertTrue(any(d["mine"] or d["others"] for d in before["days"]))
        real = os.listdir

        def listdir(path="."):
            if os.path.normcase(str(path)) == os.path.normcase(other):
                raise OSError("the drive is not connected")
            return real(path)
        os.listdir = listdir
        self.addCleanup(setattr, os, "listdir", real)
        later = DAY + dt.timedelta(days=2)
        found = agent.board.ahead(later)
        self.assertEqual([(d["mine"], d["others"]) for d in found["days"]], [(0, 0)] * agent.board.AHEAD_DAYS)   # what is due there now is not known
        (plan,) = found["plans"]
        self.assertEqual((plan["number"], plan["name"], plan["as_of"], len(plan["steps"])), (0, "Zulu", DAY, 4))
        self.assertEqual(plan["folder"], agent.board.board(later)["rows"][0]["folder"])       # how the page finds the row it belongs to
        json.dumps(found, default=str)

    def test_each_day_carries_the_things_its_column_counts(self):
        self.busy()
        found = agent.board.ahead(DAY)
        for d in found["days"]:          # a column's number is the rows listed when it is pressed, and whose they are
            self.assertEqual((sum(i["mine"] for i in d["items"]), sum(not i["mine"] for i in d["items"])), (d["mine"], d["others"]), d["date"])
        things = {d["date"].day: [(i["kind"], i["code"], i["task"], i["mine"], i["days"], i["date"], i["project"], i["number"]) for i in d["items"]] for d in found["days"] if d["items"]}
        self.assertEqual(things, {7: [("action", "A-02", "Sign the scope", True, 0, DAY, "Alpha", 1)], 10: [("action", "A-03", "Book the room", True, 3, DAY + dt.timedelta(days=3), "Alpha", 1)],
                                  12: [("step", "Step 3", "Install", False, 5, DAY + dt.timedelta(days=5), "Alpha", 1)]})
        week = agent.board.today(DAY, meetings=False)
        self.assertEqual(set(found["days"][0]["items"][0]), set(week["due_today"][0]))      # made as Today's lists make theirs: the page draws both with the same row
        json.dumps(found, default=str)

    def test_a_days_things_leave_out_what_an_action_already_stands_for(self):
        make_project(self.kept, "Alpha", text="---\nproject: {name}\n---\n\n## Action Tracker\n| ID | Task | Action Owner | POC | Suspense | Status | Opened |\n"
                     "| --- | --- | --- | --- | --- | --- | --- |\n| A-01 | Install | Vendor | J. Doe | 2026-12-12 | Open | 2026-12-01 |\n"
                     "| A-02 | Dedicated 20 A circuit in closet 2B | Me | | 2026-12-22 | Open | 2026-12-01 |\n| A-03 | Follow up | Me | | 2026-12-12 | Open | 2026-12-01 |\n\n"
                     "## Schedule\n| Step | Name | Owner | Start | End | Done |\n| --- | --- | --- | --- | --- | --- |\n| 1 | install | Vendor | 2026-12-05 | 2026-12-12 | No |\n"
                     "| 2 | Hand over | Vendor | | 2026-12-12 | No |\n| 3 | Dedicated circuit, closet 2B | Me | 2026-12-15 | 2026-12-23 | No |\n| 4 | Survey | Vendor | 2026-12-01 | 2026-12-12 | Yes |\n")
        found = agent.board.ahead(DAY, days=10)
        days = {d["date"].day: d for d in found["days"]}
        # the 12th: the user's own first, then the action that stands for step 1 with the step's number beside it, then the step no action stands for; the finished step is not there
        self.assertEqual([(i["code"], i["also"], i["mine"]) for i in days[12]["items"]], [("A-03", [], True), ("A-01", ["Step 1"], False), ("Step 2", [], False)])
        self.assertEqual((days[12]["mine"], days[12]["others"]), (1, 2))
        # the 16th is the last of these days: the action due on the 22nd is past them, and the step it stands for (in other words, see _covers) is not listed in its place
        self.assertEqual([len(d["items"]) for d in found["days"]], [d["mine"] + d["others"] for d in found["days"]])
        self.assertEqual(sum(len(d["items"]) for d in found["days"]), 3)
        longer = {d["date"].day: d for d in agent.board.ahead(DAY, days=17)["days"]}
        self.assertEqual(([(i["code"], i["also"]) for i in longer[22]["items"]], longer[23]["items"]), ([("A-02", ["Step 3"])], []))

    def test_a_project_that_cannot_be_read_adds_no_things_to_a_day(self):
        self.busy()
        put(os.path.join(self.kept, "Charlie", "Charlie Tracker.xlsx"), "")     # not set up
        found = agent.board.ahead(DAY)
        self.assertEqual({i["project"] for d in found["days"] for i in d["items"]}, {"Alpha"})

    def test_with_no_projects_the_days_are_there_and_empty(self):
        keep_in()
        found = agent.board.ahead(DAY, days=3)
        self.assertEqual(([(d["mine"], d["others"], d["items"]) for d in found["days"]], found["plans"]), ([(0, 0, [])] * 3, []))


OURS = """---
project: {name}
---

## Action Tracker
| Action ID | Action Owner | Task | Assigned To | Due | Status | Opened |
| --- | --- | --- | --- | --- | --- | --- |
| A-01 | WAITING ON INTERNAL | Run the circuit | Tomas Greer | 2026-11-30 | Open | 2026-11-05 |
| A-02 | MY ACTION (Jordan Avery) | Order the switch | Wes Holt | 2026-12-09 | Open | 2026-12-01 |
| A-03 | MY ACTION (Jordan Avery) | Send the weekly report | | 2026-12-08 | Open | 2026-12-01 |
| A-04 | MY ACTION (Jordan Avery) | Send the weekly report | | 2026-12-15 | Open | 2026-12-01 |

## Schedule
| Step | Name | Owner | Start | End | Done |
| --- | --- | --- | --- | --- | --- |
| 1 | Order the switch | Jordan Avery | 2026-12-01 | 2026-12-09 | No |
| 2 | Write the handover | jordan  avery | 2026-12-08 | 2026-12-10 | No |
| 3 | Pull cable | Avery Jordan | 2026-12-08 | 2026-12-11 | No |
"""


TWICE = """---
project: {name}
---

## Action Tracker
| Action ID | Action Owner | Task | Assigned To | Due | Status | Opened |
| --- | --- | --- | --- | --- | --- | --- |
| A-01 | WAITING ON INTERNAL | Dedicated 20 A circuit in closet 2B | Tomas Greer | 2026-12-04 | Open | 2026-11-05 |
| A-02 | MY ACTION (Jordan Avery) | Call the fire marshal | | 2026-12-11 | Open | 2026-12-01 |
| A-03 | WAITING ON VENDOR | Ship the switch | Wes Holt | 2026-12-30 | Open | 2026-11-20 |

## Schedule
| Step | Name | Owner | Start | End | Done |
| --- | --- | --- | --- | --- | --- |
| 1 | Dedicated circuit, closet 2B | Tomas Greer | 2026-11-30 | 2026-12-04 | No |
| 2 | Write the handover | Jordan Avery | 2026-12-08 | 2026-12-11 | No |
| 3 | Dedicated circuit, closet 2B | Elliot Brandt | 2026-11-30 | 2026-12-04 | No |
| 4 | Ship the switch to site | Wes Holt | 2027-01-04 | 2027-01-08 | No |
"""


class OldNameTests(BoardCase):
    """A record still called _project.md is a project like any other, and gets today's name as Home finds it."""

    def test_home_renames_it_without_a_question_and_changes_nothing_in_it(self):
        from eustace.ui import window_view as wv
        from test_projects import events
        old = os.path.join(make_project(self.kept, "Old One", "_project.md", text=BUSY), "_project.md")
        os.makedirs(os.path.join(self.kept, "_SLIDES"))
        put(os.path.join(self.kept, "_SLIDES", "Deck Tracker.xlsx"), "")      # a shared folder, with a workbook that looks like a tracker
        put(os.path.join(self.kept, "AGENT.md"), "notes")
        put(os.path.join(self.kept, "Master Tracker.xlsx"), "")
        with open(old, encoding="utf-8") as f:
            before = f.read()
        home = wv.home_data()
        self.assertEqual([(r["name"], r["set_up"], r["old_name"], r["flag"]) for r in home["board"]["rows"]], [("Old One", True, False, "RED")])      # nothing else in the folder is a project
        self.assertFalse(os.path.exists(old))
        with open(os.path.join(os.path.dirname(old), "PROJECT.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual([len(e["renamed"]) for e in events("records_renamed")], [1])
        wv.home_data()
        self.assertEqual(len(events("records_renamed")), 1)      # once

    def test_a_no_said_before_is_kept_and_a_folder_with_both_names_is_left(self):
        from eustace.ui import window_view as wv
        old = os.path.join(make_project(self.kept, "Old One", "_project.md", text=BUSY), "_project.md")
        both = make_project(self.kept, "Both", "_project.md", text=BUSY)
        put(os.path.join(both, "PROJECT.md"), BUSY.format(name="Both"))
        core.config._update_config(**{agent.projects.OLD_NAMES_KEY: "keep"})
        self.assertEqual([r["old_name"] for r in wv.home_data()["board"]["rows"]], [False, True])
        self.assertTrue(os.path.isfile(old))
        core.config._update_config(**{agent.projects.OLD_NAMES_KEY: ""})
        self.assertEqual([r["old_name"] for r in wv.home_data()["board"]["rows"]], [False, False])
        self.assertTrue(os.path.isfile(os.path.join(both, "_project.md")))      # its PROJECT.md is the record: the old file is not touched


class CoveredTests(BoardCase):
    """An action and the schedule step for the same work, named in different words, are one thing to do."""

    def setUp(self):
        super().setUp()
        make_project(self.kept, "Alpha", text=TWICE)
        self.day = dt.date(2026, 12, 10)

    def test_a_step_an_action_stands_for_is_listed_once(self):
        found = agent.board.today(self.day, meetings=False)
        late = [(i["code"], i["also"]) for i in found["overdue"]]
        self.assertIn(("A-01", ["Step 1"]), late)
        self.assertNotIn("Step 1", [code for code, _ in late])

    def test_the_same_words_with_another_owner_are_another_thing(self):
        self.assertIn("Step 3", [i["code"] for i in agent.board.today(self.day, meetings=False)["overdue"]])

    def test_the_same_owner_and_day_with_other_words_are_another_thing(self):
        self.assertIn("Step 2", [i["code"] for i in agent.board.today(self.day, meetings=False)["week"]])

    def test_the_same_words_outside_the_steps_days_are_another_thing(self):
        self.assertEqual(agent.board._covers(agent.board.digests(self.day)[0][0]["digest"]), {0: 0})

    def test_the_row_and_the_chart_count_it_once(self):
        row = agent.board.board(self.day)["rows"][0]
        self.assertEqual((row["overdue"], row["late"]), (1, 2))      # A-01 with step 1, and step 3
        days = {d["date"]: d for d in agent.board.ahead(self.day)["days"]}
        day = days[dt.date(2026, 12, 11)]
        self.assertEqual({k: v for k, v in day.items() if k != "items"}, {"date": dt.date(2026, 12, 11), "mine": 2, "others": 0})
        self.assertEqual((len(day["items"]), all(i["mine"] for i in day["items"])), (2, True))      # the things themselves, one for each counted

    def test_a_long_wait_that_is_overdue_is_a_wait_too(self):
        found = agent.board.today(self.day, meetings=False)
        self.assertEqual([(i["code"], i["days"], i["late"]) for i in found["waits"]], [("A-01", 35, 6), ("A-03", 20, 0)])
        self.assertEqual([i["code"] for i in found["waiting"]], ["A-03"])      # /today's text says an overdue one once, under Overdue


class WhoseTests(BoardCase):
    """Whose move a thing is, and who to chase: what Home's lists and chart are sorted and colored by."""

    def test_the_person_to_chase_is_named_not_the_status(self):
        make_project(self.kept, "Alpha", text=OURS)
        late = agent.board.today(DAY, meetings=False)["overdue"]
        self.assertEqual([(i["code"], i["who"], i["mine"]) for i in late], [("A-01", "Tomas Greer", False)])      # not "WAITING ON INTERNAL"

    def test_the_person_is_not_taken_from_a_column_of_dates_or_of_who_asked(self):
        rows = "| A-01 | WAITING ON Sam Lee | Run the circuit | {} | 2026-11-30 | Open | 2026-11-05 |\n"
        for n, (header, cell, who) in enumerate((("Date Assigned", "2026-11-05", "WAITING ON Sam Lee"), ("Assigned By", "Mara Lindqvist", "WAITING ON Sam Lee"),
                                                 ("Assigned To", "Sam Lee", "Sam Lee"), ("POC", "Sam Lee", "Sam Lee"))):
            make_project(self.kept, f"P{n}", text="---\nproject: {name}\n---\n\n## Action Tracker\n| Action ID | Action Owner | Task | " + header
                         + " | Due | Status | Opened |\n| --- | --- | --- | --- | --- | --- | --- |\n" + rows.format(cell))
        self.assertEqual([i["who"] for i in agent.board.today(DAY, meetings=False)["overdue"]], ["WAITING ON Sam Lee", "WAITING ON Sam Lee", "Sam Lee", "Sam Lee"])

    def test_an_action_with_someone_else_does_not_wait_on_the_user(self):
        make_project(self.kept, "Alpha", text=OURS.replace("| Run the circuit | Tomas Greer |", "| Run the circuit | Jordan Avery |"))
        late = agent.board.today(DAY, meetings=False)["overdue"]
        self.assertEqual([(i["who"], i["mine"]) for i in late], [("WAITING ON INTERNAL", False)])

    def test_only_a_name_beside_my_action_is_the_users_name(self):
        text = OURS.replace("MY ACTION (Jordan Avery)", "MY ACTION (Legal)").replace("| Jordan Avery | 2026-12-01", "| Legal | 2026-12-01")
        make_project(self.kept, "Alpha", text=text + "| 4 | Review | see notes | 2026-12-08 | 2026-12-10 | No |\n")
        make_project(self.kept, "Bravo", text=OURS.replace("WAITING ON INTERNAL", "WAITING ON Sam Lee (My Boss)").replace("| Avery Jordan |", "| My Boss |").replace("MY ACTION (Jordan Avery)", "Me"))
        week = agent.board.today(DAY, meetings=False)["week"]
        self.assertEqual([i["code"] for i in week if i["kind"] == "step" and i["mine"]], [])

    def test_a_step_the_user_owns_is_the_users(self):
        make_project(self.kept, "Alpha", text=OURS)
        week = agent.board.today(DAY, meetings=False)["week"]
        self.assertEqual([(i["code"], i["mine"]) for i in week if i["kind"] == "step"], [("Step 2", True), ("Step 3", False)])      # step 1 is A-02's work: the action is listed, with the step beside it
        self.assertEqual([i["also"] for i in week if i["code"] == "A-02"], [["Step 1"]])
        days = {d["date"].day: (d["mine"], d["others"]) for d in agent.board.ahead(DAY)["days"] if d["mine"] or d["others"]}
        self.assertEqual(days, {8: (1, 0), 9: (1, 0), 10: (1, 0), 11: (0, 1), 15: (1, 0)})      # step 1 and A-02 are one thing; step 2 is the user's

    def test_a_task_that_comes_round_again_is_due_each_time(self):
        make_project(self.kept, "Alpha", text=OURS)
        days = {d["date"].day: d["mine"] for d in agent.board.ahead(DAY)["days"]}
        self.assertEqual((days[8], days[15]), (1, 1))

    def test_of_two_things_on_one_day_the_users_own_is_first(self):
        make_project(self.kept, "Alpha", text=OURS.replace("| 3 | Pull cable | Avery Jordan | 2026-12-08 | 2026-12-11 | No |",
                                                           "| 3 | Pull cable | Vendor | 2026-12-01 | 2026-12-07 | No |\n| 4 | Sign off | Me | 2026-12-01 | 2026-12-07 | No |"))
        found = agent.board.today(DAY, meetings=False)
        self.assertEqual([(i["task"], i["mine"]) for i in found["due_today"]], [("Sign off", True), ("Pull cable", False)])

    def test_a_late_step_makes_its_project_late(self):
        make_project(self.kept, "Alpha", text="---\nproject: {name}\n---\n\n## Schedule\n| Step | Name | Owner | Start | End | Done |\n| --- | --- | --- | --- | --- | --- |\n"
                     "| 1 | Survey | Vendor | 2026-11-01 | 2026-12-02 | No |\n\n## Timeline & History\n| Date | Milestone |\n| --- | --- |\n| 2026-12-05 | Started |\n")
        self.busy("Bravo")
        alpha, bravo = agent.board.board(DAY)["rows"]
        self.assertEqual((alpha["flag"], alpha["why"], alpha["overdue"], alpha["late"]), ("AMBER", "Step 1 is 5 days late", 0, 1))
        self.assertEqual((bravo["flag"], bravo["overdue"], bravo["late"]), ("RED", 1, 2))       # A-01, and step 2, which no overdue action is for

    def test_a_record_that_cannot_be_read_is_not_named_by_its_path(self):
        folder = make_project(self.kept, "Alpha")
        with open(agent.projects.record_of(folder), "wb") as f:
            f.write(bytes(range(256)) * 4)
        said = agent.board.digests(DAY)[0][0]["digest"]["error"]
        self.assertEqual(said, "The record is not a text file.")


class BoardTests(BoardCase):
    def test_a_row_per_project_in_the_order_project_numbers_them(self):
        alpha = self.busy()
        make_project(self.kept, "Bravo")
        put(os.path.join(self.kept, "Charlie", "Charlie Tracker.xlsx"), "")
        make_project(self.kept, "Delta", text="---\nproject: {name}\n---\n\n## Timeline & History\n| Date | Milestone |\n| --- | --- |\n| 2026-12-05 | Started |\n")
        os.chdir(alpha)
        agent.sessions.save_session([{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}], name="one", quiet=True)
        os.chdir(self.ws)
        agent.sessions.save_session([{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}], name="two", quiet=True)
        found = agent.board.board(DAY, here=os.path.join(alpha))
        rows = found["rows"]
        self.assertEqual([(r["number"], r["name"], r["set_up"], r["here"], r["chats"]) for r in rows],
                         [(1, "Alpha", True, True, 1), (2, "Bravo", True, False, 0), (3, "Charlie", False, False, 0), (4, "Delta", True, False, 0)])
        self.assertEqual([p["name"] for p in agent.projects.find_projects()[0]], [r["name"] for r in rows])
        self.assertEqual((rows[0]["flag"], rows[0]["open"], rows[0]["overdue"], rows[0]["next"]["id"], rows[0]["date"]),
                         ("RED", 5, 1, "A-01", (DAY, "A-02 Sign the scope")))
        self.assertEqual((rows[1]["next"]["id"], rows[1]["date"][0]), ("A-01", dt.date(2026, 12, 20)))
        self.assertNotIn("flag", rows[2])
        self.assertEqual((rows[3]["flag"], rows[3]["open"], rows[3]["next"], rows[3]["date"], rows[3]["idle"]), ("GREEN", 0, None, None, 2))
        self.assertEqual(found["no_project"], 1)

    def test_the_action_to_look_at(self):
        pick = lambda *acts: agent.board._next_action({"actions": [dict(zip(("id", "due", "overdue"), a)) for a in acts]})
        self.assertIsNone(pick())
        self.assertEqual(pick(("a", "", 0), ("b", "2026-12-20", 0), ("c", "2026-12-10", 0))["id"], "c")
        self.assertEqual(pick(("a", "2026-12-01", 6), ("b", "2026-11-01", 36), ("c", "2026-12-10", 0))["id"], "b")
        self.assertEqual(pick(("a", "", 0), ("b", "when able", 0))["id"], "a")


class PageTests(BoardCase):
    def test_a_projects_page(self):
        alpha = self.busy()
        os.chdir(alpha)
        agent.sessions.save_session([{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}], name="one", quiet=True)
        found = agent.board.page(alpha, DAY)
        self.assertEqual((found["name"], found["record"], found["old_name"]), ("Alpha", os.path.join(alpha, "PROJECT.md"), False))
        self.assertEqual(found["digest"]["flag"], "RED")
        self.assertEqual([n for n, _ in found["chats"]], [1])
        self.assertEqual(found["next_date"], (DAY, "A-02 Sign the scope"))

    def test_a_project_kept_nowhere_has_a_page_too_and_is_not_remembered(self):
        away = make_project(os.path.join(self.ws, "Elsewhere"), "Solo", record_name="_project.md")
        found = agent.board.page(away, DAY)
        self.assertEqual((found["name"], found["old_name"], found["digest"]["flag"]), ("Solo", True, "AMBER"))
        self.assertIsNone(agent.board.page(self.ws, DAY))
        self.assertFalse(os.path.exists(agent.board._seen_path()) and "Solo" in open(agent.board._seen_path(), encoding="utf-8").read())


class CommandTests(BoardCase):
    def run_command(self, line):
        with typed():
            return ui.startscreen._submit(new_state(), line)

    def lines(self):
        return [" ".join(line.split()) for line in output().splitlines()]

    def test_today(self):
        self.busy()
        make_project(self.kept, "Bravo")
        self.assertIsNone(self.run_command("/today"))
        lines = self.lines()
        self.assertIn("Today Monday 7 December", lines)
        self.assertEqual(lines[lines.index("Overdue (3)") + 1], "21 days late A-01 Get the quote J. Doe 1. Alpha")
        self.assertEqual(lines[lines.index("Due today (1)") + 1], "today A-02 Sign the scope you 1. Alpha")
        self.assertEqual(lines[lines.index("Waiting on others (1)") + 1], "27 days A-04 Approve the drawings R. Roe 1. Alpha")
        self.assertEqual(lines[lines.index("Next 7 days (2)") + 1], "Thu 10 Dec A-03 Book the room you 1. Alpha")
        self.assertNotIn("Meetings today", " ".join(lines))

    def test_today_with_nothing_due_and_with_no_folder(self):
        make_project(self.kept, "Delta", text="---\nproject: {name}\n---\n\n## Timeline & History\n| Date | Milestone |\n| --- | --- |\n| 2026-12-05 | Started |\n")
        self.run_command("/today")
        self.assertIn("Nothing is overdue", output())
        keep_in()
        self.run_command("/today")
        self.assertIn("/project folder <folder>", output())

    def test_the_board(self):
        alpha = self.busy()
        put(os.path.join(alpha, "loose one.txt"), "")
        make_project(self.kept, "Bravo", record_name="_project.md")
        self.run_command("/projects")
        lines = self.lines()
        self.assertIn("# Project Status Open Look at Next date To file Chats", lines)
        self.assertIn("1 Alpha RED 5, 1 late A-01 Get the quote (J. Doe, 21 days late) today 1", lines)
        self.assertIn("2 Bravo AMBER 2, 1 late A-01 Get the quote (J. Doe, 6 days late) Sun 20 Dec", lines)
        self.assertIn("1 record called _project.md renamed to PROJECT.md. Nothing in it changed.", " ".join(lines))

    def test_a_long_board_fits_a_narrow_window(self):
        for n in range(30):
            make_project(self.kept, f"Project with a very long name number {n:02d} that goes on")
        saved = core.term.console.width
        core.term.console.width = 60
        self.addCleanup(setattr, core.term.console, "width", saved)
        self.run_command("/projects")
        rows = [line for line in output().splitlines() if "AMBER" in line]
        self.assertEqual(len(rows), 30)
        self.assertTrue(all(len(line.rstrip()) <= 60 for line in output().splitlines()))
        self.assertTrue(all(line.split()[0].isdigit() and line.rstrip().endswith("Sun 20 Dec") for line in rows), rows[:2])     # the ends are kept
        self.run_command("/today")
        late = [line for line in output().splitlines() if "days late" in line]
        self.assertEqual(len(late), ui.commands.TODAY_MAX_ROWS)
        self.assertTrue(all(len(line.rstrip()) <= 60 and line.strip().startswith("6 days late  A-01") for line in late), late[:2])
        self.assertIn("and 18 more", output())

    def test_the_page_of_the_project_eustace_is_in(self):
        alpha = self.busy()
        put(os.path.join(alpha, "loose one.txt"), "")
        os.chdir(os.path.join(alpha))
        self.run_command("/project")
        lines = self.lines()
        self.assertIn("Alpha RED A-01 is 21 days past suspense", lines)
        self.assertIn("Last logged Wed 2 Dec: Kickoff held, minutes in kickoff-minutes.docx", lines)
        self.assertEqual(lines[lines.index("Yours (3)") + 1:lines.index("Yours (3)") + 4],
                         ["today A-02 Sign the scope", "Thu 10 Dec A-03 Book the room", "Mon 1 Mar 2027 A-06 Far off thing"])
        self.assertEqual(lines[lines.index("With others (2)") + 1], "21 days late A-01 Get the quote J. Doe, 35 days")
        self.assertEqual(lines[lines.index("Schedule (1 of 4 steps done)") + 1:lines.index("Schedule (1 of 4 steps done)") + 3],
                         ["3 days late Step 2, Design R. Roe", "ends Sat 12 Dec Step 3, Install Vendor"])
        self.assertIn("To file (1, /file files them) loose one.txt", lines)

    def test_markup_in_a_record_is_printed_not_obeyed(self):
        make_project(self.kept, "Alpha", text=BUSY.replace("Get the quote", "Get [bold red]the[/] [link=http://x]quote").replace("J. Doe", "[/dim]"))
        os.chdir(os.path.join(self.kept, "Alpha"))
        for line in ("/project", "/projects", "/today"):
            self.run_command(line)
            self.assertIn("Get [bold red]the[/] [link=http://x]quote", " ".join(self.lines()), line)


if __name__ == "__main__":
    unittest.main()
