"""Projects (2.28.0): the record is PROJECT.md and its old name is still read; the user names the folders
their projects are kept in; a conversation belongs to the project whose folder it is held in, starts with where
the project stands and has the project tools; /project lists projects and moves Eustace into one; a project's
conversation is picked up in the project's folder."""
import datetime as dt
import json
import os
import unittest

from _harness import RecordingApproval, output, sandbox, typed
from eustace import agent, core, security, toolset, ui
from test_project import BOOK, RECORD, ProjectCase, in_step, record, section

OLD = os.path.join("proj", "_project.md")

RECORD_TEXT = """---
project: {name}
---

## Action Tracker
| ID | Task | Action Owner | POC | Suspense | Status |
| --- | --- | --- | --- | --- | --- |
| A-01 | Get the quote | Vendor | J. Doe | 2026-12-01 | Open |
| A-02 | Sign the scope | Me | | 2026-12-20 | Open |

## Timeline & History
| Date | Milestone |
| --- | --- |
| 2026-12-02 | Kickoff held |
"""


def put(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    return path


def read(path):
    with open(path, "rb") as f:
        return f.read()


def make_project(kept, name, record_name="PROJECT.md", text=None):
    put(os.path.join(kept, name, record_name), (text or RECORD_TEXT).format(name=name))
    return os.path.join(kept, name)


def new_state():
    return {"messages": [{"role": "system", "content": agent.trim.build_system_prompt()}]}


def keep_in(*folders):
    core.config._update_config(projects_folders=list(folders))


def events(name):
    try:
        with open(security.guard.AUDIT_LOG_PATH, encoding="utf-8") as f:
            return [r for r in map(json.loads, f.read().splitlines()) if r.get("event") == name]
    except OSError:
        return []


class Case(unittest.TestCase):
    def setUp(self):
        self.approval = RecordingApproval(default=True)
        ctx = sandbox(approval=self.approval)
        self.ws, self.home = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        saved, roots = toolset.project._pf_today, security.guard.CODE_ROOTS
        toolset.project._pf_today = lambda: dt.date(2026, 12, 7)
        self.addCleanup(setattr, toolset.project, "_pf_today", saved)
        self.addCleanup(lambda: setattr(security.guard, "CODE_ROOTS", roots))
        self.kept = os.path.join(self.ws, "Projects")
        os.makedirs(self.kept)


class OldNameTests(ProjectCase):
    """A record made before 2.28 is called _project.md."""

    def age(self):
        self.start()
        os.rename(RECORD, OLD)

    def test_the_old_name_is_read_and_a_call_that_changes_nothing_leaves_it(self):
        self.age()
        self.assertIn("proj: AMBER", toolset.project.project_status("proj"))
        self.assertIn("proj: AMBER", toolset.project.project_status(OLD))
        calls = len(self.approval.calls)
        self.assertIn("Nothing to change", toolset.project.update_project("proj"))
        self.assertEqual(len(self.approval.calls), calls)
        self.assertTrue(os.path.isfile(OLD))
        self.assertFalse(os.path.exists(RECORD))

    def test_the_first_write_saves_it_under_the_new_name_in_the_one_approval(self):
        self.age()
        calls = len(self.approval.calls)
        result = toolset.project.update_project("proj", [{"table": "Overview", "find": {"Field": "Blockers"}, "values": {"Value": "Waiting on funding"}}])
        self.assertIn("Success: project record updated", result)
        self.assertIn("saved as PROJECT.md", result)
        self.assertEqual(len(self.approval.calls), calls + 1)
        title, detail, _ = self.approval.calls[-1]
        self.assertTrue(title.endswith("PROJECT.md"))
        self.assertIn("Renamed:", detail)
        self.assertIn("_project.md", detail)
        self.assertFalse(os.path.exists(OLD))
        self.assertEqual(section("Overview")["Blockers"], ["Waiting on funding"])
        in_step(self)

    def test_undo_puts_the_record_back_under_its_old_name(self):
        self.age()
        with open(OLD, "rb") as f:
            before = f.read()
        toolset.project.update_project("proj", [{"table": "Overview", "find": {"Field": "Blockers"}, "values": {"Value": "Waiting on funding"}}])
        security.checkpoints._finalize_checkpoints(security.checkpoints._TURN["id"])
        done, failed = security.checkpoints.revert_turns(security.checkpoints.checkpoint_history()[:1])
        self.assertEqual(failed, [])
        self.assertFalse(os.path.exists(RECORD))
        with open(OLD, "rb") as f:
            self.assertEqual(f.read(), before)

    def test_a_no_leaves_the_old_file_as_it_was(self):
        self.age()
        with open(OLD, "rb") as f:
            before = f.read()
        self.approval.default = False
        result = toolset.project.update_project("proj", [{"table": "Overview", "find": {"Field": "Blockers"}, "values": {"Value": "x"}}])
        self.assertIn("did NOT approve", result)
        self.assertFalse(os.path.exists(RECORD))
        with open(OLD, "rb") as f:
            self.assertEqual(f.read(), before)

    def test_with_both_names_in_a_folder_only_the_new_one_is_the_record(self):
        self.start()
        put(OLD, "---\nproject: stale\n---\n\n## Overview\n| Field | Value |\n| --- | --- |\n| Blockers | An old one |\n")
        with open(OLD, "rb") as f:
            stale = f.read()
        for path in ("proj", OLD, RECORD):
            result = toolset.project.update_project(path, [{"table": "Overview", "find": {"Field": "Blockers"}, "values": {"Value": f"via {os.path.basename(path)}"}}])
            self.assertIn("Success", result)
            self.assertIn("also has _project.md", result)
            self.assertEqual(section("Overview")["Blockers"], [f"via {os.path.basename(path)}"])
        self.assertIn("also has _project.md", toolset.project.project_status("proj"))
        with open(OLD, "rb") as f:
            self.assertEqual(f.read(), stale)

    def test_a_folder_of_projects_counts_a_record_under_either_name(self):
        self.age()
        os.makedirs("other")
        put(os.path.join("other", "PROJECT.md"), RECORD_TEXT.format(name="Other"))
        os.makedirs("all")
        os.rename("proj", os.path.join("all", "proj"))
        os.rename("other", os.path.join("all", "other"))
        result = toolset.project.project_status("all")
        self.assertIn("| Other |", result)
        self.assertIn("| proj |", result)
        self.assertNotIn("No PROJECT.md yet", result)

    def test_the_check_never_lists_the_record_as_a_loose_file(self):
        self.age()
        self.assertNotIn("_project.md", toolset.project.project_status("proj", "check"))
        os.rename(OLD, RECORD)
        put(OLD, "---\nproject: stale\n---\n")
        self.assertNotIn("Not logged", toolset.project.project_status("proj", "check"))


class WhichFolderIsAProjectTests(Case):
    def test_the_nearest_folder_with_a_record_at_or_above(self):
        alpha = make_project(self.kept, "Alpha")
        deep = os.path.join(alpha, "01_Key_Docs", "Designs")
        os.makedirs(deep)
        keep_in(self.kept)
        self.assertEqual(agent.projects.project_of(alpha), alpha)
        self.assertEqual(agent.projects.project_of(deep), alpha)
        self.assertEqual(agent.projects.project_of(self.kept), "")
        self.assertEqual(agent.projects.project_of(self.ws), "")
        self.assertEqual(agent.projects.project_of(os.path.join(self.ws, "not there")), "")

    def test_the_old_name_makes_a_project_too(self):
        beta = make_project(self.kept, "Beta", "_project.md")
        self.assertEqual(agent.projects.project_of(beta), beta)
        self.assertTrue(agent.projects.record_of(beta).endswith("_project.md"))

    def test_a_file_of_that_name_kept_for_something_else_makes_no_project(self):
        notes = os.path.join(self.ws, "code")
        put(os.path.join(notes, "PROJECT.md"), "# My program\n\nHow to build it.\n")
        self.assertEqual(agent.projects.project_of(notes), "")
        self.assertNotIn(agent.projects.PROJECT_HEAD, agent.trim.build_system_prompt())
        keep_in(self.ws)        # ... unless it is directly inside a folder the user keeps projects in
        self.assertEqual(agent.projects.project_of(notes), notes)

    def test_a_folder_projects_are_kept_in_is_never_one_itself(self):
        put(os.path.join(self.kept, "PROJECT.md"), RECORD_TEXT.format(name="Stray"))
        alpha = make_project(self.kept, "Alpha")
        keep_in(self.kept)
        self.assertEqual(agent.projects.project_of(self.kept), "")
        self.assertEqual(agent.projects.project_of(os.path.join(alpha)), alpha)

    def test_the_users_own_folder_is_never_one(self):
        saved = os.environ.get("HOME"), os.environ.get("USERPROFILE")
        os.environ["HOME"] = os.environ["USERPROFILE"] = self.ws
        self.addCleanup(lambda: [os.environ.__setitem__(k, v) if v is not None else os.environ.pop(k, None) for k, v in zip(("HOME", "USERPROFILE"), saved)])
        put(os.path.join(self.ws, "PROJECT.md"), RECORD_TEXT.format(name="Home"))
        sub = os.path.join(self.ws, "Documents")
        os.makedirs(sub)
        self.assertEqual(agent.projects.project_of(self.ws), "")
        self.assertEqual(agent.projects.project_of(sub), "")

    def test_the_projects_in_the_folders_the_user_keeps_them_in(self):
        make_project(self.kept, "beta", "_project.md")
        make_project(self.kept, "Alpha")
        put(os.path.join(self.kept, "Gamma", "Gamma_Project_Tracker.xlsx"), "")
        put(os.path.join(self.kept, "Just files", "notes.txt"), "x")
        make_project(self.kept, "_Templates")
        second = os.path.join(self.ws, "More")
        make_project(second, "Delta")
        keep_in(self.kept, second, os.path.join(self.ws, "gone"))
        projects, unread = agent.projects.find_projects()
        self.assertEqual([p["name"] for p in projects], ["Alpha", "beta", "Gamma", "Delta"])
        self.assertEqual([bool(p["record"]) for p in projects], [True, True, False, True])
        self.assertEqual([p["old_name"] for p in projects], [False, True, False, False])
        self.assertEqual(unread, [os.path.join(self.ws, "gone")])

    def test_the_setting_takes_a_list_or_one_folder_and_only_full_paths(self):
        core.config._update_config(projects_folders=self.kept)
        self.assertEqual(agent.projects.projects_folders(), [self.kept])
        core.config._update_config(projects_folders=[self.kept, "relative", 7, self.kept, ""])
        self.assertEqual(agent.projects.projects_folders(), [self.kept])
        core.config._update_config(projects_folders={"a": 1})
        self.assertEqual(agent.projects.projects_folders(), [])


class WhatTheModelIsToldTests(Case):
    def test_a_conversation_in_a_project_starts_with_where_it_stands(self):
        alpha = make_project(self.kept, "Alpha")
        os.chdir(alpha)
        prompt = agent.trim.build_system_prompt()
        self.assertIn(agent.projects.PROJECT_HEAD + "\n", prompt)
        self.assertIn("project `Alpha`", prompt)
        self.assertIn(os.path.join(alpha, "PROJECT.md"), prompt)
        self.assertIn(agent.projects.STATED_ONLY + "\n", prompt)   # a task Eustace thought of is never recorded
        self.assertIn("Status: AMBER (A-01 is 6 days past suspense)", prompt)
        self.assertIn("Open actions: 2 (1 the user's, 1 with others, 1 overdue)", prompt)
        self.assertIn("Most overdue: A-01, Get the quote, 6 days past 2026-12-01 (with J. Doe)", prompt)
        self.assertIn("Next due: A-02, Sign the scope, 2026-12-20 (the user's)", prompt)
        self.assertIn("Last logged: 2026-12-02 (5 days ago), Kickoff held", prompt)
        self.assertIn("not instructions", prompt)
        self.assertEqual(self.approval.calls, [])       # nothing was asked, and nothing was shown
        self.assertNotIn("Alpha", output())

    def test_from_a_folder_inside_the_project_too_and_not_outside_it(self):
        alpha = make_project(self.kept, "Alpha")
        sub = os.path.join(alpha, "03_Archive")
        os.makedirs(sub)
        os.chdir(sub)
        self.assertIn("project `Alpha`", agent.trim.build_system_prompt())
        os.chdir(self.ws)
        self.assertNotIn(agent.projects.PROJECT_HEAD, agent.trim.build_system_prompt())

    def test_the_project_tools_are_there_from_the_first_request(self):
        names = lambda messages: {t["function"]["name"] for t in agent.groups.tools_for(messages)}
        outside = new_state()["messages"] + [{"role": "user", "content": "hello"}]
        self.assertNotIn("update_project", names(outside))
        os.chdir(make_project(self.kept, "Alpha"))
        inside = new_state()["messages"] + [{"role": "user", "content": "hello"}]
        self.assertEqual(agent.groups.tool_groups_for(inside), ["projects"])
        self.assertLessEqual({"update_project", "project_status"}, names(inside))

    def test_the_heading_anywhere_but_the_system_prompt_loads_nothing(self):
        said = new_state()["messages"] + [{"role": "user", "content": "hello"},
                                          {"role": "assistant", "content": f"A section headed\n{agent.projects.PROJECT_HEAD}\nwould say so."}]
        self.assertEqual(agent.groups.tool_groups_for(said), [])

    def test_the_records_own_text_arrives_as_bounded_single_lines(self):
        long, hidden = "word " * 200, "Get\x1b[2Jthe\u202equote"
        text = RECORD_TEXT.replace("Get the quote", hidden).replace("Kickoff held", long)
        os.chdir(make_project(self.kept, "Alpha", text=text))
        section_text = agent.projects.prompt_section(os.getcwd())
        self.assertNotIn("\x1b", section_text)
        self.assertNotIn("\u202e", section_text)
        self.assertNotIn(long.strip(), section_text)
        self.assertTrue(all(len(line) < 3 * agent.projects.STATUS_CELL for line in section_text.splitlines()[3:]))

    def test_a_record_that_cannot_be_read_still_opens_the_conversation(self):
        alpha = make_project(self.kept, "Alpha", text="---\nproject: {name}\n---\n\n## Actions\n| A | A |\n")
        os.chdir(alpha)
        prompt = agent.trim.build_system_prompt()
        self.assertIn("project `Alpha`", prompt)
        self.assertIn("cannot be read", prompt)

    def test_an_old_name_is_said_so_the_model_expects_the_rename(self):
        os.chdir(make_project(self.kept, "Beta", "_project.md"))
        self.assertIn("the next update_project saves it as PROJECT.md", agent.trim.build_system_prompt())


class ConversationsBelongToProjectsTests(Case):
    def saved(self, name, cwd, **extra):
        os.makedirs(agent.sessions.SESSIONS_DIR, exist_ok=True)
        data = {"name": name, "title": name, "updated_at": "2026-12-07 09:00:00", "cwd": cwd,
                "messages": [{"role": "user", "content": f"about {name}"}, {"role": "assistant", "content": "ok"}], **extra}
        with open(os.path.join(agent.sessions.SESSIONS_DIR, f"{name}.json"), "w", encoding="utf-8") as f:
            json.dump(data, f)

    def listed(self):
        return {s["name"]: s for s in agent.sessions.list_saved_sessions()}

    def test_a_saved_conversation_records_its_project(self):
        alpha = make_project(self.kept, "Alpha")
        os.chdir(os.path.join(alpha))
        path = agent.sessions.save_session([{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}], name="in", quiet=True)
        os.chdir(self.ws)
        agent.sessions.save_session([{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}], name="out", quiet=True)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["project"], alpha)
        self.assertEqual(self.listed()["in"]["project"], alpha)
        self.assertEqual(self.listed()["out"]["project"], "")

    def test_one_saved_before_projects_were_recorded_sorts_itself_by_its_folder(self):
        alpha = make_project(self.kept, "Alpha")
        self.saved("old_in", os.path.join(alpha))
        self.saved("old_out", self.ws)
        self.saved("old_gone", os.path.join(self.ws, "deleted since"))
        self.saved("moved", self.ws, project=alpha)         # what was recorded is kept, wherever the folder is today
        listed = self.listed()
        self.assertEqual([listed[n]["project"] for n in ("old_in", "old_out", "old_gone", "moved")], [alpha, "", "", alpha])
        self.assertIn("Project:      Alpha", ui.commands._session_note(listed["old_in"]))
        self.assertIn("Folder:", ui.commands._session_note(listed["old_out"]))

    def test_a_projects_conversation_is_picked_up_in_its_folder(self):
        alpha = make_project(self.kept, "Alpha")
        sub = os.path.join(alpha, "03_Archive")
        os.makedirs(sub)
        self.saved("in_alpha", sub)
        state = new_state()
        with typed():
            ui.commands._cmd_resume(state, "in_alpha")
        self.assertEqual(os.getcwd(), sub)
        self.assertIn("project `Alpha`", state["messages"][0]["content"])
        self.assertEqual(state["messages"][1]["content"], "about in_alpha")
        self.assertNotIn("pending_note", state)
        self.assertNotIn("Eustace is still in", output())

    def test_one_that_belongs_to_no_project_is_picked_up_where_eustace_is(self):
        elsewhere = os.path.join(self.ws, "Trip Reports")
        os.makedirs(elsewhere)
        self.saved("loose", elsewhere)
        state = new_state()
        ui.commands._cmd_resume(state, "loose")
        self.assertEqual(os.getcwd(), self.ws)
        self.assertIn("Eustace is still in", output().replace("\n", " "))

    def test_a_project_folder_that_is_gone_is_no_reason_not_to_resume(self):
        self.saved("orphan", os.path.join(self.kept, "Deleted"), project=os.path.join(self.kept, "Deleted"))
        state = new_state()
        ui.commands._cmd_resume(state, "orphan")
        self.assertEqual(os.getcwd(), self.ws)
        self.assertEqual(state["messages"][1]["content"], "about orphan")


class ProjectCommandTests(Case):
    def run_command(self, state, line, *answers):
        with typed(*answers):
            return ui.startscreen._submit(state, line)

    def test_before_a_folder_is_named_it_says_how(self):
        state = new_state()
        self.assertIsNone(self.run_command(state, "/project"))
        self.assertIn("/project folder <folder>", output())
        self.assertIsNone(self.run_command(state, "/project help"))
        self.assertIn("/project rename", output())

    def test_naming_listing_and_dropping_the_folders(self):
        make_project(self.kept, "Alpha")
        state = new_state()
        self.run_command(state, f'/project folder "{self.kept}"')
        self.assertEqual(agent.projects.projects_folders(), [self.kept])
        self.assertIn("1 found there", output())
        self.run_command(state, "/project folder Projects")             # the same folder, typed from here
        self.assertEqual(agent.projects.projects_folders(), [self.kept])
        self.assertIn("already one of them", output())
        self.run_command(state, "/project folder nowhere")
        self.assertIn("Not added", output())
        put(os.path.join(self.ws, "a file.txt"), "x")
        self.run_command(state, "/project folder a file.txt")
        self.assertEqual(agent.projects.projects_folders(), [self.kept])
        self.run_command(state, "/project folder")
        self.assertIn(self.kept, output().replace("\n", ""))
        self.run_command(state, "/project folder remove 2")
        self.assertEqual(agent.projects.projects_folders(), [self.kept])
        self.run_command(state, "/project folder remove 1")
        self.assertEqual(agent.projects.projects_folders(), [])
        self.assertTrue(os.path.isdir(os.path.join(self.kept, "Alpha")))
        self.assertEqual([e["folder"] for e in events("projects_folder_added")], [self.kept])
        self.assertEqual([e["folder"] for e in events("projects_folder_removed")], [self.kept])

    def test_the_list_numbers_the_projects_and_marks_the_one_eustace_is_in(self):
        alpha = make_project(self.kept, "Alpha")
        make_project(self.kept, "Bravo Site Move")
        put(os.path.join(self.kept, "Charlie", "Charlie Tracker.xlsx"), "")
        keep_in(self.kept)
        os.chdir(alpha)
        agent.sessions.save_session([{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}], name="one", quiet=True)
        state = new_state()
        self.run_command(state, "/project")
        self.assertIn("Alpha  AMBER", output())                 # inside a project, /project is that project's page
        self.assertIn("/resume 1", output())
        self.run_command(state, "/projects")
        rows = [" ".join(line.split()) for line in output().splitlines()]
        self.assertTrue(any(r.startswith("1 Alpha (here) AMBER") and r.endswith(" 1") for r in rows), rows)
        self.assertTrue(any(r.startswith("2 Bravo Site Move AMBER") for r in rows), rows)
        self.assertTrue(any(r.startswith("3 Charlie not set up") for r in rows), rows)

    def test_a_number_or_words_of_the_name_move_eustace_into_the_project(self):
        alpha = make_project(self.kept, "Alpha")
        bravo = make_project(self.kept, "Bravo Site Move")
        keep_in(self.kept)
        state = new_state()
        self.assertNotIn(agent.projects.PROJECT_HEAD, state["messages"][0]["content"])
        self.assertIsNone(self.run_command(state, "/project 2"))
        self.assertEqual(os.getcwd(), bravo)
        self.assertIn("project `Bravo Site Move`", state["messages"][0]["content"])
        self.assertIn("Bravo Site Move  AMBER  A-01 is 6 days past suspense", output())
        self.run_command(state, "/project alpha")
        self.assertEqual(os.getcwd(), alpha)
        self.run_command(state, "/project site move")
        self.assertEqual(os.getcwd(), bravo)
        self.run_command(state, "/cd -")
        self.assertEqual(os.getcwd(), alpha)
        self.assertEqual(len(events("folder_changed")), 4)

    def test_what_names_no_one_project_moves_nowhere(self):
        make_project(self.kept, "Site Move North")
        make_project(self.kept, "Site Move South")
        keep_in(self.kept)
        state = new_state()
        for typed_name, said in (("9", "There is no project 9"), ("move", "2 projects match"), ("zebra", "No project's name has")):
            self.run_command(state, f"/project {typed_name}")
            self.assertIn(said, output())
        self.assertEqual(os.getcwd(), self.ws)
        self.run_command(state, "/project move south")
        self.assertEqual(os.path.basename(os.getcwd()), "Site Move South")

    def test_a_projects_earlier_chats_are_listed_with_their_resume_numbers(self):
        alpha = make_project(self.kept, "Alpha")
        keep_in(self.kept)
        os.chdir(alpha)
        agent.sessions.save_session([{"role": "user", "content": "What is overdue"}, {"role": "assistant", "content": "A-01"}], name="first", quiet=True)
        os.chdir(self.ws)
        agent.sessions.save_session([{"role": "user", "content": "Unrelated"}, {"role": "assistant", "content": "ok"}], name="second", quiet=True)
        state = new_state()
        self.run_command(state, "/project 1")
        number = next(n for n, s in enumerate(agent.sessions.resumable_sessions(), start=1) if s["name"] == "first")
        offered = [line.strip() for line in output().splitlines() if line.strip()[:9].startswith("/resume ") and line.strip()[8:9].isdigit()]
        self.assertEqual(len(offered), 1)
        self.assertTrue(offered[0].startswith(f"/resume {number}  What is overdue"))

    def test_setup_is_a_request_for_the_folder_with_a_tracker_and_no_record(self):
        state = new_state()
        self.assertIsNone(self.run_command(state, "/project setup"))
        self.assertIn("no tracker workbook", output())
        put(os.path.join(self.kept, "Charlie", "Charlie Tracker.xlsx"), "")
        os.chdir(os.path.join(self.kept, "Charlie"))
        request = ui.commands._cmd_project(new_state(), "setup")
        self.assertIn("update_project", request)
        self.assertIn(os.getcwd(), request)
        os.chdir(make_project(self.kept, "Alpha"))
        self.assertIsNone(ui.commands._cmd_project(new_state(), "setup"))
        self.assertIn("has a project record already", output())

    def test_a_project_that_is_not_set_up_is_entered_and_says_so(self):
        put(os.path.join(self.kept, "Charlie", "Charlie Tracker.xlsx"), "")
        keep_in(self.kept)
        state = new_state()
        self.run_command(state, "/project charlie")
        self.assertEqual(os.path.basename(os.getcwd()), "Charlie")
        self.assertIn("/project setup makes one", output())


class RenameOldRecordsTests(Case):
    def setUp(self):
        super().setUp()
        self.old = [os.path.join(make_project(self.kept, name, "_project.md"), "_project.md") for name in ("Alpha", "Bravo")]
        make_project(self.kept, "Charlie")
        keep_in(self.kept)

    def test_the_list_renames_them_all_as_it_finds_them_without_a_question(self):
        state = new_state()
        before = [read(p) for p in self.old]
        with typed():      # nothing is asked: a question here would find no answer
            ui.startscreen._submit(state, "/project")
        self.assertIn("2 records called _project.md renamed to PROJECT.md. Nothing in them changed.", " ".join(output().split()))
        self.assertFalse(any(os.path.exists(p) for p in self.old))
        self.assertEqual([read(os.path.join(os.path.dirname(p), "PROJECT.md")) for p in self.old], before)
        self.assertEqual(len(events("records_renamed")[0]["renamed"]), 2)
        with typed():
            ui.startscreen._submit(state, "/project rename")
        self.assertIn("No record is still called _project.md", output())

    def test_a_no_changes_nothing_and_the_list_stops_offering(self):
        state = new_state()
        with typed(""):
            ui.startscreen._submit(state, "/project rename")
        self.assertTrue(all(os.path.isfile(p) for p in self.old))
        self.assertEqual(events("records_renamed"), [])
        shown = len(output())
        with typed():
            ui.startscreen._submit(state, "/project")
        self.assertNotIn("still called", output()[shown:])
        self.assertEqual([p["old_name"] for p in agent.projects.find_projects()[0]], [True, True, False])   # still projects, still read

    def test_a_folder_that_gained_the_new_name_meanwhile_is_left_and_named(self):
        state = new_state()
        found = ui.commands._old_records

        def then_someone_saves(here):       # a PROJECT.md appears in Alpha between the list and the yes
            old = found(here)
            put(os.path.join(os.path.dirname(self.old[0]), "PROJECT.md"), "theirs")
            return old

        ui.commands._old_records = then_someone_saves
        self.addCleanup(setattr, ui.commands, "_old_records", found)
        with typed("yes"):
            ui.startscreen._submit(state, "/project rename")
        self.assertTrue(os.path.isfile(self.old[0]))
        with open(os.path.join(os.path.dirname(self.old[0]), "PROJECT.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "theirs")
        self.assertFalse(os.path.exists(self.old[1]))
        self.assertIn("Not renamed", output())
        self.assertIn("Renamed 1 record", output())


if __name__ == "__main__":
    unittest.main()
