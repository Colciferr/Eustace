"""/undo takes back requests (2.17.0): the files they changed are put back and the conversation is rewound to before
them, so Eustace no longer remembers what was undone. /fork carries on in a copy of the conversation."""
import json
import os
import unittest

from _harness import ScriptedClient, RecordingApproval, sandbox, text, call, typed, output, keys
from eustace import agent, security, toolset, ui

ENTER = "\r"


def write(path, content):
    return call("write_file", json.dumps({"path": path, "content": content}), id=f"w-{path}")


class Base(unittest.TestCase):
    def setUp(self):
        saved = (security.checkpoints._TURN["id"], security.checkpoints._TURN.get("request", ""), agent.sessions.AUTOSAVE_NAME, agent.sessions.RUN_NAME, dict(agent.sessions._CARRIED))
        self.addCleanup(self.restore, saved)

    @staticmethod
    def restore(saved):
        security.checkpoints._TURN["id"], security.checkpoints._TURN["request"], agent.sessions.AUTOSAVE_NAME, agent.sessions.RUN_NAME, carried = saved
        agent.sessions._CARRIED.clear()
        agent.sessions._CARRIED.update(carried)
        toolset.plan.set_tasks([])
        security.permissions._SESSION_WRITTEN_SCRIPTS.clear()

    @staticmethod
    def state():
        agent.sessions.start_conversation_file()
        return {"messages": [{"role": "system", "content": "s"}]}

    @staticmethod
    def asked(state):
        return [agent.sessions._typed_request(m) for m in state["messages"] if m.get("role") == "user"]

    @staticmethod
    def sessions():
        return {s["name"]: s for s in agent.sessions.list_saved_sessions()}


class RewindTests(Base):
    def test_the_last_request_is_taken_back_with_its_files_and_put_back_in_the_box(self):
        client = ScriptedClient([text("Hello.")], [write("memo.txt", "v1")], [text("Saved.")])
        with sandbox(client=client, approval=RecordingApproval(default=True)) as (ws, _):
            state = self.state()
            ui.startscreen._submit(state, "hi")
            ui.startscreen._submit(state, "write the memo")
            self.assertTrue(os.path.exists(os.path.join(ws, "memo.txt")))
            before = agent.sessions.AUTOSAVE_NAME
            ui.commands._cmd_undo(state, "1")
            self.assertFalse(os.path.exists(os.path.join(ws, "memo.txt")))
            self.assertEqual(self.asked(state), ["hi"])
            self.assertEqual(state["messages"][-1], {"role": "assistant", "content": "Hello."})
            self.assertEqual(state["prefill"], "write the memo")
            self.assertNotIn("pending_note", state)                    # nothing to tell the model: it never happened
            self.assertIn("Took back your last request", output())
            # the conversation as it was keeps its file; the rewound one carries on in another, under the same title
            self.assertNotEqual(agent.sessions.AUTOSAVE_NAME, before)
            self.assertEqual(self.sessions()[before]["turn_count"], 2)
            agent.sessions.save_session(state["messages"], quiet=True)
            self.assertEqual(self.sessions()[agent.sessions.AUTOSAVE_NAME]["title"], "hi")
            self.assertEqual(security.checkpoints.checkpoint_history(), [])

    def test_a_request_that_changed_no_files_is_taken_back_without_a_question(self):
        approval = RecordingApproval()
        with sandbox(client=ScriptedClient([text("Four.")]), approval=approval):
            state = self.state()
            ui.startscreen._submit(state, "what is 2 + 2?")
            with typed():                                              # one thing to take back: no list, no question
                ui.commands._cmd_undo(state, "")
            self.assertEqual(approval.calls, [])
            self.assertEqual(state["messages"], [{"role": "system", "content": "s"}])
            self.assertEqual(state["prefill"], "what is 2 + 2?")
            self.assertIn("/resume goes back to", output())                      # an empty conversation shows its opening again

    def test_going_back_several_requests_puts_back_every_file_they_changed(self):
        client = ScriptedClient([write("a.txt", "1")], [text("a")], [text("chat")], [write("b.txt", "2")], [text("b")])
        approval = RecordingApproval(default=True)
        with sandbox(client=client, approval=approval) as (ws, _):
            state = self.state()
            for request in ("make a", "just chatting", "make b"):
                ui.startscreen._submit(state, request)
            approval.calls.clear()
            with keys("3", ENTER):
                ui.commands._cmd_undo(state, "")
            self.assertEqual(len(approval.calls), 1)                   # one confirmation for all of it
            self.assertIn("Go back to before", approval.calls[0][0])
            self.assertFalse(os.path.exists(os.path.join(ws, "a.txt")))
            self.assertFalse(os.path.exists(os.path.join(ws, "b.txt")))
            self.assertEqual(self.asked(state), [])
            self.assertEqual(state["prefill"], "make a")
            self.assertIn("your last 3 requests", output())

    def test_the_list_names_each_request_and_what_it_changed(self):
        client = ScriptedClient([write("a.txt", "1")], [text("a")], [text("chat")])
        with sandbox(client=client, approval=RecordingApproval(default=True)):
            state = self.state()
            ui.startscreen._submit(state, "make a")
            ui.startscreen._submit(state, "just chatting")
            with typed("0"):
                ui.commands._cmd_undo(state, "")
            out = output()
            self.assertIn("1. “just chatting”  (no files changed)", out)
            self.assertIn("2. “make a”  (1 file)", out)
            self.assertIn("Undo cancelled", out)
            self.assertEqual(self.asked(state), ["make a", "just chatting"])

    def test_saying_no_to_the_files_leaves_the_conversation_alone(self):
        client = ScriptedClient([write("a.txt", "1")], [text("a")])
        approval = RecordingApproval(default=True)
        with sandbox(client=client, approval=approval) as (ws, _):
            state = self.state()
            ui.startscreen._submit(state, "make a")
            name = agent.sessions.AUTOSAVE_NAME
            approval.default = False
            ui.commands._cmd_undo(state, "1")
            self.assertTrue(os.path.exists(os.path.join(ws, "a.txt")))
            self.assertEqual(self.asked(state), ["make a"])
            self.assertNotIn("prefill", state)
            self.assertEqual(agent.sessions.AUTOSAVE_NAME, name)
            self.assertIn("Undo cancelled", output())

    def test_changes_from_another_conversation_only_put_files_back(self):
        client = ScriptedClient([write("old.txt", "1")], [text("old")], [text("Hello.")])
        with sandbox(client=client, approval=RecordingApproval(default=True)) as (ws, _):
            earlier = self.state()
            ui.startscreen._submit(earlier, "make old")
            state = self.state()                                       # a new conversation, as /new starts
            ui.startscreen._submit(state, "hi")
            with typed("0"):
                ui.commands._cmd_undo(state, "")
            self.assertIn("2. ", output())
            self.assertIn("“make old”  (1 file)  · another conversation", output())
            ui.commands._cmd_undo(state, "2")
            self.assertFalse(os.path.exists(os.path.join(ws, "old.txt")))
            self.assertEqual(self.asked(state), ["hi"])                # this conversation is not rewound
            self.assertIn("reverted", state["pending_note"])           # and the model is told about the files

    def test_a_resumed_conversation_can_still_be_rewound_with_its_files(self):
        client = ScriptedClient([write("a.txt", "1")], [text("a")])
        with sandbox(client=client, approval=RecordingApproval(default=True)) as (ws, _):
            state = self.state()
            ui.startscreen._submit(state, "make a")
            saved = agent.sessions.AUTOSAVE_NAME
            agent.sessions.RUN_NAME, security.checkpoints._TURN["id"] = "auto_20991231_235959", 0   # Eustace was closed and started again
            agent.sessions.start_conversation_file()
            resumed = {"messages": agent.sessions.load_session(saved)}
            self.assertIn("turn", resumed["messages"][1][agent.cost.MARK])     # the link to the files is saved with it
            ui.commands._cmd_undo(resumed, "1")
            self.assertFalse(os.path.exists(os.path.join(ws, "a.txt")))
            self.assertEqual(self.asked(resumed), [])

    def test_a_turn_name_from_a_saved_file_cannot_point_outside_the_checkpoints(self):
        with sandbox():
            for key in ("../../elsewhere/turn_00001", "auto_20260101_000000/../../x", "C:/x/turn_00001", 7, None):
                points = ui.commands._undo_points([{"role": "user", "content": "do it", agent.cost.MARK: {"turn": key}}])
                self.assertEqual([(p["turn_dir"], p["manifest"]) for p in points], [(None, None)], key)
            self.assertEqual(ui.commands._undo_points([{"role": "user", "content": "x", agent.cost.MARK: "not a dict"}])[0]["turn_dir"], None)

    def test_marks_stay_with_the_conversation_and_never_reach_the_service(self):
        client = ScriptedClient([text("one")], [text("two")])
        with sandbox(client=client, approval=RecordingApproval()):
            state = self.state()
            ui.startscreen._submit(state, "first")
            ui.startscreen._submit(state, "second")
            self.assertRegex(state["messages"][1][agent.cost.MARK]["turn"], r"^auto_\d{8}_\d{6}/turn_\d{5}$")
            for request in client.requests:
                self.assertFalse([m for m in request["messages"] if agent.cost.MARK in m])
            self.assertEqual(client.requests[1]["messages"][1], {"role": "user", "content": "first"})

    def test_what_a_summary_replaced_cannot_be_gone_back_to_and_typed_mid_request_is_not_a_request(self):
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": f"{agent.sessions.COMPACTED_MARK} Summary of our conversation so far:\n\nstuff"},
                    {"role": "assistant", "content": agent.sessions.COMPACTED_REPLY},
                    {"role": "user", "content": "the request"},
                    {"role": "user", "content": agent.loop.STEERING_NOTE + "and make it short", agent.cost.MARK: {"steer": True}},
                    {"role": "assistant", "content": "done"}]
        with sandbox():
            self.assertEqual([(p["index"], p["request"]) for p in ui.commands._undo_points(messages)], [(3, "the request")])
            state = {"messages": messages}
            agent.sessions.start_conversation_file(title="The original title")
            ui.commands._cmd_undo(state, "")
            self.assertEqual(len(state["messages"]), 3)                # the summary stays
            self.assertEqual(agent.sessions._CARRIED["title"], "The original title")

    def test_usage_and_out_of_range(self):
        with sandbox(client=ScriptedClient([text("ok")]), approval=RecordingApproval()):
            state = self.state()
            ui.commands._cmd_undo(state, "")
            self.assertIn("Nothing to undo", output())
            ui.startscreen._submit(state, "hi")
            ui.commands._cmd_undo(state, "x")
            self.assertIn("Usage: /undo [number]", output())
            ui.commands._cmd_undo(state, "5")
            self.assertIn("There are 1 change(s) on record", output())
            ui.commands._cmd_undo(state, "0")
            self.assertEqual(self.asked(state), ["hi"])


class ForkTests(Base):
    def test_fork_carries_on_in_a_copy_and_resume_goes_back_to_the_fork_point(self):
        client = ScriptedClient([text("Hello.")], [text("An aside.")])
        with sandbox(client=client, approval=RecordingApproval()):
            state = self.state()
            ui.startscreen._submit(state, "the main line")
            main = agent.sessions.AUTOSAVE_NAME
            ui.commands._cmd_fork(state, "")
            self.assertNotEqual(agent.sessions.AUTOSAVE_NAME, main)
            self.assertIn("Forked", output())
            ui.startscreen._submit(state, "a side question")
            saved = self.sessions()
            self.assertEqual((saved[main]["title"], saved[main]["turn_count"]), ("the main line", 1))
            self.assertEqual((saved[agent.sessions.AUTOSAVE_NAME]["title"], saved[agent.sessions.AUTOSAVE_NAME]["turn_count"]),
                             ("the main line (fork)", 2))
            ui.commands._cmd_fork(state, "")                                    # a fork of a fork is still one "(fork)"
            self.assertEqual(agent.sessions._CARRIED["title"], "the main line (fork)")
            ui.commands._cmd_resume(state, main)
            self.assertEqual(self.asked(state), ["the main line"])

    def test_an_empty_conversation_has_nothing_to_fork(self):
        with sandbox():
            state = self.state()
            name = agent.sessions.AUTOSAVE_NAME
            ui.commands._cmd_fork(state, "")
            self.assertIn("Nothing to fork yet", output())
            self.assertEqual(agent.sessions.AUTOSAVE_NAME, name)


if __name__ == "__main__":
    unittest.main()
