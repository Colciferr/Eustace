"""/undo takes back requests (2.17.0): the files they changed are put back and the conversation is rewound to before
them, so Eustace no longer remembers what was undone. /fork carries on in a copy of the conversation."""
import json
import os
import unittest

from _harness import cli, ScriptedClient, RecordingApproval, sandbox, text, call, typed, output, keys

ENTER = "\r"


def write(path, content):
    return call("write_file", json.dumps({"path": path, "content": content}), id=f"w-{path}")


class Base(unittest.TestCase):
    def setUp(self):
        saved = (cli._TURN["id"], cli._TURN.get("request", ""), cli.AUTOSAVE_NAME, cli.RUN_NAME, dict(cli._CARRIED))
        self.addCleanup(self.restore, saved)

    @staticmethod
    def restore(saved):
        cli._TURN["id"], cli._TURN["request"], cli.AUTOSAVE_NAME, cli.RUN_NAME, carried = saved
        cli._CARRIED.clear()
        cli._CARRIED.update(carried)
        cli.set_tasks([])
        cli._SESSION_WRITTEN_SCRIPTS.clear()

    @staticmethod
    def state():
        cli.start_conversation_file()
        return {"messages": [{"role": "system", "content": "s"}]}

    @staticmethod
    def asked(state):
        return [cli._typed_request(m) for m in state["messages"] if m.get("role") == "user"]

    @staticmethod
    def sessions():
        return {s["name"]: s for s in cli.list_saved_sessions()}


class RewindTests(Base):
    def test_the_last_request_is_taken_back_with_its_files_and_put_back_in_the_box(self):
        client = ScriptedClient([text("Hello.")], [write("memo.txt", "v1")], [text("Saved.")])
        with sandbox(client=client, approval=RecordingApproval(default=True)) as (ws, _):
            state = self.state()
            cli._submit(state, "hi")
            cli._submit(state, "write the memo")
            self.assertTrue(os.path.exists(os.path.join(ws, "memo.txt")))
            before = cli.AUTOSAVE_NAME
            cli._cmd_undo(state, "1")
            self.assertFalse(os.path.exists(os.path.join(ws, "memo.txt")))
            self.assertEqual(self.asked(state), ["hi"])
            self.assertEqual(state["messages"][-1], {"role": "assistant", "content": "Hello."})
            self.assertEqual(state["prefill"], "write the memo")
            self.assertNotIn("pending_note", state)                    # nothing to tell the model: it never happened
            self.assertIn("Took back your last request", output())
            # the conversation as it was keeps its file; the rewound one carries on in another, under the same title
            self.assertNotEqual(cli.AUTOSAVE_NAME, before)
            self.assertEqual(self.sessions()[before]["turn_count"], 2)
            cli.save_session(state["messages"], quiet=True)
            self.assertEqual(self.sessions()[cli.AUTOSAVE_NAME]["title"], "hi")
            self.assertEqual(cli.checkpoint_history(), [])

    def test_a_request_that_changed_no_files_is_taken_back_without_a_question(self):
        approval = RecordingApproval()
        with sandbox(client=ScriptedClient([text("Four.")]), approval=approval):
            state = self.state()
            cli._submit(state, "what is 2 + 2?")
            with typed():                                              # one thing to take back: no list, no question
                cli._cmd_undo(state, "")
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
                cli._submit(state, request)
            approval.calls.clear()
            with keys("3", ENTER):
                cli._cmd_undo(state, "")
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
            cli._submit(state, "make a")
            cli._submit(state, "just chatting")
            with typed("0"):
                cli._cmd_undo(state, "")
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
            cli._submit(state, "make a")
            name = cli.AUTOSAVE_NAME
            approval.default = False
            cli._cmd_undo(state, "1")
            self.assertTrue(os.path.exists(os.path.join(ws, "a.txt")))
            self.assertEqual(self.asked(state), ["make a"])
            self.assertNotIn("prefill", state)
            self.assertEqual(cli.AUTOSAVE_NAME, name)
            self.assertIn("Undo cancelled", output())

    def test_changes_from_another_conversation_only_put_files_back(self):
        client = ScriptedClient([write("old.txt", "1")], [text("old")], [text("Hello.")])
        with sandbox(client=client, approval=RecordingApproval(default=True)) as (ws, _):
            earlier = self.state()
            cli._submit(earlier, "make old")
            state = self.state()                                       # a new conversation, as /new starts
            cli._submit(state, "hi")
            with typed("0"):
                cli._cmd_undo(state, "")
            self.assertIn("2. ", output())
            self.assertIn("“make old”  (1 file)  · another conversation", output())
            cli._cmd_undo(state, "2")
            self.assertFalse(os.path.exists(os.path.join(ws, "old.txt")))
            self.assertEqual(self.asked(state), ["hi"])                # this conversation is not rewound
            self.assertIn("reverted", state["pending_note"])           # and the model is told about the files

    def test_a_resumed_conversation_can_still_be_rewound_with_its_files(self):
        client = ScriptedClient([write("a.txt", "1")], [text("a")])
        with sandbox(client=client, approval=RecordingApproval(default=True)) as (ws, _):
            state = self.state()
            cli._submit(state, "make a")
            saved = cli.AUTOSAVE_NAME
            cli.RUN_NAME, cli._TURN["id"] = "auto_20991231_235959", 0   # Eustace was closed and started again
            cli.start_conversation_file()
            resumed = {"messages": cli.load_session(saved)}
            self.assertIn("turn", resumed["messages"][1][cli.MARK])     # the link to the files is saved with it
            cli._cmd_undo(resumed, "1")
            self.assertFalse(os.path.exists(os.path.join(ws, "a.txt")))
            self.assertEqual(self.asked(resumed), [])

    def test_a_turn_name_from_a_saved_file_cannot_point_outside_the_checkpoints(self):
        with sandbox():
            for key in ("../../elsewhere/turn_00001", "auto_20260101_000000/../../x", "C:/x/turn_00001", 7, None):
                points = cli._undo_points([{"role": "user", "content": "do it", cli.MARK: {"turn": key}}])
                self.assertEqual([(p["turn_dir"], p["manifest"]) for p in points], [(None, None)], key)
            self.assertEqual(cli._undo_points([{"role": "user", "content": "x", cli.MARK: "not a dict"}])[0]["turn_dir"], None)

    def test_marks_stay_with_the_conversation_and_never_reach_the_service(self):
        client = ScriptedClient([text("one")], [text("two")])
        with sandbox(client=client, approval=RecordingApproval()):
            state = self.state()
            cli._submit(state, "first")
            cli._submit(state, "second")
            self.assertRegex(state["messages"][1][cli.MARK]["turn"], r"^auto_\d{8}_\d{6}/turn_\d{5}$")
            for request in client.requests:
                self.assertFalse([m for m in request["messages"] if cli.MARK in m])
            self.assertEqual(client.requests[1]["messages"][1], {"role": "user", "content": "first"})

    def test_what_a_summary_replaced_cannot_be_gone_back_to_and_typed_mid_request_is_not_a_request(self):
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": f"{cli.COMPACTED_MARK} Summary of our conversation so far:\n\nstuff"},
                    {"role": "assistant", "content": cli.COMPACTED_REPLY},
                    {"role": "user", "content": "the request"},
                    {"role": "user", "content": cli.STEERING_NOTE + "and make it short", cli.MARK: {"steer": True}},
                    {"role": "assistant", "content": "done"}]
        with sandbox():
            self.assertEqual([(p["index"], p["request"]) for p in cli._undo_points(messages)], [(3, "the request")])
            state = {"messages": messages}
            cli.start_conversation_file(title="The original title")
            cli._cmd_undo(state, "")
            self.assertEqual(len(state["messages"]), 3)                # the summary stays
            self.assertEqual(cli._CARRIED["title"], "The original title")

    def test_usage_and_out_of_range(self):
        with sandbox(client=ScriptedClient([text("ok")]), approval=RecordingApproval()):
            state = self.state()
            cli._cmd_undo(state, "")
            self.assertIn("Nothing to undo", output())
            cli._submit(state, "hi")
            cli._cmd_undo(state, "x")
            self.assertIn("Usage: /undo [number]", output())
            cli._cmd_undo(state, "5")
            self.assertIn("There are 1 change(s) on record", output())
            cli._cmd_undo(state, "0")
            self.assertEqual(self.asked(state), ["hi"])


class ForkTests(Base):
    def test_fork_carries_on_in_a_copy_and_resume_goes_back_to_the_fork_point(self):
        client = ScriptedClient([text("Hello.")], [text("An aside.")])
        with sandbox(client=client, approval=RecordingApproval()):
            state = self.state()
            cli._submit(state, "the main line")
            main = cli.AUTOSAVE_NAME
            cli._cmd_fork(state, "")
            self.assertNotEqual(cli.AUTOSAVE_NAME, main)
            self.assertIn("Forked", output())
            cli._submit(state, "a side question")
            saved = self.sessions()
            self.assertEqual((saved[main]["title"], saved[main]["turn_count"]), ("the main line", 1))
            self.assertEqual((saved[cli.AUTOSAVE_NAME]["title"], saved[cli.AUTOSAVE_NAME]["turn_count"]),
                             ("the main line (fork)", 2))
            cli._cmd_fork(state, "")                                    # a fork of a fork is still one "(fork)"
            self.assertEqual(cli._CARRIED["title"], "the main line (fork)")
            cli._cmd_resume(state, main)
            self.assertEqual(self.asked(state), ["the main line"])

    def test_an_empty_conversation_has_nothing_to_fork(self):
        with sandbox():
            state = self.state()
            name = cli.AUTOSAVE_NAME
            cli._cmd_fork(state, "")
            self.assertIn("Nothing to fork yet", output())
            self.assertEqual(cli.AUTOSAVE_NAME, name)


if __name__ == "__main__":
    unittest.main()
