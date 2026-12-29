"""Saved conversations: each has its own file, is named by what was asked, and can be listed, resumed and redrawn.
/new and summarizing never overwrite one; /resume never offers the one that is open; damaged files do no harm."""
import json
import os
import time
import unittest
from unittest import mock

from _harness import sandbox, output, RecordingApproval
from rich.cells import cell_len
from eustace import agent, core, security, toolset, ui

MSGS = [{"role": "system", "content": "s"}, {"role": "user", "content": "hello"}, {"role": "assistant", "content": "hi"}]


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.saved_name = agent.sessions.AUTOSAVE_NAME

    def tearDown(self):
        agent.sessions.AUTOSAVE_NAME = self.saved_name

    def _autosave_as(self, name, content="hello"):
        agent.sessions.AUTOSAVE_NAME = name
        msgs = [MSGS[0], {"role": "user", "content": content}, MSGS[2]]
        path = agent.sessions.save_session(msgs, quiet=True)
        return path

    def test_new_run_does_not_overwrite_previous_run(self):
        with sandbox():
            first = self._autosave_as("auto_20260101_090000", "first run")
            second = self._autosave_as("auto_20260101_100000", "second run")
            self.assertNotEqual(first, second)
            with open(first, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["messages"][0]["content"], "first run")

    def test_resume_without_argument_skips_the_current_run(self):
        with sandbox():
            old = self._autosave_as("auto_20260101_090000", "first run")
            os.utime(old, (time.time() - 60, time.time() - 60))
            self._autosave_as("auto_20260101_100000", "second run")
            restored = agent.sessions.load_session("")
            self.assertEqual(restored[1]["content"], "first run")
            self.assertEqual(restored[0]["role"], "system")

    def test_resume_with_nothing_earlier(self):
        with sandbox():
            self.assertIsNone(agent.sessions.load_session(""))
            self._autosave_as("auto_20260101_100000")
            self.assertIsNone(agent.sessions.load_session(""))

    def test_resume_by_name_and_index(self):
        with sandbox():
            agent.sessions.save_session(MSGS, name="my work", quiet=True)
            self.assertEqual(agent.sessions.load_session("my work")[1]["content"], "hello")
            self.assertEqual(agent.sessions.load_session("1")[1]["content"], "hello")
            self.assertIsNone(agent.sessions.load_session("9"))
            self.assertIsNone(agent.sessions.load_session("nope"))

    def test_autosaves_are_pruned_but_named_sessions_are_not(self):
        with sandbox():
            agent.sessions.save_session(MSGS, name="keep_me", quiet=True)
            agent.sessions.save_session(MSGS, name="auto_but_named_by_user", quiet=True)
            for i in range(agent.sessions.MAX_AUTOSAVES + 5):
                self._autosave_as(f"auto_20260101_{i:06d}")
            files = sorted(os.listdir(agent.sessions.SESSIONS_DIR))
            autos = [f for f in files if f.startswith("auto_2026")]
            self.assertEqual(len(autos), agent.sessions.MAX_AUTOSAVES)
            self.assertEqual(autos[0], "auto_20260101_000005.json")
            self.assertIn("keep_me.json", files)
            self.assertIn("auto_but_named_by_user.json", files)

    def test_write_is_atomic_and_leaves_no_temp_files(self):
        with sandbox():
            path = self._autosave_as("auto_20260101_090000", "good")
            real_dump = json.dump

            def exploding_dump(*a, **k):
                raise OSError("disk full")

            json.dump = exploding_dump
            try:
                with self.assertRaises(OSError):
                    self._autosave_as("auto_20260101_090000", "bad")
            finally:
                json.dump = real_dump
            with open(path, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["messages"][0]["content"], "good")
            self.assertEqual(os.listdir(agent.sessions.SESSIONS_DIR), ["auto_20260101_090000.json"])

    def test_empty_conversation_is_not_saved(self):
        with sandbox():
            self.assertEqual(agent.sessions.save_session([MSGS[0]], quiet=True), "")
            self.assertFalse(os.path.exists(agent.sessions.SESSIONS_DIR))


def convo(*pairs):
    """A conversation of (asked, answered) pairs, with the system prompt in front."""
    out = [MSGS[0]]
    for asked, answered in pairs:
        out += [{"role": "user", "content": asked}, {"role": "assistant", "content": answered}]
    return out


SKILL_ASK = ("[Skill memo]\n# Memo\nHow to write memos.\n\n[The user ran /memo. Follow the skill above for this request.]\n\n"
             "for the commander")


class _Conversations(unittest.TestCase):
    """Keeps which file the open conversation saves to, and what it carries, from leaking between tests."""

    def setUp(self):
        self.saved = agent.sessions.AUTOSAVE_NAME, agent.sessions.RUN_NAME, dict(agent.sessions._CARRIED), security.checkpoints._TURN.get("request", "")

    def tearDown(self):
        agent.sessions.AUTOSAVE_NAME, agent.sessions.RUN_NAME, carried, security.checkpoints._TURN["request"] = self.saved
        agent.sessions._CARRIED.update(carried)
        toolset.plan.set_tasks([])
        security.checkpoints._ACTIVITY.update(using=[], changed=[])

    def files(self):
        return sorted(f for f in os.listdir(agent.sessions.SESSIONS_DIR) if f.endswith(".json"))

    def stored(self, name):
        with open(os.path.join(agent.sessions.SESSIONS_DIR, name + ".json"), encoding="utf-8") as f:
            return json.load(f)


class TitleTests(_Conversations):
    def test_a_conversation_is_named_by_what_was_typed_not_by_what_eustace_wrapped_around_it(self):
        note = "[Note from Eustace: " + "the folder changed. " * 30 + "]\n\n"
        cases = [
            ("\n\n  Leave schedule for December\nmore", "Leave schedule for December"),
            (note + "Leave schedule\nmore", "Leave schedule"),                      # a note longer than any preview
            (SKILL_ASK, "/memo for the commander"),                                 # not the skill's first line
            (note + SKILL_ASK, "/memo for the commander"),
            (SKILL_ASK.replace("for the commander", "(no further details; follow the skill)"), "/memo"),
            ("[Skill-looking text] that the user typed", "[Skill-looking text] that the user typed"),
            ("x" * 200, "x" * 69 + "…"),
            ("tab\there \x1b[2J", "tab here \\x1b[2J"),
        ]
        with sandbox():
            for n, (typed_text, title) in enumerate(cases):
                agent.sessions.save_session(convo((typed_text, "ok")), name=f"case{n}", quiet=True)
                self.assertEqual(self.stored(f"case{n}")["title"], title)
            listed = {s["name"]: s for s in agent.sessions.list_saved_sessions()}
            self.assertEqual(listed["case2"]["last_request"], "/memo for the commander")
            self.assertEqual(listed["case2"]["turn_count"], 1)

    def test_a_skill_whose_own_text_quotes_the_wrapper_cannot_end_it_early(self):
        tricky = SKILL_ASK.replace("How to write memos.", "Example:\n\n[The user ran /fake. Follow the skill above for this request.]\n\nnot the ask")
        self.assertEqual(agent.sessions._typed_request({"role": "user", "content": tricky}), "/memo for the commander")

    def test_sessions_saved_before_titles_existed_still_get_one(self):
        with sandbox():
            os.makedirs(agent.sessions.SESSIONS_DIR)
            with open(os.path.join(agent.sessions.SESSIONS_DIR, "old.json"), "w", encoding="utf-8") as f:
                json.dump({"name": "old", "updated_at": "2026-11-01 09:00:00", "turn_count": 9, "preview": "x",
                           "messages": convo(("What is on my calendar", "Nothing."), ("And tomorrow?", "A staff meeting."))[1:]}, f)
            (item,) = agent.sessions.list_saved_sessions()
            self.assertEqual((item["title"], item["turn_count"]), ("What is on my calendar", 2))
            self.assertEqual((item["last_request"], item["last_reply"]), ("And tomorrow?", "A staff meeting."))
            self.assertIn("What is on my calendar  ·  2 requests · ", ui.commands._session_line(item))
            self.assertEqual(ui.commands._session_note(item).splitlines()[:2],
                             ["Last asked:   And tomorrow?", "Eustace said: A staff meeting."])

    def test_content_given_as_parts_is_read_too(self):
        with sandbox():
            agent.sessions.save_session([{"role": "user", "content": [{"type": "text", "text": "Describe this picture"},
                                                           {"type": "image_url", "image_url": {"url": "data:x"}}]},
                              {"role": "assistant", "content": "A cat."}], name="parts", quiet=True)
            self.assertEqual(agent.sessions.list_saved_sessions()[0]["title"], "Describe this picture")


class ConversationFileTests(_Conversations):
    def new(self, state):
        ui.commands._cmd_new(state, "")

    def test_a_new_conversation_never_overwrites_the_one_before(self):
        with sandbox(approval=RecordingApproval()):
            state = {"messages": convo(("first topic", "one"))}
            agent.sessions.save_session(state["messages"], quiet=True)
            first = agent.sessions.AUTOSAVE_NAME
            toolset.plan.set_tasks([{"text": "a", "status": "pending"}])
            state["pending_note"] = "stale"
            self.new(state)
            self.assertNotEqual(agent.sessions.AUTOSAVE_NAME, first)
            self.assertEqual([m["role"] for m in state["messages"]], ["system"])
            self.assertEqual((toolset.plan._TASKS, state.get("pending_note")), ([], None))
            self.assertIn("The one before is saved", output())
            state["messages"] += convo(("second topic", "two"))[1:]
            agent.sessions.save_session(state["messages"], quiet=True)
            self.assertEqual(len(self.files()), 2)
            self.assertEqual(self.stored(first)["messages"][0]["content"], "first topic")
            self.assertEqual(agent.sessions.RUN_NAME, self.saved[1])   # /undo's checkpoints stay filed under the run

    def test_new_conversations_started_within_one_second_get_different_files(self):
        with sandbox(approval=RecordingApproval()):
            names = set()
            for n in range(5):
                state = {"messages": convo((f"topic {n}", "ok"))}
                agent.sessions.save_session(state["messages"], quiet=True)
                names.add(agent.sessions.AUTOSAVE_NAME)
                self.new(state)
            self.assertEqual(len(names), 5)
            self.assertEqual(len(self.files()), 5)

    def test_a_new_conversation_with_nothing_before_it_does_not_claim_one_was_saved(self):
        with sandbox(approval=RecordingApproval()):
            self.new({"messages": [MSGS[0]]})
            self.assertIn("New conversation.", output())
            self.assertNotIn("is saved", output())
            self.assertFalse(os.path.exists(agent.sessions.SESSIONS_DIR))

    def test_numbers_mean_the_same_conversation_before_and_after_the_open_one_is_saved(self):
        with sandbox(approval=RecordingApproval()):
            agent.sessions.save_session(convo(("older", "a")), name="older", quiet=True)
            os.utime(os.path.join(agent.sessions.SESSIONS_DIR, "older.json"), (1_700_000_000, 1_700_000_000))
            agent.sessions.save_session(convo(("newer", "b")), name="newer", quiet=True)
            before = [agent.sessions.find_session(n)["name"] for n in ("1", "2")]
            agent.sessions.save_session(convo(("the open one", "c")), quiet=True)
            self.assertEqual([agent.sessions.find_session(n)["name"] for n in ("1", "2")], before)
            self.assertIsNone(agent.sessions.find_session("3"))
            self.assertIsNone(agent.sessions.find_session("0"))
            self.assertEqual(agent.sessions.find_session("")["name"], "newer")

    def test_a_session_named_with_digits_is_found_by_its_name(self):
        with sandbox():
            agent.sessions.save_session(convo(("the one called 2", "a")), name="2", quiet=True)
            os.utime(os.path.join(agent.sessions.SESSIONS_DIR, "2.json"), (1_700_000_000, 1_700_000_000))
            agent.sessions.save_session(convo(("the newest", "b")), name="zz", quiet=True)
            agent.sessions.save_session(convo(("in between", "c")), name="mm", quiet=True)
            os.utime(os.path.join(agent.sessions.SESSIONS_DIR, "mm.json"), (1_700_000_500, 1_700_000_500))
            self.assertEqual(agent.sessions.find_session("2")["name"], "2")      # by number it would have been "mm"
            self.assertEqual(agent.sessions.find_session("1")["name"], "zz")

    def test_resuming_an_autosaved_conversation_carries_on_in_its_own_file(self):
        with sandbox(approval=RecordingApproval()):
            agent.sessions.AUTOSAVE_NAME = "auto_20260101_090000"
            agent.sessions.save_session(convo(("plan the offsite", "ok")), quiet=True)
            agent.sessions.AUTOSAVE_NAME = "auto_20260102_090000"
            state = {"messages": convo(("today's topic", "ok"))}
            agent.sessions.save_session(state["messages"], quiet=True)
            ui.commands._cmd_resume(state, "1")
            self.assertEqual(agent.sessions.AUTOSAVE_NAME, "auto_20260101_090000")
            state["messages"] += convo(("and book a room", "done"))[1:]
            agent.sessions.save_session(state["messages"], quiet=True)
            self.assertEqual(self.files(), ["auto_20260101_090000.json", "auto_20260102_090000.json"])   # no third copy
            self.assertEqual(self.stored("auto_20260101_090000")["turn_count"], 2)
            self.assertEqual(self.stored("auto_20260102_090000")["messages"][0]["content"], "today's topic")
            self.assertEqual(agent.sessions.find_session("1")["name"], "auto_20260102_090000")   # the one left is now the other one

    def test_resuming_a_named_session_leaves_the_named_copy_as_it_was_saved(self):
        with sandbox(approval=RecordingApproval()):
            agent.sessions.save_session(convo(("quarterly report", "ok")), name="report", quiet=True)
            state = {"messages": [MSGS[0]]}
            ui.commands._cmd_resume(state, "report")
            self.assertRegex(agent.sessions.AUTOSAVE_NAME, r"^auto_\d{8}_\d{6}$")
            state["messages"] += convo(("add a chart", "done"))[1:]
            agent.sessions.save_session(state["messages"], quiet=True)
            self.assertEqual(self.stored("report")["turn_count"], 1)
            self.assertEqual(self.stored(agent.sessions.AUTOSAVE_NAME)["turn_count"], 2)
            self.assertEqual(self.stored(agent.sessions.AUTOSAVE_NAME)["title"], "quarterly report")

    def test_resume_forgets_what_belonged_to_the_conversation_before(self):
        approval = RecordingApproval()
        resets = []
        approval.reset_session = lambda: resets.append(1)
        with sandbox(approval=approval):
            agent.sessions.save_session(convo(("earlier", "ok")), name="earlier", quiet=True)
            state = {"messages": convo(("now", "ok")), "pending_note": "you changed folders"}
            security.checkpoints._TURN["request"] = "now"
            security.checkpoints._ACTIVITY.update(using=["a.pdf"], changed=[("/x/b.docx", False)])
            ui.commands._cmd_resume(state, "earlier")
            self.assertEqual(resets, [1])
            self.assertNotIn("pending_note", state)
            self.assertEqual((security.checkpoints._TURN["request"], security.checkpoints._ACTIVITY), ("", {"using": [], "changed": []}))

    def test_a_failed_resume_changes_nothing(self):
        with sandbox(approval=RecordingApproval()):
            state = {"messages": convo(("now", "ok"))}
            agent.sessions.save_session(state["messages"], quiet=True)
            before = agent.sessions.AUTOSAVE_NAME, list(state["messages"])
            ui.commands._cmd_resume(state, "")   # only the open conversation is saved
            self.assertIn("No earlier conversation", output())
            agent.sessions.save_session(convo(("another", "ok")), name="another", quiet=True)
            ui.commands._cmd_resume(state, "nope")
            ui.commands._cmd_resume(state, "7")
            self.assertEqual(output().count("not found"), 2)
            self.assertEqual((agent.sessions.AUTOSAVE_NAME, state["messages"]), before)

    def test_summarizing_keeps_the_full_conversation_and_carries_on_beside_it(self):
        with sandbox(approval=RecordingApproval()), mock.patch.object(
                agent.compact, "compact_messages", lambda messages, keep_tokens=None: [MSGS[0], {"role": "user", "content": agent.sessions.COMPACTED_MARK + " Summary: stuff"},
                                                           {"role": "assistant", "content": agent.sessions.COMPACTED_REPLY}]):
            state = {"messages": convo(("plan the offsite", "ok"), ("book a room", "done"))}
            agent.sessions.save_session(state["messages"], quiet=True)
            full = agent.sessions.AUTOSAVE_NAME
            ui.commands._cmd_compact(state, "")
            self.assertNotEqual(agent.sessions.AUTOSAVE_NAME, full)
            self.assertEqual(self.files(), [full + ".json"])            # the summary alone is not worth a file
            state["messages"] += convo(("who is coming", "six people"))[1:]
            agent.sessions.save_session(state["messages"], quiet=True)
            self.assertEqual(self.stored(full)["turn_count"], 2)        # used to be overwritten by the summary
            after = self.stored(agent.sessions.AUTOSAVE_NAME)
            self.assertEqual((after["title"], after["turn_count"], after["continues"]), ("plan the offsite", 1, full))
            listed = {s["name"]: s for s in agent.sessions.list_saved_sessions()}
            self.assertTrue(listed[full]["summarized_later"])
            self.assertIn("full version, before it was summarized", ui.commands._session_line(listed[full]))
            self.assertNotIn("full version", ui.commands._session_line(listed[agent.sessions.AUTOSAVE_NAME]))
            self.assertEqual(listed[agent.sessions.AUTOSAVE_NAME]["last_reply"], "six people")

    def test_two_windows_on_one_conversation_do_not_overwrite_each_other(self):
        with sandbox(approval=RecordingApproval()):
            agent.sessions.AUTOSAVE_NAME = "auto_20260101_090000"
            agent.sessions.save_session(convo(("plan the offsite", "ok")), quiet=True)
            agent.sessions.AUTOSAVE_NAME = "auto_20260102_090000"
            state = {"messages": [MSGS[0]]}
            ui.commands._cmd_resume(state, "1")                       # this window picks the conversation up ...
            path = os.path.join(agent.sessions.SESSIONS_DIR, "auto_20260101_090000.json")
            other = self.stored("auto_20260101_090000")       # ... and so does another window, which saves first
            other["messages"] += convo(("from the other window", "ok"))[1:]
            with open(path, "w", encoding="utf-8") as f:
                json.dump(other, f)
            os.utime(path, (1_800_000_000, 1_800_000_000))
            state["messages"] += convo(("from this window", "ok"))[1:]
            agent.sessions.save_session(state["messages"], quiet=True)
            self.assertNotEqual(agent.sessions.AUTOSAVE_NAME, "auto_20260101_090000")
            self.assertEqual(self.stored("auto_20260101_090000")["messages"][2]["content"], "from the other window")
            mine = self.stored(agent.sessions.AUTOSAVE_NAME)
            self.assertEqual((mine["title"], mine["messages"][2]["content"]), ("plan the offsite", "from this window"))
            name = agent.sessions.AUTOSAVE_NAME
            agent.sessions.save_session(state["messages"], quiet=True)   # and from then on it keeps to its own file
            self.assertEqual(agent.sessions.AUTOSAVE_NAME, name)

    def test_a_conversation_whose_file_was_deleted_is_simply_saved_again(self):
        with sandbox(approval=RecordingApproval()):
            state = {"messages": [MSGS[0]]}
            ui.commands._cmd_new(state, "")
            name = agent.sessions.AUTOSAVE_NAME
            path = agent.sessions.save_session(convo(("hello", "hi")), quiet=True)
            os.remove(path)
            agent.sessions.save_session(convo(("hello", "hi"), ("more", "ok")), quiet=True)
            self.assertEqual((agent.sessions.AUTOSAVE_NAME, self.files()), (name, [name + ".json"]))

    def test_a_summary_that_fails_leaves_the_conversation_in_its_file(self):
        def failing(messages, keep_tokens=None):
            raise RuntimeError("no summary")

        with sandbox(approval=RecordingApproval()), mock.patch.object(agent.compact, "compact_messages", failing):
            state = {"messages": convo(("plan the offsite", "ok"))}
            name = agent.sessions.AUTOSAVE_NAME
            ui.commands._cmd_compact(state, "")
            self.assertEqual(agent.sessions.AUTOSAVE_NAME, name)
            self.assertEqual(len(state["messages"]), 3)
            self.assertIn("Compact failed", output())

    def test_the_conversations_used_most_recently_are_kept_and_the_open_one_always(self):
        with sandbox():
            core.config._update_config(keep_days=0)   # this test is about how many are kept; their age has its own test
            for i in range(agent.sessions.MAX_AUTOSAVES + 3):
                agent.sessions.AUTOSAVE_NAME = f"auto_20260101_{i:06d}"
                path = agent.sessions.save_session(convo((f"topic {i}", "ok")), quiet=True)
                os.utime(path, (1_700_000_000 + i, 1_700_000_000 + i))
            # the oldest one still on disk is resumed: its name sorts first, but it is now the one in use
            oldest = self.files()[0][:-len(".json")]
            agent.sessions.start_conversation_file(oldest)
            with open(os.path.join(agent.sessions.SESSIONS_DIR, oldest + ".results.jsonl"), "w", encoding="utf-8") as f:
                f.write("{}\n")
            agent.sessions.save_session(convo(("topic", "ok"), ("more", "ok")), quiet=True)
            agent.sessions.AUTOSAVE_NAME = "auto_20270101_000000"
            agent.sessions.save_session(convo(("the newest", "ok")), quiet=True)
            names = self.files()
            self.assertEqual(len(names), agent.sessions.MAX_AUTOSAVES)
            self.assertIn(oldest + ".json", names)
            self.assertIn(oldest + ".results.jsonl", os.listdir(agent.sessions.SESSIONS_DIR))


class DamagedFileTests(_Conversations):
    def test_files_that_do_not_hold_a_conversation_are_left_out_and_never_crash_the_list(self):
        bad = {"empty": "", "cut_off": '{"name": "x", "messages": [{"role": "us', "a_list": "[1, 2]", "null": "null",
               "no_messages": '{"name": "x"}', "messages_not_a_list": '{"messages": "hello"}',
               "message_not_a_dict": '{"messages": ["hello"]}', "unknown_role": '{"messages": [{"role": "wizard", "content": "x"}]}',
               "nothing_in_it": '{"messages": []}',
               "tool_call_without_function": '{"messages": [{"role": "assistant", "tool_calls": [{"id": "1"}]}]}',
               "tool_calls_not_a_list": '{"messages": [{"role": "assistant", "tool_calls": "x"}]}'}
        with sandbox(approval=RecordingApproval()):
            agent.sessions.save_session(convo(("the good one", "ok")), name="good", quiet=True)
            for name, body in bad.items():
                with open(os.path.join(agent.sessions.SESSIONS_DIR, name + ".json"), "w", encoding="utf-8") as f:
                    f.write(body)
            with open(os.path.join(agent.sessions.SESSIONS_DIR, "binary.json"), "wb") as f:
                f.write(b"\xff\xfe\x00junk")
            os.makedirs(os.path.join(agent.sessions.SESSIONS_DIR, "folder.json"))
            self.assertEqual([s["name"] for s in agent.sessions.list_saved_sessions()], ["good"])
            ui.startscreen._print_start_screen()
            ui.startscreen._print_banner()
            state = {"messages": [MSGS[0]]}
            ui.commands._cmd_resume(state, "cut_off")
            self.assertEqual(len(state["messages"]), 1)

    def test_odd_values_in_a_readable_file_are_shown_not_trusted(self):
        with sandbox(approval=RecordingApproval()):
            os.makedirs(agent.sessions.SESSIONS_DIR)
            with open(os.path.join(agent.sessions.SESSIONS_DIR, "odd.json"), "w", encoding="utf-8") as f:
                json.dump({"name": "../../elsewhere", "title": ["not", "text"], "updated_at": 5, "turn_count": "many",
                           "cwd": {"a": 1}, "continues": 7,
                           "messages": [{"role": "user", "content": None}, {"role": "user", "content": 12},
                                        {"role": "assistant", "content": None, "tool_calls": None},
                                        {"role": "user", "content": "[bold red]hi[/bold red] [/nope]"},
                                        {"role": "assistant", "content": "x", "tool_calls": [
                                            {"id": "1", "function": {"name": "no_such_tool", "arguments": "{cut"}},
                                            {"id": "2", "function": {"name": "read_file", "arguments": "[1]"}}]},
                                        {"role": "tool", "content": None}]}, f)
            (item,) = agent.sessions.list_saved_sessions()
            self.assertEqual(item["name"], "odd")            # the file's own name, never a path from inside it
            ui.commands._cmd_sessions({"messages": [MSGS[0]]}, "")
            state = {"messages": [MSGS[0]]}
            ui.commands._cmd_resume(state, "odd")
            self.assertEqual(len(state["messages"]), 7)
            self.assertIn("[bold red]hi[/bold red] [/nope]", output())   # markup in a saved message is text
            self.assertRegex(agent.sessions.AUTOSAVE_NAME, r"^auto_\d{8}_\d{6}$")

    def test_a_file_that_goes_bad_after_it_was_listed_is_reported(self):
        with sandbox(approval=RecordingApproval()):
            agent.sessions.save_session(convo(("the good one", "ok")), name="good", quiet=True)
            item = agent.sessions.find_session("good")
            with open(item["path"], "w", encoding="utf-8") as f:
                f.write("{")
            self.assertIsNone(agent.sessions.load_session(item))
            os.remove(item["path"])
            self.assertIsNone(agent.sessions.load_session(item))
            self.assertEqual(output().count("could not be read"), 2)


class ReplayTests(_Conversations):
    HELD = [MSGS[0],
            {"role": "user", "content": "[Note from Eustace: the folder changed]\n\nWhat do a.txt and b.txt say?"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "1", "type": "function", "function": {"name": "read_file", "arguments": "{\"path\": \"a.txt\"}"}},
                {"id": "2", "type": "function", "function": {"name": "update_tasks", "arguments": "{\"tasks\": []}"}}]},
            {"role": "tool", "tool_call_id": "1", "content": "THE RAW FILE TEXT"},
            {"role": "tool", "tool_call_id": "2", "content": "ok"},
            {"role": "assistant", "content": "They say **hello**."},
            {"role": "user", "content": SKILL_ASK},
            {"role": "assistant", "content": "Memo written."}]

    def test_the_classic_layout_shows_what_was_asked_answered_and_done(self):
        with sandbox(approval=RecordingApproval()):
            agent.sessions.save_session(self.HELD, name="held", quiet=True)
            state = {"messages": [MSGS[0]]}
            ui.commands._cmd_resume(state, "held")
            shown = output()
            self.assertEqual(state["messages"][1:], self.HELD[1:])        # the model gets every message as it was
        for expected in ("> What do a.txt and b.txt say?", "Reading file (a.txt)", "They say hello.", "> /memo for the commander",
                         "Memo written.", "resumed", 'Picked up "What do a.txt and b.txt say?"'):
            self.assertIn(expected, shown)
        for hidden in ("THE RAW FILE TEXT", "Note from Eustace", "How to write memos", "update_tasks"):
            self.assertNotIn(hidden, shown)
        self.assertLess(shown.index("They say hello."), shown.index("> /memo"))
        self.assertLess(shown.index("Memo written."), shown.index("Picked up"))

    def test_a_chart_that_was_in_the_conversation_is_drawn_again(self):
        big = dict(type="bar", title="Spend by office", labels=[f"Office number {n}" for n in range(14)], values=list(range(14)))
        small = dict(type="bar", title="In the panel", labels=["A", "B"], values=[1, 2])
        calls = [{"id": "c1", "type": "function", "function": {"name": "chart", "arguments": json.dumps(big)}},
                 {"id": "c2", "type": "function", "function": {"name": "chart", "arguments": json.dumps(small)}}]
        held = [MSGS[0], {"role": "user", "content": "chart the spend"}, {"role": "assistant", "content": "", "tool_calls": calls},
                {"role": "tool", "tool_call_id": "c1", "content": toolset.charts.CHART_SHOWN + ". It is the user's to read there."},
                {"role": "tool", "tool_call_id": "c2", "content": toolset.charts.CHART_IN_PANEL + ", under In the panel."},
                {"role": "assistant", "content": "Drawn."}]
        with sandbox():
            ui.commands._replay_conversation(held)
            shown = output()
        self.assertIn("  Spend by office\n", shown)
        self.assertIn("Office number 13", shown)
        self.assertNotIn("  In the panel\n", shown)                     # the side panel's chart comes back with the notes, not here
        self.assertLess(shown.index("Spend by office\n"), shown.index("Drawn."))

    def test_a_summarized_conversation_says_so_instead_of_showing_the_summary(self):
        held = [MSGS[0], {"role": "user", "content": agent.sessions.COMPACTED_MARK + " Summary of our conversation so far:\n\nSECRET SUMMARY"},
                {"role": "assistant", "content": agent.sessions.COMPACTED_REPLY},
                {"role": "user", "content": agent.sessions.CARRY_ON_MARK + " The summary above was made partway through it:\n\nfinish the memo"},
                {"role": "assistant", "content": "Finished."}, {"role": "user", "content": "thanks"}, {"role": "assistant", "content": "Any time."}]
        with sandbox():
            ui.commands._replay_conversation(held)
            shown = output()
        self.assertIn("was summarized", shown)
        self.assertIn("Finished.", shown)
        self.assertIn("> thanks", shown)
        for hidden in ("SECRET SUMMARY", "Understood. I have the summary", "Carry on with this request"):
            self.assertNotIn(hidden, shown)

    def test_a_long_conversation_shows_its_latest_requests_and_says_how_many_it_left_out(self):
        held = convo(*[(f"request number {n}", f"answer number {n}") for n in range(ui.commands.REPLAY_REQUESTS + 2)])
        with sandbox():
            ui.commands._replay_conversation(held)
            shown = output()
            self.assertIn("2 earlier requests in this conversation are not shown", shown)
            self.assertNotIn("request number 1\n", shown)
            self.assertNotIn("answer number 1 ", shown)
            self.assertIn("> request number 2\n", shown)
            self.assertIn(f"answer number {ui.commands.REPLAY_REQUESTS + 1}", shown)
            before = len(output())
            ui.commands._replay_conversation(held[:1 + 2 * (ui.commands.REPLAY_REQUESTS + 1)])
            self.assertIn("1 earlier request in this conversation is not shown. Eustace still has it.", output()[before:])
            before = len(output())
            ui.commands._replay_conversation(held[:1 + 2 * ui.commands.REPLAY_REQUESTS])
            self.assertNotIn("not shown", output()[before:])

    def test_control_characters_in_a_saved_conversation_cannot_reach_the_terminal(self):
        with sandbox():
            ui.commands._replay_conversation(convo(("clear \x1b[2J the screen\x07", "sure \x1b]0;title\x07 thing")))
            shown = output()
        self.assertNotIn("\x1b", shown)
        self.assertNotIn("\x07", shown)
        self.assertIn("\\x1b[2J", shown)


class MenuNoteTests(unittest.TestCase):
    OPTIONS = [("a", "first"), ("b", "second")]

    def test_a_list_without_notes_has_no_rows_for_them(self):
        self.assertEqual(ui.widgets._menu_note_rows(None, self.OPTIONS, 0, 40), [])
        self.assertEqual(ui.widgets._menu_note_rows({}, self.OPTIONS, 0, 40), [])

    def test_the_rows_are_always_the_same_number_so_the_list_does_not_jump(self):
        notes = {"a": "one\ntwo\nthree\nfour\nfive", "b": "only one"}
        for index in (None, 0, 1, 5, -1):
            self.assertEqual(len(ui.widgets._menu_note_rows(notes, self.OPTIONS, index, 40)), ui.widgets.MENU_NOTE_ROWS, index)
        self.assertEqual(ui.widgets._menu_note_rows(notes, self.OPTIONS, 0, 40), ["one", "two", "three"])
        self.assertEqual(ui.widgets._menu_note_rows(notes, self.OPTIONS, 1, 40), ["only one", "", ""])
        self.assertEqual(ui.widgets._menu_note_rows(notes, self.OPTIONS, None, 40), ["", "", ""])

    def test_a_row_too_long_for_the_window_is_cut_with_a_mark_and_wide_characters_count_double(self):
        for room in (1, 2, 10, 39):
            (row, *_) = ui.widgets._menu_note_rows({"a": "会議" * 30}, self.OPTIONS, 0, room)
            self.assertLessEqual(cell_len(row), max(room, 2), room)
            self.assertTrue(row.endswith("…"))

    def test_the_list_shows_the_note_of_the_highlighted_choice(self):
        from test_ui import keys
        seen = []
        real = ui.widgets._menu_note_rows
        with sandbox(), keys("\x1b[B", "\r"), mock.patch.object(
                ui.widgets, "_menu_note_rows", lambda *a: (seen.append(a[2]), real(*a))[1]):
            self.assertEqual(ui.widgets._ask_menu("Which?", self.OPTIONS, index=0, notes={"a": "about a", "b": "about b"}), "b")
        self.assertIn(0, seen)   # drawn with the choice it started on; later draws depend on the keys' timing


if __name__ == "__main__":
    unittest.main()
