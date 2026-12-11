"""2.20.0: Eustace's notes. One tool writes small named sections into the side panel for the user to read along
(assumptions, findings, open questions). The notes are worked out from the conversation, so a summary, /resume,
/undo and /fork all end with the right ones, and /scratchpad is the user's say over them."""
import json
import os
import random
import unittest
import unittest.mock

from _harness import ScriptedClient, RecordingApproval, sandbox, text, call, output
from rich.text import Text
from rich.cells import cell_len
from eustace import agent, core, security, toolset, ui
from test_screen import bare_screen

SYSTEM = {"role": "system", "content": "s"}


def note(section, content="", id="n1", index=0):
    return call("scratchpad", json.dumps({"section": section, "content": content}), id=id, index=index)


def wrote(section, content="", id="n1", result=None):
    """A scratchpad call as a saved conversation holds it, answered the way the tool answers it."""
    if result is None:
        result = toolset.notes._pad_apply({} if content else {section: "x"}, section, content)[0]
    return [{"role": "assistant", "content": None, "tool_calls": [
                {"id": id, "type": "function", "function": {"name": "scratchpad", "arguments": json.dumps(
                    {"section": section, "content": content})}}]},
            {"role": "tool", "tool_call_id": id, "content": result}]


class Base(unittest.TestCase):
    def setUp(self):
        saved = (security.checkpoints._TURN["id"], security.checkpoints._TURN.get("request", ""), agent.sessions.AUTOSAVE_NAME, agent.sessions.RUN_NAME, dict(agent.sessions._CARRIED),
                 dict(toolset.notes._PAD_VIEW), ui.view.SCREEN)
        self.addCleanup(self.restore, saved)
        toolset.notes.set_pad({})
        toolset.plan.set_tasks([])
        security.checkpoints._ACTIVITY.update(using=[], changed=[])
        toolset.notes._PAD_VIEW.update(hidden=False, config=None)

    @staticmethod
    def restore(saved):
        security.checkpoints._TURN["id"], security.checkpoints._TURN["request"], agent.sessions.AUTOSAVE_NAME, agent.sessions.RUN_NAME, carried, view, ui.view.SCREEN = saved
        agent.sessions._CARRIED.clear()
        agent.sessions._CARRIED.update(carried)
        toolset.notes._PAD_VIEW.update(view)
        toolset.plan.set_tasks([])
        toolset.notes.set_pad({})
        security.checkpoints._ACTIVITY.update(using=[], changed=[])

    @staticmethod
    def state():
        agent.sessions.start_conversation_file()
        return {"messages": [dict(SYSTEM)]}


class ToolTests(Base):
    def test_a_section_is_written_replaced_and_removed(self):
        with sandbox():
            self.assertEqual(toolset.notes.scratchpad("Assumptions", "- ECD is the end date"), "Scratchpad updated: Assumptions.")
            toolset.notes.scratchpad("Findings", "3 of 9 emails read")
            toolset.notes.scratchpad("assumptions", "- ECD is the end date\n- FY27 money")       # the same section, however it is spelled
            self.assertEqual(toolset.notes._PAD, {"assumptions": "- ECD is the end date\n- FY27 money", "Findings": "3 of 9 emails read"})
            self.assertEqual(list(toolset.notes._PAD), ["assumptions", "Findings"])                # and it keeps its place
            self.assertEqual(toolset.notes.scratchpad("ASSUMPTIONS"), "Scratchpad updated: assumptions removed.")
            self.assertEqual(toolset.notes._PAD, {"Findings": "3 of 9 emails read"})
            self.assertTrue(toolset.notes.scratchpad("Nope", "  \n ").startswith("Nothing was changed"))
            self.assertEqual(toolset.notes._PAD, {"Findings": "3 of 9 emails read"})

    def test_what_does_not_fit_is_cut_and_the_model_is_told(self):
        with sandbox():
            said = toolset.notes.scratchpad("Findings", "\n".join(f"row {n}" for n in range(40)))
            self.assertIn("cut to fit", said)
            self.assertIn(f"{toolset.notes.MAX_PAD_LINES} lines", said)
            self.assertEqual(toolset.notes._PAD["Findings"].count("\n"), toolset.notes.MAX_PAD_LINES - 1)
            toolset.notes.scratchpad("Long", "word " * 400)
            self.assertLessEqual(len(toolset.notes._PAD["Long"]), toolset.notes.MAX_PAD_CHARS)
            self.assertTrue(toolset.notes._PAD["Long"].endswith("…"))
            toolset.notes.scratchpad("A name that goes on for much longer than a heading should", "x")
            self.assertTrue(all(len(name) <= toolset.notes.MAX_PAD_NAME for name in toolset.notes._PAD))
            for n in range(toolset.notes.MAX_PAD_SECTIONS):
                toolset.notes.scratchpad(f"S{n}", "x")
            self.assertEqual(len(toolset.notes._PAD), toolset.notes.MAX_PAD_SECTIONS)
            full = toolset.notes.scratchpad("One more", "x")
            self.assertTrue(full.startswith("Error"), full)
            self.assertIn("Findings", full)                                # which ones there are, to pick from
            self.assertEqual(toolset.notes.scratchpad("findings", "still writable"), "Scratchpad updated: findings.")

    def test_odd_input_is_an_answer_never_an_exception(self):
        with sandbox():
            for section, content in (("", "x"), (None, "x"), (7, "x"), ("   ", "x"), (["a"], "x")):
                self.assertTrue(toolset.notes.scratchpad(section, content).startswith("Error"), section)
            self.assertEqual(toolset.notes._PAD, {})
            toolset.notes.scratchpad("Facts", None)
            toolset.notes.scratchpad("Facts", 48750)
            self.assertEqual(toolset.notes._PAD, {"Facts": "48750"})
            toolset.notes.scratchpad("Facts", "a\x1b[31mred\x07\r\nb\tc\rd\n\n\n\ne  \n\n")
            self.assertEqual(toolset.notes._PAD["Facts"], "a\\x1b[31mred\\x07\nb   c\nd\n\ne")   # nothing reaches the terminal raw
            toolset.notes.scratchpad("Two\nlines\x1b", "x")
            self.assertIn("Two lines\\x1b", toolset.notes._PAD)

    def test_the_description_states_the_limits_the_code_keeps(self):
        described = next(t["function"]["description"] for t in toolset.registry.TOOLS if t["function"]["name"] == "scratchpad")
        self.assertIn(f"At most {toolset.notes.MAX_PAD_SECTIONS} sections of {toolset.notes.MAX_PAD_LINES} lines", described)
        self.assertIn(f"{ui.screen.SIDE_PANEL_WIDTH - 2} characters wide", described)
        self.assertIn("at a milestone", described)
        self.assertIn("in the same reply as your other tool calls", described)
        self.assertLess(agent.cost._tools_tokens([t for t in toolset.registry.TOOLS if t["function"]["name"] == "scratchpad"]), 300)

    def test_a_table_or_bars_drawn_in_characters_are_refused_and_the_model_is_sent_to_the_chart_tool(self):
        drawn = ["Project    |Progress |Done\nB714 DRSN  |▓▓▓□□    | 56%",          # what a work PC's panel was filled with
                 "B714 DRSN ■■■□□ 56%", "T1 ███░░\nT2 ░░███", "Vultron [####    ] 40%", "| a | b |\n|---|---|\n| 1 | 2 |",
                 "Name      State    Open\nB714      HOLD     4\nNIPR      ACTIVE   3", "Cable ======== 21k", "┌────┐\n│ hi │\n└────┘"]
        written = ["Quote: $48,750, expires 14 Dec", "- Funding approved 28 Oct\n- Award by 15 Dec (Greer)", "1. Ask who signs\n2. Outage window?",
                   "B714 DRSN: 56% (5 of 9)\nNIPR ISN TR: 40% (2 of 5)", "Either/or | one divider is prose", "A  B", "ext. 225-6253 -- DSN",
                   "Bldg 1220, Closet 2B\n\n  indented line\n  another"]
        with sandbox():
            for text in drawn:
                self.assertEqual(toolset.notes.scratchpad("Progress", text), toolset.notes.PAD_DRAWN, text)
            self.assertEqual(toolset.notes._PAD, {})
            self.assertEqual(output(), "")
            self.assertIn("call chart", toolset.notes.PAD_DRAWN)
            for text in written:
                self.assertTrue(toolset.notes.scratchpad("Facts", text).startswith(toolset.notes.PAD_UPDATED), text)
            # the refused call is one the model made, so the chart tool it is sent to is in its next request
            asked = [dict(SYSTEM), {"role": "user", "content": "hello"}, *wrote("Progress", drawn[0], result=toolset.notes.PAD_DRAWN)]
            self.assertIn("charts", agent.groups.tool_groups_for(asked))
            self.assertEqual(toolset.notes.pad_from_messages(asked), {})

    def test_writing_a_section_again_with_the_same_text_changes_and_prints_nothing(self):
        with sandbox(), unittest.mock.patch.object(toolset.notes, "pad_hidden", lambda: True):   # one line a note, as when the panel has the text
            said = toolset.notes.scratchpad("Findings", "3 of 9 emails read")
            self.assertEqual(toolset.notes.scratchpad("Findings", "3 of 9 emails read\n\n"), "Nothing was changed: Findings already says exactly this. "
                             "Write a section again only when its text changes.")
            self.assertEqual(output().count("Findings"), 1)     # one "Noted" line, not two
            self.assertEqual(list(toolset.notes._PAD), ["Findings"])
            self.assertTrue(toolset.notes.scratchpad("Findings", "4 of 9 emails read").startswith(said))
            self.assertIn("✓ Notes changed: Findings", output())
            self.assertEqual(output().count("Noted"), 1)

    def test_in_a_turn_it_runs_beside_other_calls_and_asks_nothing(self):
        client = ScriptedClient([call("propose_plan", json.dumps({"summary": "s", "steps": ["a", "b"]}), id="p")],
                                [call("read_file", json.dumps({"path": "notes.txt"}), id="r"),
                                 note("Assumptions", "- notes.txt is the latest", id="n", index=1)],
                                [text("done")])
        approval = RecordingApproval()
        with sandbox(client=client, approval=approval) as (ws, _), unittest.mock.patch.object(security.permissions, "PERMISSION_MODE", "auto"):
            with open(os.path.join(ws, "notes.txt"), "w") as f:
                f.write("n")
            messages = [dict(SYSTEM), {"role": "user", "content": "tidy notes.txt"}]
            agent.loop.run_agent_turn(messages)
            self.assertEqual(approval.calls, [])
            self.assertEqual(toolset.notes._PAD, {"Assumptions": "- notes.txt is the latest"})
            sent = [[t["function"]["name"] for t in r["tools"]] for r in client.requests]
            self.assertNotIn("scratchpad", sent[0])            # not before there is a plan
            self.assertIn("scratchpad", sent[1])
            self.assertEqual(toolset.notes.pad_from_messages(messages), toolset.notes._PAD)


class FromMessagesTests(Base):
    def test_calls_that_were_carried_out_count_and_refused_ones_do_not(self):
        messages = ([dict(SYSTEM)] + wrote("Assumptions", "a", id="1") + wrote("Findings", "f", id="2")
                    + wrote("Late", "x", id="3", result="Error: the scratchpad holds 6 sections")
                    + wrote("Assumptions", "", id="4"))
        messages.append({"role": "assistant", "content": None, "tool_calls": [      # asked, and never answered
            {"id": "5", "type": "function", "function": {"name": "scratchpad", "arguments": '{"section": "Lost", "content": "x"}'}}]})
        self.assertEqual(toolset.notes.pad_from_messages(messages), {"Findings": "f"})

    def test_a_mark_replaces_what_was_written_before_it(self):
        messages = [dict(SYSTEM)] + wrote("Assumptions", "a", id="1")
        messages[-1][agent.cost.MARK] = {"pad": {}}
        self.assertEqual(toolset.notes.pad_from_messages(messages), {})
        messages += wrote("Findings", "f", id="2")
        self.assertEqual(toolset.notes.pad_from_messages(messages), {"Findings": "f"})
        messages.append({"role": "user", "content": "x", agent.cost.MARK: {"pad": {"Kept": "k", "Bad": 5, 7: "n"}, "turn": "t"}})
        self.assertEqual(toolset.notes.pad_from_messages(messages), {"Kept": "k"})

    def test_a_saved_file_cannot_put_more_on_the_panel_than_the_tool_can(self):
        huge = {f"Section {n}": "row\n" * 500 + "\x1b[2J" for n in range(50)}
        pad = toolset.notes.pad_from_messages([dict(SYSTEM), {"role": "user", "content": "x", agent.cost.MARK: {"pad": huge}}])
        self.assertEqual(len(pad), toolset.notes.MAX_PAD_SECTIONS)
        for value in pad.values():
            self.assertLessEqual(value.count("\n") + 1, toolset.notes.MAX_PAD_LINES)
            self.assertNotIn("\x1b", value)

    def test_odd_messages_do_not_break_it(self):
        odd = [dict(SYSTEM), {"role": "user", "content": None, agent.cost.MARK: "x"}, {"role": "assistant", "tool_calls": [{"id": "x"}, {"function": None}]},
               {"role": "tool", "content": None}, {"role": "assistant", "content": None, "tool_calls": None}, {},
               {"role": "assistant", "tool_calls": [{"id": "a", "function": {"name": "scratchpad", "arguments": "{"}},
                                                    {"id": "b", "function": {"name": "scratchpad", "arguments": "[1]"}},
                                                    {"id": "c", "function": {"name": "scratchpad", "arguments": None}}]},
               {"role": "tool", "tool_call_id": "a", "content": "Scratchpad updated: x."},
               {"role": "tool", "tool_call_id": "b", "content": [{"type": "text", "text": "Scratchpad updated: x."}]},
               {"role": "tool", "tool_call_id": "c", "content": "Scratchpad updated: x."}]
        self.assertEqual(toolset.notes.pad_from_messages(odd), {})

    def test_any_run_of_calls_marks_and_summaries_reads_back_as_it_was_left(self):
        """The notes on screen and the notes a saved conversation gives back are worked out by the same steps:
        whatever is written, removed, cleared or summarized, in any order, the two agree."""
        rng = random.Random(2200)
        names = ["Assumptions", "assumptions", "Findings", "Open questions", "Key facts", "Gantt", "Risks", "People", "Dates", ""]
        texts = ["", "x", "a\nb\n\n\nc", "row\n" * 30, "wide " * 200, "│ T1 ███░░ │\n│ T2 ░░███ │", "tab\there\r\n\x00"]
        for _ in range(300):
            with sandbox(), unittest.mock.patch.object(agent.cost, "_ChatRequest", lambda *a, **k: _Summary()):
                toolset.notes.set_pad({})
                state = {"messages": [dict(SYSTEM), {"role": "user", "content": "go"}]}
                for step in range(rng.randint(1, 25)):
                    move = rng.random()
                    if move < 0.75:
                        section, content = rng.choice(names), rng.choice(texts)
                        state["messages"] += wrote(section, content, id=f"c{step}", result=toolset.notes.scratchpad(section, content))
                    elif move < 0.85:
                        ui.commands._cmd_scratchpad(state, "clear")
                    elif move < 0.95:
                        state["messages"].append({"role": "user", "content": f"request {step} " + "pad " * rng.randint(0, 400)})
                        state["messages"].append({"role": "assistant", "content": "ok"})
                    else:
                        state["messages"] = agent.compact.compact_messages(state["messages"], keep_tokens=rng.choice([0, 50, 400, 12000]))
                    self.assertEqual(toolset.notes.pad_from_messages(state["messages"]), toolset.notes._PAD)
                    self.assertEqual(list(toolset.notes.pad_from_messages(state["messages"])), list(toolset.notes._PAD))
                    self.assertEqual(toolset.notes.pad_from_messages(json.loads(json.dumps(state["messages"]))), toolset.notes._PAD)
                self.assertLessEqual(len(toolset.notes._PAD), toolset.notes.MAX_PAD_SECTIONS)


class _Summary:
    """Stands in for the request that writes a summary."""
    reply_chars = 0

    def __iter__(self):
        yield text("we did things")

    def cancel(self):
        pass


class KeepingTests(Base):
    def test_a_summary_carries_the_notes_for_the_model_and_for_the_panel(self):
        client = ScriptedClient([text("Summary: read the emails.")])
        with sandbox(client=client):
            messages = ([dict(SYSTEM), {"role": "user", "content": "read the nine emails"}]
                        + wrote("Findings", "3 of 9 read\n2 mention the funding slip", id="1")
                        + [{"role": "assistant", "content": "So far so good."},
                           {"role": "user", "content": "carry on"}] + wrote("Assumptions", "ECD = end date", id="2")
                        + [{"role": "assistant", "content": "Done."}])
            toolset.notes.set_pad(toolset.notes.pad_from_messages(messages))
            whole = agent.compact.compact_messages(messages, keep_tokens=0)
            self.assertEqual(len(whole), 3)
            self.assertIn("Your scratchpad, as the user sees it:\n[Findings]\n3 of 9 read\n2 mention the funding slip\n[Assumptions]\nECD = end date",
                          whole[1]["content"])
            self.assertEqual(toolset.notes.pad_from_messages(whole), toolset.notes._PAD)
            self.assertNotIn(agent.cost.MARK, agent.cost._wire(whole)[1])                 # the mark is Eustace's own and is not sent
            self.assertIn("scratchpad", [t["function"]["name"] for t in agent.groups.tools_for(whole)])   # and the tool is still there
            client.rounds.append([text("Summary: read the emails.")])
            part = agent.compact.compact_messages(messages, keep_tokens=12000)        # the latest request stays word for word
            self.assertEqual(part[3]["content"], "carry on")
            self.assertIn("[Findings]", part[1]["content"])
            self.assertNotIn("[Assumptions]", part[1]["content"])           # its call is still in the conversation
            self.assertEqual(toolset.notes.pad_from_messages(part), toolset.notes._PAD)

    def test_a_conversation_with_no_notes_is_summarized_as_before(self):
        client = ScriptedClient([text("Summary.")])
        with sandbox(client=client):
            done = agent.compact.compact_messages([dict(SYSTEM), {"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}], keep_tokens=0)
            self.assertNotIn("scratchpad", done[1]["content"])
            self.assertNotIn(agent.cost.MARK, done[1])

    def test_resume_new_undo_and_fork_each_end_with_the_right_notes(self):
        client = ScriptedClient([call("update_tasks", json.dumps({"tasks": [{"text": "Read", "status": "in_progress"}]}), id="t")],
                                [note("Findings", "first", id="a")], [text("One.")],
                                [note("Findings", "second", id="b"), note("Questions", "Who signs?", id="c", index=1)], [text("Two.")],
                                [note("Aside", "x", id="d")], [text("Three.")])
        with sandbox(client=client, approval=RecordingApproval()):
            state = self.state()
            ui.startscreen._submit(state, "start reading")
            first = agent.sessions.AUTOSAVE_NAME
            self.assertEqual(toolset.notes._PAD, {"Findings": "first"})
            ui.startscreen._submit(state, "keep going")
            self.assertEqual(toolset.notes._PAD, {"Findings": "second", "Questions": "Who signs?"})
            ui.commands._cmd_fork(state, "")
            ui.startscreen._submit(state, "a side question")
            self.assertEqual(list(toolset.notes._PAD), ["Findings", "Questions", "Aside"])
            ui.commands._cmd_new(state, "")
            self.assertEqual(toolset.notes._PAD, {})                                   # a new conversation starts with none
            ui.commands._cmd_resume(state, first)
            self.assertEqual(toolset.notes._PAD, {"Findings": "second", "Questions": "Who signs?"})
            ui.commands._cmd_undo(state, "1")
            self.assertEqual(toolset.notes._PAD, {"Findings": "first"})                # what the undone request wrote is gone with it

    def test_clear_is_kept_with_the_conversation_and_the_model_is_told_once(self):
        client = ScriptedClient([call("propose_plan", json.dumps({"summary": "s", "steps": ["a", "b"]}), id="p")],
                                [note("Findings", "first", id="a")], [text("One.")], [text("Two.")], [text("Three.")])
        with sandbox(client=client, approval=RecordingApproval()), unittest.mock.patch.object(security.permissions, "PERMISSION_MODE", "auto"):
            state = self.state()
            ui.commands._cmd_scratchpad(state, "clear")
            self.assertIn("no notes to clear", output())
            self.assertNotIn("pending_note", state)
            ui.startscreen._submit(state, "start reading")
            name = agent.sessions.AUTOSAVE_NAME
            ui.commands._cmd_scratchpad(state, "clear")
            self.assertEqual(toolset.notes._PAD, {})
            self.assertIn("notes are cleared", output())
            saved = next(x for x in agent.sessions.list_saved_sessions() if x["name"] == name)
            self.assertEqual(toolset.notes.pad_from_messages(agent.sessions.load_session(saved)), {})   # in the file at once: quitting now keeps it
            ui.startscreen._submit(state, "carry on")
            self.assertEqual(client.requests[-1]["messages"][-1]["content"],
                             "[Note from Eustace: the user cleared your scratchpad notes]\n\ncarry on")
            self.assertEqual(agent.sessions._typed_request(state["messages"][-2]), "carry on")
            self.assertTrue(all(agent.cost.MARK not in m for m in client.requests[-1]["messages"]))
            ui.startscreen._submit(state, "and on")
            self.assertEqual(client.requests[-1]["messages"][-1]["content"], "and on")
            ui.commands._cmd_new(state, "")
            toolset.notes.set_pad({"Stale": "x"})
            ui.commands._cmd_resume(state, name)
            self.assertEqual(toolset.notes._PAD, {})                                   # still cleared after a restart


class CommandTests(Base):
    def test_it_shows_the_notes_in_full_or_says_what_they_are_for(self):
        with sandbox():
            state = self.state()
            ui.commands._cmd_scratchpad(state, "")
            self.assertIn("No notes yet", output())
            toolset.notes.scratchpad("Dates", "Kickoff: 14 Sep\nAward: by 15 Dec")
            ui.commands._cmd_scratchpad(state, "")
            self.assertIn("Eustace's notes", output())
            self.assertIn("Award: by 15 Dec", output())
            ui.commands._cmd_scratchpad(state, "bogus")
            self.assertIn("Usage: /scratchpad [hide|show|clear]", output())
            self.assertIn("/scratchpad", ui.tips.COMMANDS)

    def test_hide_folds_them_away_and_is_remembered_and_show_brings_them_back(self):
        with sandbox(), bare_screen() as screen:
            class Wide: rows, columns = 36, 124
            screen._size = lambda: Wide
            state = self.state()
            toolset.notes.scratchpad("Findings", "3 of 9 emails read")
            side = lambda: "".join(t for _, t in screen._side_text())
            self.assertIn(" EUSTACE'S NOTES\n Findings\n 3 of 9 emails read\n", side())
            ui.commands._cmd_scratchpad(state, "hide")
            self.assertIn(" EUSTACE'S NOTES · HIDDEN\n /scratchpad show\n", side())
            self.assertNotIn("3 of 9", side())
            self.assertIs(core.config._read_config()["scratchpad_hidden"], True)
            toolset.notes._PAD_VIEW.update(hidden=False, config=None)              # another start reads the setting
            self.assertTrue(toolset.notes.pad_hidden())
            toolset.notes.scratchpad("Findings", "4 of 9 emails read")             # it still keeps them while they are out of sight
            self.assertIn("✓ Notes changed: Findings", output())
            self.assertNotIn("4 of 9", output())
            ui.commands._cmd_scratchpad(state, "show")
            self.assertIn("4 of 9 emails read", side())
            self.assertIn("4 of 9 emails read", output())
            self.assertIs(core.config._read_config()["scratchpad_hidden"], False)

    def test_the_panel_does_not_read_the_settings_file_on_every_repaint(self):
        with sandbox(), unittest.mock.patch.object(core.config, "_read_config", wraps=core.config._read_config) as read:
            for _ in range(50):
                toolset.notes.pad_hidden()
            self.assertEqual(read.call_count, 1)


class PanelTests(Base):
    def side(self, screen):
        return "".join(t for _, t in screen._side_text())

    def test_the_notes_sit_under_their_own_heading_between_the_plan_and_the_users_list(self):
        with sandbox(), bare_screen() as screen:
            class Wide: rows, columns = 40, 124
            screen._size = lambda: Wide
            self.assertFalse(screen.side_shown())
            toolset.notes.scratchpad("Assumptions", "- Treating ECD as the end date of each task in the tracker")
            self.assertTrue(screen.side_shown())                          # notes alone bring the panel up
            toolset.plan.set_tasks([{"text": "Read the tracker", "status": "in_progress"}])
            security.checkpoints._ACTIVITY.update(using=["tracker.xlsx"], changed=[])
            toolset.todo.change_todos("add", texts=["Call the clinic"])
            shown = self.side(screen)
            self.assertLess(shown.index("PROGRESS"), shown.index("EUSTACE'S NOTES"))
            self.assertLess(shown.index("EUSTACE'S NOTES"), shown.index("USING"))
            self.assertLess(shown.index("USING"), shown.index("YOUR LIST"))
            self.assertIn(" Assumptions\n - Treating ECD as the end date\n   of each task in the tracker\n", shown)
            styles = {t.strip(): s for s, t in screen._side_text()}
            self.assertEqual(styles["Assumptions"], "class:prompt")

    def test_a_table_keeps_its_columns_and_nothing_is_wider_than_the_panel(self):
        width = ui.screen.SIDE_PANEL_WIDTH - 2
        table = "Task   Start  End\n" + "T1     12/01  12/15\n" + "x" * 75 + "\n    indented text that has to go over more than one row\n" \
                + "日本語のテキスト" * 6 + "\nA│███░░░░░░░│"
        self.assertEqual(toolset.notes._pad_rows("Task   Start  End", width), ["Task   Start  End"])
        self.assertEqual(toolset.notes._pad_rows("x" * 75, width), ["x" * 30, "x" * 30, "x" * 15])
        self.assertEqual(toolset.notes._pad_rows("    indented text that has to go over more", width),
                         ["    indented text that has to", "    go over more"])
        for odd in ("", " ", " " * 80, "a" + " " * 80 + "b", "日" * 40, "́" * 50, "x" * 29 + "日日"):
            for narrow in (1, 2, 3, width):
                rows = toolset.notes._pad_rows(odd, narrow)
                self.assertTrue(all(cell_len(r) <= max(narrow, 2) for r in rows), (odd, narrow, rows))
                self.assertEqual("".join(rows).replace(" ", ""), odd.replace(" ", ""), (odd, narrow))   # nothing is lost
        with sandbox(), bare_screen() as screen:
            class Wide: rows, columns = 60, 124
            screen._size = lambda: Wide
            toolset.notes._pad_apply(toolset.notes._PAD, "A heading 日本語日本語日本語", table)   # as a conversation saved before 2.24.2 may hold
            shown = self.side(screen)
            self.assertIn(" Task   Start  End\n T1     12/01  12/15\n", shown)
            self.assertIn(" A│███░░░░░░░│\n", shown)
            self.assertTrue(all(cell_len(line) <= ui.screen.SIDE_PANEL_WIDTH for line in shown.splitlines()), shown)

    def test_full_notes_never_push_the_plan_or_the_users_list_off_the_panel(self):
        with sandbox(), bare_screen() as screen:
            screen.started = True
            for n in range(toolset.notes.MAX_PAD_SECTIONS):
                toolset.notes.scratchpad(f"Section {n}", "\n".join(f"row {r} of section {n}" for r in range(toolset.notes.MAX_PAD_LINES)))
            toolset.plan.set_tasks([{"text": f"Step {n}", "status": "pending"} for n in range(1, 7)])
            security.checkpoints._ACTIVITY.update(using=[f"file{n}.docx" for n in range(8)], changed=[(f"/x/out{n}.docx", False) for n in range(8)])
            toolset.todo.change_todos("add", texts=[f"Thing {n}" for n in range(1, 21)])
            for rows in (80, 60, 40, 30, 24, 20, 18, 12):
                class Size: columns = 124
                Size.rows = rows
                screen._size = lambda: Size
                shown = self.side(screen)
                self.assertLessEqual(shown.count("\n"), max(rows - 3, 12), rows)   # the plan alone is 9 rows and the list 3
                self.assertIn("Step 6", shown)
                self.assertGreaterEqual(shown.split("YOUR LIST")[1].count("\n"), min(ui.screen.SIDE_TODO_MIN_ROWS - 1, rows - 12), rows)
                self.assertTrue(all(cell_len(line) <= ui.screen.SIDE_PANEL_WIDTH for line in shown.splitlines()))
                if rows <= 18:    # no room under the plan and over the list: the notes are in /scratchpad
                    self.assertNotIn("EUSTACE'S NOTES", shown)
                    continue
                self.assertNotIn("USING", shown)                                 # the files give way first
                self.assertEqual("row 0 of section 0" in shown, rows > 20, rows)   # at the least: how many, and where to read them
                self.assertRegex(shown, r"\n and \d+ more · /scratchpad\n")
                cut = int(shown.split(" more · /scratchpad")[0].split()[-1])
                listed = shown.split("EUSTACE'S NOTES\n")[1].split(" and ")[0].count("\n")
                self.assertEqual(listed + cut, toolset.notes.MAX_PAD_SECTIONS * (toolset.notes.MAX_PAD_LINES + 1), rows)   # the count is right
            class Tall: rows, columns = 200, 124
            screen._size = lambda: Tall
            self.assertNotIn("more · /scratchpad", self.side(screen))
            self.assertIn("row 9 of section 5", self.side(screen))

    def test_a_note_is_one_line_beside_the_panel_and_the_note_itself_without_it(self):
        for columns, panel in ((124, True), (90, False)):
            with self.subTest(columns=columns), sandbox(), bare_screen() as screen:
                class Size: rows = 36
                Size.columns = columns
                screen._size = lambda: Size
                screen.started = True
                saved_console = core.term.console
                ui.view.SCREEN, core.term.console = screen, screen.console
                try:
                    toolset.notes.scratchpad("Open questions", "Who signs the SOW?")
                    toolset.notes.scratchpad("Open questions")
                finally:
                    core.term.console = saved_console
                shown = screen.transcript.plain_text()
                self.assertIn("✓ Notes: Open questions removed", shown)
                self.assertEqual("✓ Noted: Open questions" in shown, panel)
                self.assertEqual("Who signs the SOW?" in shown, not panel)

    def test_the_classic_layout_prints_the_note(self):
        with sandbox():
            toolset.notes.scratchpad("Key facts", "Quote: $48,750 [bold]not markup[/bold]")
            self.assertIn("Eustace's notes", output())
            self.assertIn("Quote: $48,750 [bold]not markup[/bold]", output())
            line = Text.from_markup(agent.calls._summarize_args("scratchpad", {"section": "Key facts", "content": "Quote: $48,750"})).plain
            self.assertEqual(line, "Writing notes (Key facts)")              # the note is drawn once, by the tool


if __name__ == "__main__":
    unittest.main()
