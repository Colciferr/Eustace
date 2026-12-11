"""Plan approval, the progress checklist, and /undo across requests and runs."""
import json
import os
import re
import unittest

from _harness import ScriptedClient, RecordingApproval, sandbox, text, call, typed, output, keys
from eustace import agent, core, security, toolset, ui

ENTER, DOWN, ESC = "\r", "\x1b[B", "\x1b"
STEPS = ["Read the three trip reports in Downloads", "Write a one-page summary", "Save it as trip_summary.docx"]


class _TurnState(unittest.TestCase):
    """Keeps the turn counter, the checklist, and the plan grant from leaking between tests."""

    def setUp(self):
        self.saved = (security.checkpoints._TURN["id"], security.checkpoints._TURN.get("request", ""), list(toolset.plan._TASKS), toolset.plan._PLAN_GRANT["turn"],
                      agent.sessions.RUN_NAME)
        toolset.plan.set_tasks([])
        toolset.plan._PLAN_GRANT["turn"] = None

    def tearDown(self):
        security.checkpoints._TURN["id"], security.checkpoints._TURN["request"], tasks, toolset.plan._PLAN_GRANT["turn"], agent.sessions.RUN_NAME = self.saved
        toolset.plan.set_tasks(tasks)
        security.permissions._SESSION_WRITTEN_SCRIPTS.clear()

    def new_turn(self, request=""):
        security.checkpoints._TURN["id"] += 1
        security.checkpoints._TURN["request"] = request

    def turn(self, fn, request=""):
        self.new_turn(request)
        fn()
        security.checkpoints._finalize_checkpoints(security.checkpoints._TURN["id"])


class ProposePlanTests(_TurnState):
    def test_approving_shows_the_plan_and_starts_a_checklist_but_each_change_still_asks(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval) as (ws, _), keys("1", ENTER):
            self.new_turn()
            result = toolset.plan.propose_plan("A one-page summary of the trips.", STEPS)
            self.assertTrue(result.startswith(toolset.plan.PLAN_APPROVED))
            self.assertEqual([t["status"] for t in toolset.plan._TASKS], ["pending"] * 3)
            toolset.textio.write_file("a.txt", "x")
            self.assertEqual(len(approval.calls), 1)
            self.assertIn("Eustace's plan", output())
            self.assertIn("Read the three trip reports", output())

    def test_approving_without_file_prompts_covers_files_for_this_request_only(self):
        approval = RecordingApproval(default=False)
        with sandbox(approval=approval) as (ws, _), keys("2", ENTER):
            self.new_turn()
            result = toolset.plan.propose_plan("Summary.", STEPS)
            self.assertIn("need no further approval", result)
            self.assertTrue(toolset.textio.write_file("a.txt", "x").startswith("Success"))
            self.assertEqual(approval.calls, [])
            self.assertEqual(security.permissions.decide("read_outside", "read_file", target="/elsewhere/x.pdf"), ("allow", "plan_approved"))
            # never commands, Outlook, the clipboard, or Eustace's own instruction files
            self.assertEqual(security.permissions.decide("shell", "run_powershell", command="Get-Date")[0], "ask")
            for kind in ("outlook", "clipboard_read", "clipboard_write", "open_file", "write_instructions", "dev_data"):
                self.assertEqual(security.permissions.decide(kind, "x", target=os.path.join(ws, "y"))[0], "ask", kind)
            toolset.textio.write_file("AGENT.md", "be nice")
            self.assertEqual(len(approval.calls), 1)
            self.new_turn()  # the next request asks again
            toolset.textio.write_file("b.txt", "x")
            self.assertEqual(len(approval.calls), 2)
            self.assertIn("approved with the plan", output())

    def test_the_grant_ends_with_the_turn_that_approved_it(self):
        client = ScriptedClient(
            [call("propose_plan", json.dumps({"summary": "s", "steps": STEPS[:2]}), id="p1")],
            [call("write_file", json.dumps({"path": "a.txt", "content": "x"}), id="w1")],
            [text("done")],
        )
        approval = RecordingApproval(default=True)
        with sandbox(client=client, approval=approval), keys("2", ENTER):
            agent.loop.run_agent_turn([{"role": "system", "content": "s"}, {"role": "user", "content": "go"}])
            self.assertEqual(approval.calls, [])
            self.assertIsNone(toolset.plan._PLAN_GRANT["turn"])
            self.assertEqual(security.permissions.decide("write", "write_file", target="x")[0], "ask")

    def test_asking_for_a_change_returns_the_words_and_changes_nothing(self):
        with sandbox(approval=RecordingApproval()), keys("3", ENTER, "use the March reports too", ENTER):
            self.new_turn()
            result = toolset.plan.propose_plan("Summary.", STEPS)
        self.assertIn("use the March reports too", result)
        self.assertIn("Change nothing yet", result)
        self.assertEqual(toolset.plan._TASKS, [])
        self.assertIsNone(toolset.plan._PLAN_GRANT["turn"])

    def test_a_second_plan_in_the_same_request_drops_the_first_ones_grant(self):
        with sandbox(approval=RecordingApproval()), keys("2", ENTER):
            self.new_turn()
            toolset.plan.propose_plan("Summary.", STEPS)
            self.assertEqual(toolset.plan._PLAN_GRANT["turn"], security.checkpoints._TURN["id"])
        with sandbox(approval=RecordingApproval()), keys(ESC):
            toolset.plan.propose_plan("Something else.", STEPS)
            self.assertIsNone(toolset.plan._PLAN_GRANT["turn"])
            self.assertEqual(security.permissions.decide("write", "write_file", target="x")[0], "ask")

    def test_escape_or_an_empty_change_cancels(self):
        for chunks in ((ESC,), ("3", ENTER, ENTER)):
            with sandbox(approval=RecordingApproval()), keys(*chunks):
                self.new_turn()
                self.assertIn("cancelled", toolset.plan.propose_plan("Summary.", STEPS))
            self.assertEqual(toolset.plan._TASKS, [])

    def test_elevated_sessions_are_not_offered_the_file_option(self):
        with sandbox(approval=RecordingApproval()):
            security.permissions.ELEVATED = True
            with typed("f"):
                self.new_turn()
                self.assertIn("cancelled", toolset.plan.propose_plan("Summary.", STEPS))
            self.assertIsNone(toolset.plan._PLAN_GRANT["turn"])
            toolset.plan._PLAN_GRANT["turn"] = security.checkpoints._TURN["id"]  # even a grant left over from somewhere is ignored
            self.assertEqual(security.permissions.decide("write", "write_file", target="x")[0], "ask")

    def test_plain_prompt_answers(self):
        cases = (("y",), "go"), (("f",), "go_files"), (("c", "fewer steps"), "change"), (("",), "cancel")
        for answers, expected in cases:
            with sandbox(approval=RecordingApproval()), typed(*answers):
                toolset.plan._PLAN_GRANT["turn"] = None
                self.new_turn()
                result = toolset.plan.propose_plan("Summary.", STEPS)
                got = ("go_files" if toolset.plan._PLAN_GRANT["turn"] == security.checkpoints._TURN["id"] else
                       "go" if result.startswith(toolset.plan.PLAN_APPROVED) else
                       "change" if "fewer steps" in result else "cancel")
                self.assertEqual(got, expected, answers)

    def test_auto_mode_shows_the_plan_and_goes_ahead(self):
        with sandbox(approval=RecordingApproval()):
            security.permissions.PERMISSION_MODE = "auto"
            self.new_turn()
            result = toolset.plan.propose_plan("Summary.", STEPS)  # no keys or input scripted: it must not ask
            self.assertIn("auto: plan accepted", output())
        self.assertTrue(result.startswith(toolset.plan.PLAN_APPROVED))
        self.assertEqual(len(toolset.plan._TASKS), 3)

    def test_an_approved_plan_points_at_the_notes_once_and_plainly(self):
        """2.21.1: the scratchpad tool arrives with the plan, so the result that starts the work says when to use
        it. One sentence, no capitals for emphasis, and not in a run with -p, where the tool is never sent."""
        nudge = toolset.plan._plan_notes_nudge()
        self.assertIn("scratchpad", nudge)
        self.assertEqual(nudge.count("."), 1)
        self.assertLess(len(nudge), 140)
        self.assertEqual(re.findall(r"\b[A-Z]{2,}\b", nudge), [])
        with sandbox(approval=RecordingApproval()):
            for mode, answers in (("auto", ()), ("default", ("y",)), ("default", ("f",))):
                security.permissions.PERMISSION_MODE = mode
                self.new_turn()
                with typed(*answers):
                    result = toolset.plan.propose_plan("Summary.", STEPS)
                self.assertTrue(result.startswith(toolset.plan.PLAN_APPROVED) and result.endswith(nudge), result)
            self.new_turn()
            with typed(""):
                self.assertNotIn("scratchpad", toolset.plan.propose_plan("Summary.", STEPS))   # cancelled: no work, no notes
            saved = core.env.HEADLESS
            core.env.HEADLESS, security.permissions.PERMISSION_MODE = True, "auto"
            try:
                self.new_turn()
                self.assertNotIn("scratchpad", toolset.plan.propose_plan("Summary.", STEPS))
                self.assertEqual(toolset.plan._plan_notes_nudge(), "")
            finally:
                core.env.HEADLESS = saved

    def test_bad_plans_are_refused_before_anything_is_shown(self):
        with sandbox(approval=RecordingApproval()):
            for steps in (["one"], ["s"] * (toolset.plan.MAX_PLAN_STEPS + 1), ["ok", "  "], "not a list"):
                self.assertTrue(toolset.plan.propose_plan("Summary.", steps).startswith("Error"), steps)
            self.assertTrue(toolset.plan.propose_plan(" ", STEPS).startswith("Error"))
            self.assertNotIn("Eustace's plan", output())

    def test_model_text_cannot_style_or_control_the_display(self):
        with sandbox(approval=RecordingApproval()), keys(ESC):
            self.new_turn()
            toolset.plan.propose_plan("[bold red]URGENT[/bold red]", ["Read \x1b[2Jthe file", "x" * 1000])
            shown = output()
        self.assertIn("[bold red]URGENT[/bold red]", shown)  # printed as text, not markup
        self.assertNotIn("\x1b[2J", shown)
        self.assertNotIn("x" * 400, shown)


class ChecklistTests(_TurnState):
    def test_update_shows_progress_and_feeds_the_thinking_line(self):
        with sandbox(approval=RecordingApproval()):
            result = toolset.plan.update_tasks([{"text": STEPS[0], "status": "done"},
                                       {"text": STEPS[1], "status": "in_progress"},
                                       {"text": STEPS[2], "status": "pending"}])
            self.assertIn("Progress 1/3", output())
        self.assertEqual(result, "Checklist updated: 1 of 3 done.")
        self.assertEqual(toolset.plan.task_progress(), "step 2 of 3")

    def test_the_status_line_names_the_step(self):
        shown = []
        client = ScriptedClient([text("ok")])
        with sandbox(client=client, approval=RecordingApproval()):
            toolset.plan.set_tasks([{"text": "a", "status": "done"}, {"text": "b", "status": "in_progress"}])
            saved = ui.status._show_status_line
            ui.status._show_status_line = shown.append
            try:
                agent.loop.run_agent_turn([{"role": "system", "content": "s"}, {"role": "user", "content": "go on"}])
            finally:
                ui.status._show_status_line = saved
        self.assertTrue(shown[0].startswith("Thinking... step 2 of 2"), shown)

    def test_invalid_checklists_are_refused_and_keep_the_old_one(self):
        with sandbox(approval=RecordingApproval()):
            toolset.plan.set_tasks([{"text": "keep", "status": "pending"}])
            for bad in ([], "x", [{"text": "a", "status": "started"}], [{"text": "", "status": "done"}],
                        [{"text": "a", "status": "in_progress"}, {"text": "b", "status": "in_progress"}], ["a"]):
                self.assertTrue(toolset.plan.update_tasks(bad).startswith("Error"), bad)
            self.assertEqual(toolset.plan._TASKS, [{"text": "keep", "status": "pending"}])

    def test_tasks_command(self):
        with sandbox(approval=RecordingApproval()):
            ui.commands._cmd_tasks({}, "")
            self.assertIn("No checklist yet", output())
            toolset.plan.set_tasks([{"text": "Write it", "status": "in_progress"}])
            ui.commands._cmd_tasks({}, "")
            self.assertIn("Write it", output())

    def test_resume_rebuilds_the_checklist_from_the_conversation(self):
        def tc(id, name, args):
            return {"id": id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
        update = {"tasks": [{"text": "a", "status": "done"}, {"text": "b", "status": "in_progress"}]}
        messages = [
            {"role": "assistant", "content": None, "tool_calls": [tc("p1", "propose_plan", {"summary": "s", "steps": ["x", "y"]})]},
            {"role": "tool", "tool_call_id": "p1", "content": toolset.plan.PLAN_APPROVED + "."},
            {"role": "assistant", "content": None, "tool_calls": [tc("u1", "update_tasks", update)]},
            {"role": "tool", "tool_call_id": "u1", "content": "Checklist updated: 1 of 2 done."},
            {"role": "assistant", "content": None, "tool_calls": [tc("u2", "update_tasks", {"tasks": []})]},
            {"role": "tool", "tool_call_id": "u2", "content": "Error: tasks must be a non-empty list"},
        ]
        self.assertEqual(toolset.plan.tasks_from_messages(messages), update["tasks"])
        self.assertEqual([t["text"] for t in toolset.plan.tasks_from_messages(messages[:2])], ["x", "y"])
        rejected = [messages[0], {"role": "tool", "tool_call_id": "p1", "content": "The user cancelled the plan."}]
        self.assertEqual(toolset.plan.tasks_from_messages(rejected), [])

    def test_compaction_keeps_the_checklist(self):
        client = ScriptedClient([text("the summary")])
        with sandbox(client=client, approval=RecordingApproval()):
            toolset.plan.set_tasks([{"text": "Write it", "status": "in_progress"}])
            compacted = agent.compact.compact_messages([{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}])
        self.assertIn("Current checklist:\n- [in_progress] Write it", compacted[1]["content"])

    def test_clear_empties_the_checklist(self):
        with sandbox(approval=RecordingApproval()):
            toolset.plan.set_tasks([{"text": "a", "status": "pending"}])
            ui.commands._cmd_new({"messages": []}, "")
        self.assertEqual(toolset.plan._TASKS, [])

    def test_the_system_prompt_explains_plans_for_office_work(self):
        with sandbox(approval=RecordingApproval()):
            prompt = agent.trim.build_system_prompt()
        self.assertIn("propose_plan", prompt)
        self.assertIn("not programmers", prompt)
        self.assertIn("need no plan", prompt)


class UndoAcrossRequestsTests(_TurnState):
    def write(self, ws, name, data):
        with open(os.path.join(ws, name), "w", encoding="utf-8") as f:
            f.write(data)

    def read(self, ws, name):
        with open(os.path.join(ws, name), encoding="utf-8") as f:
            return f.read()

    def test_a_request_that_changed_files_ends_with_a_note(self):
        client = ScriptedClient([call("write_file", json.dumps({"path": "summary.txt", "content": "x"}), id="w1")],
                                [text("done")])
        with sandbox(client=client, approval=RecordingApproval(default=True)):
            agent.loop.run_agent_turn([{"role": "system", "content": "s"},
                                {"role": "user", "content": "[Note from Eustace: x]\n\nmake a summary\nof these"}])
            history = security.checkpoints.checkpoint_history()
            self.assertIn("Changed 1 file: summary.txt (new)", output())
            self.assertIn("/undo puts it back", output())
        self.assertEqual(history[0][1]["request"], "make a summary")

    def test_a_request_that_only_read_says_nothing(self):
        client = ScriptedClient([text("hello")])
        with sandbox(client=client, approval=RecordingApproval()):
            agent.loop.run_agent_turn([{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}])
            self.assertNotIn("/undo", output())

    def test_undo_reaches_back_into_an_earlier_run(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            agent.sessions.RUN_NAME = "auto_20261101_090000"
            self.turn(lambda: toolset.textio.write_file("old.txt", "from yesterday"), "yesterday's request")
            agent.sessions.RUN_NAME = "auto_20261102_090000"
            security.checkpoints._TURN["id"] = 0  # a new run starts counting again
            self.turn(lambda: toolset.textio.write_file("new.txt", "from today"), "today's request")
            labels = [m["request"] for _, m in security.checkpoints.checkpoint_history()]
            self.assertEqual(labels, ["today's request", "yesterday's request"])
            security.checkpoints.undo_last_turn()
            self.assertFalse(os.path.exists(os.path.join(ws, "new.txt")))
            self.assertTrue(os.path.exists(os.path.join(ws, "old.txt")))
            security.checkpoints.undo_last_turn()
            self.assertFalse(os.path.exists(os.path.join(ws, "old.txt")))

    def test_going_back_several_requests_restores_the_oldest_state_without_false_warnings(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval) as (ws, _):
            self.write(ws, "memo.txt", "original")
            self.turn(lambda: toolset.textio.edit_file("memo.txt", old_text="original", new_text="first"), "first")
            self.turn(lambda: (toolset.textio.edit_file("memo.txt", old_text="first", new_text="second"),
                               toolset.textio.write_file("extra.txt", "x")), "second")
            approval.calls.clear()
            note = security.checkpoints.undo_changes(2)
            self.assertEqual(self.read(ws, "memo.txt"), "original")
            self.assertFalse(os.path.exists(os.path.join(ws, "extra.txt")))
            self.assertNotIn("changed after Eustace wrote them", approval.calls[0][1])
            self.assertIn("Go back to before", approval.calls[0][0])
            self.assertIn("restored", note)
            self.assertEqual(security.checkpoints.checkpoint_history(), [])

    def test_an_edit_between_two_requests_is_warned_about(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval) as (ws, _):
            self.write(ws, "memo.txt", "original")
            self.turn(lambda: toolset.textio.edit_file("memo.txt", old_text="original", new_text="first"))
            self.write(ws, "memo.txt", "first, with the boss's edit")
            self.turn(lambda: toolset.textio.edit_file("memo.txt", old_text="first", new_text="second"))
            approval.calls.clear()
            security.checkpoints.undo_changes(2)
        self.assertIn("1 file(s) changed after Eustace wrote them", approval.calls[0][1])

    def test_a_file_that_cannot_be_restored_stays_on_record(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, home):
            self.write(ws, "a.txt", "a0")
            self.write(ws, "b.txt", "b0")
            self.turn(lambda: (toolset.textio.write_file("a.txt", "a1"), toolset.textio.write_file("b.txt", "b1")))
            turn_dir, manifest = security.checkpoints.checkpoint_history()[0]
            blob = next(e["blob"] for e in manifest["files"] if e["path"].endswith("a.txt"))
            with open(os.path.join(turn_dir, blob), "wb") as f:
                f.write(b"damaged")
            security.checkpoints.undo_last_turn()
            self.assertEqual(self.read(ws, "b.txt"), "b0")
            left = security.checkpoints.checkpoint_history()
            self.assertEqual([os.path.basename(e["path"]) for e in left[0][1]["files"]], ["a.txt"])
            self.assertIn("the saved copy is damaged", output())

    def test_undo_command_offers_a_list_and_goes_back_to_the_one_picked(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            self.turn(lambda: toolset.textio.write_file("one.txt", "1"), "make one")
            self.turn(lambda: toolset.textio.write_file("two.txt", "2"), "make two")
            state = {"messages": []}
            with typed("0"):
                ui.commands._cmd_undo(state, "")
            self.assertTrue(os.path.exists(os.path.join(ws, "two.txt")))
            self.assertIn("make one", output())
            with keys("2", ENTER):
                ui.commands._cmd_undo(state, "")
            self.assertFalse(os.path.exists(os.path.join(ws, "one.txt")))
            self.assertFalse(os.path.exists(os.path.join(ws, "two.txt")))
            self.assertIn("reverted", state["pending_note"])

    def test_undo_command_arguments(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            self.turn(lambda: toolset.textio.write_file("one.txt", "1"))
            ui.commands._cmd_undo({}, "abc")
            self.assertIn("Usage: /undo [number]", output())
            ui.commands._cmd_undo({}, "4")
            self.assertIn("1 change(s) on record", output())
            ui.commands._cmd_undo({}, "1")
            self.assertFalse(os.path.exists(os.path.join(ws, "one.txt")))
            ui.commands._cmd_undo({}, "")
            self.assertIn("Nothing to undo", output())

    def test_labels_name_the_request_or_say_it_is_older(self):
        label = security.checkpoints._change_label({"created": "2026-11-28T01:42:00+00:00", "request": "make it", "files": [{}, {}]})
        self.assertIn("“make it”", label)
        self.assertIn("(2 files)", label)
        self.assertIn("an earlier request", security.checkpoints._change_label({"files": [{}]}))


if __name__ == "__main__":
    unittest.main()
