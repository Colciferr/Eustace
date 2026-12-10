"""2.20.0: Eustace's notes. One tool writes small named sections into the side panel for the user to read along
(assumptions, findings, open questions). The notes are worked out from the conversation, so a summary, /resume,
/undo and /fork all end with the right ones, and /scratchpad is the user's say over them."""
import json
import os
import random
import unittest
import unittest.mock

from _harness import cli, ScriptedClient, RecordingApproval, sandbox, text, call, output
from test_screen import bare_screen

SYSTEM = {"role": "system", "content": "s"}


def note(section, content="", id="n1", index=0):
    return call("scratchpad", json.dumps({"section": section, "content": content}), id=id, index=index)


def wrote(section, content="", id="n1", result=None):
    """A scratchpad call as a saved conversation holds it, answered the way the tool answers it."""
    if result is None:
        result = cli._pad_apply({} if content else {section: "x"}, section, content)[0]
    return [{"role": "assistant", "content": None, "tool_calls": [
                {"id": id, "type": "function", "function": {"name": "scratchpad", "arguments": json.dumps(
                    {"section": section, "content": content})}}]},
            {"role": "tool", "tool_call_id": id, "content": result}]


class Base(unittest.TestCase):
    def setUp(self):
        saved = (cli._TURN["id"], cli._TURN.get("request", ""), cli.AUTOSAVE_NAME, cli.RUN_NAME, dict(cli._CARRIED),
                 dict(cli._PAD_VIEW), cli.SCREEN)
        self.addCleanup(self.restore, saved)
        cli.set_pad({})
        cli.set_tasks([])
        cli._ACTIVITY.update(using=[], changed=[])
        cli._PAD_VIEW.update(hidden=False, config=None)

    @staticmethod
    def restore(saved):
        cli._TURN["id"], cli._TURN["request"], cli.AUTOSAVE_NAME, cli.RUN_NAME, carried, view, cli.SCREEN = saved
        cli._CARRIED.clear()
        cli._CARRIED.update(carried)
        cli._PAD_VIEW.update(view)
        cli.set_tasks([])
        cli.set_pad({})
        cli._ACTIVITY.update(using=[], changed=[])

    @staticmethod
    def state():
        cli.start_conversation_file()
        return {"messages": [dict(SYSTEM)]}


class ToolTests(Base):
    def test_a_section_is_written_replaced_and_removed(self):
        with sandbox():
            self.assertEqual(cli.scratchpad("Assumptions", "- ECD is the end date"), "Scratchpad updated: Assumptions.")
            cli.scratchpad("Findings", "3 of 9 emails read")
            cli.scratchpad("assumptions", "- ECD is the end date\n- FY27 money")       # the same section, however it is spelled
            self.assertEqual(cli._PAD, {"assumptions": "- ECD is the end date\n- FY27 money", "Findings": "3 of 9 emails read"})
            self.assertEqual(list(cli._PAD), ["assumptions", "Findings"])                # and it keeps its place
            self.assertEqual(cli.scratchpad("ASSUMPTIONS"), "Scratchpad updated: assumptions removed.")
            self.assertEqual(cli._PAD, {"Findings": "3 of 9 emails read"})
            self.assertTrue(cli.scratchpad("Nope", "  \n ").startswith("Nothing was changed"))
            self.assertEqual(cli._PAD, {"Findings": "3 of 9 emails read"})

    def test_what_does_not_fit_is_cut_and_the_model_is_told(self):
        with sandbox():
            said = cli.scratchpad("Findings", "\n".join(f"row {n}" for n in range(40)))
            self.assertIn("cut to fit", said)
            self.assertIn(f"{cli.MAX_PAD_LINES} lines", said)
            self.assertEqual(cli._PAD["Findings"].count("\n"), cli.MAX_PAD_LINES - 1)
            cli.scratchpad("Long", "word " * 400)
            self.assertLessEqual(len(cli._PAD["Long"]), cli.MAX_PAD_CHARS)
            self.assertTrue(cli._PAD["Long"].endswith("…"))
            cli.scratchpad("A name that goes on for much longer than a heading should", "x")
            self.assertTrue(all(len(name) <= cli.MAX_PAD_NAME for name in cli._PAD))
            for n in range(cli.MAX_PAD_SECTIONS):
                cli.scratchpad(f"S{n}", "x")
            self.assertEqual(len(cli._PAD), cli.MAX_PAD_SECTIONS)
            full = cli.scratchpad("One more", "x")
            self.assertTrue(full.startswith("Error"), full)
            self.assertIn("Findings", full)                                # which ones there are, to pick from
            self.assertEqual(cli.scratchpad("findings", "still writable"), "Scratchpad updated: findings.")

    def test_odd_input_is_an_answer_never_an_exception(self):
        with sandbox():
            for section, content in (("", "x"), (None, "x"), (7, "x"), ("   ", "x"), (["a"], "x")):
                self.assertTrue(cli.scratchpad(section, content).startswith("Error"), section)
            self.assertEqual(cli._PAD, {})
            cli.scratchpad("Facts", None)
            cli.scratchpad("Facts", 48750)
            self.assertEqual(cli._PAD, {"Facts": "48750"})
            cli.scratchpad("Facts", "a\x1b[31mred\x07\r\nb\tc\rd\n\n\n\ne  \n\n")
            self.assertEqual(cli._PAD["Facts"], "a\\x1b[31mred\\x07\nb   c\nd\n\ne")   # nothing reaches the terminal raw
            cli.scratchpad("Two\nlines\x1b", "x")
            self.assertIn("Two lines\\x1b", cli._PAD)

    def test_the_description_states_the_limits_the_code_keeps(self):
        described = next(t["function"]["description"] for t in cli.TOOLS if t["function"]["name"] == "scratchpad")
        self.assertIn(f"At most {cli.MAX_PAD_SECTIONS} sections of {cli.MAX_PAD_LINES} lines", described)
        self.assertIn(f"{cli.SIDE_PANEL_WIDTH - 2} characters wide", described)
        self.assertIn("at a milestone", described)
        self.assertIn("in the same reply as your other tool calls", described)
        self.assertLess(cli._tools_tokens([t for t in cli.TOOLS if t["function"]["name"] == "scratchpad"]), 300)

    def test_in_a_turn_it_runs_beside_other_calls_and_asks_nothing(self):
        client = ScriptedClient([call("propose_plan", json.dumps({"summary": "s", "steps": ["a", "b"]}), id="p")],
                                [call("read_file", json.dumps({"path": "notes.txt"}), id="r"),
                                 note("Assumptions", "- notes.txt is the latest", id="n", index=1)],
                                [text("done")])
        approval = RecordingApproval()
        with sandbox(client=client, approval=approval) as (ws, _), unittest.mock.patch.object(cli, "PERMISSION_MODE", "auto"):
            with open(os.path.join(ws, "notes.txt"), "w") as f:
                f.write("n")
            messages = [dict(SYSTEM), {"role": "user", "content": "tidy notes.txt"}]
            cli.run_agent_turn(messages)
            self.assertEqual(approval.calls, [])
            self.assertEqual(cli._PAD, {"Assumptions": "- notes.txt is the latest"})
            sent = [[t["function"]["name"] for t in r["tools"]] for r in client.requests]
            self.assertNotIn("scratchpad", sent[0])            # not before there is a plan
            self.assertIn("scratchpad", sent[1])
            self.assertEqual(cli.pad_from_messages(messages), cli._PAD)


class FromMessagesTests(Base):
    def test_calls_that_were_carried_out_count_and_refused_ones_do_not(self):
        messages = ([dict(SYSTEM)] + wrote("Assumptions", "a", id="1") + wrote("Findings", "f", id="2")
                    + wrote("Late", "x", id="3", result="Error: the scratchpad holds 6 sections")
                    + wrote("Assumptions", "", id="4"))
        messages.append({"role": "assistant", "content": None, "tool_calls": [      # asked, and never answered
            {"id": "5", "type": "function", "function": {"name": "scratchpad", "arguments": '{"section": "Lost", "content": "x"}'}}]})
        self.assertEqual(cli.pad_from_messages(messages), {"Findings": "f"})

    def test_a_mark_replaces_what_was_written_before_it(self):
        messages = [dict(SYSTEM)] + wrote("Assumptions", "a", id="1")
        messages[-1][cli.MARK] = {"pad": {}}
        self.assertEqual(cli.pad_from_messages(messages), {})
        messages += wrote("Findings", "f", id="2")
        self.assertEqual(cli.pad_from_messages(messages), {"Findings": "f"})
        messages.append({"role": "user", "content": "x", cli.MARK: {"pad": {"Kept": "k", "Bad": 5, 7: "n"}, "turn": "t"}})
        self.assertEqual(cli.pad_from_messages(messages), {"Kept": "k"})

    def test_a_saved_file_cannot_put_more_on_the_panel_than_the_tool_can(self):
        huge = {f"Section {n}": "row\n" * 500 + "\x1b[2J" for n in range(50)}
        pad = cli.pad_from_messages([dict(SYSTEM), {"role": "user", "content": "x", cli.MARK: {"pad": huge}}])
        self.assertEqual(len(pad), cli.MAX_PAD_SECTIONS)
        for value in pad.values():
            self.assertLessEqual(value.count("\n") + 1, cli.MAX_PAD_LINES)
            self.assertNotIn("\x1b", value)

    def test_odd_messages_do_not_break_it(self):
        odd = [dict(SYSTEM), {"role": "user", "content": None, cli.MARK: "x"}, {"role": "assistant", "tool_calls": [{"id": "x"}, {"function": None}]},
               {"role": "tool", "content": None}, {"role": "assistant", "content": None, "tool_calls": None}, {},
               {"role": "assistant", "tool_calls": [{"id": "a", "function": {"name": "scratchpad", "arguments": "{"}},
                                                    {"id": "b", "function": {"name": "scratchpad", "arguments": "[1]"}},
                                                    {"id": "c", "function": {"name": "scratchpad", "arguments": None}}]},
               {"role": "tool", "tool_call_id": "a", "content": "Scratchpad updated: x."},
               {"role": "tool", "tool_call_id": "b", "content": [{"type": "text", "text": "Scratchpad updated: x."}]},
               {"role": "tool", "tool_call_id": "c", "content": "Scratchpad updated: x."}]
        self.assertEqual(cli.pad_from_messages(odd), {})

    def test_any_run_of_calls_marks_and_summaries_reads_back_as_it_was_left(self):
        """The notes on screen and the notes a saved conversation gives back are worked out by the same steps:
        whatever is written, removed, cleared or summarized, in any order, the two agree."""
        rng = random.Random(2200)
        names = ["Assumptions", "assumptions", "Findings", "Open questions", "Key facts", "Gantt", "Risks", "People", "Dates", ""]
        texts = ["", "x", "a\nb\n\n\nc", "row\n" * 30, "wide " * 200, "│ T1 ███░░ │\n│ T2 ░░███ │", "tab\there\r\n\x00"]
        for _ in range(300):
            with sandbox(), unittest.mock.patch.object(cli, "_ChatRequest", lambda *a, **k: _Summary()):
                cli.set_pad({})
                state = {"messages": [dict(SYSTEM), {"role": "user", "content": "go"}]}
                for step in range(rng.randint(1, 25)):
                    move = rng.random()
                    if move < 0.75:
                        section, content = rng.choice(names), rng.choice(texts)
                        state["messages"] += wrote(section, content, id=f"c{step}", result=cli.scratchpad(section, content))
                    elif move < 0.85:
                        cli._cmd_scratchpad(state, "clear")
                    elif move < 0.95:
                        state["messages"].append({"role": "user", "content": f"request {step} " + "pad " * rng.randint(0, 400)})
                        state["messages"].append({"role": "assistant", "content": "ok"})
                    else:
                        state["messages"] = cli.compact_messages(state["messages"], keep_tokens=rng.choice([0, 50, 400, 12000]))
                    self.assertEqual(cli.pad_from_messages(state["messages"]), cli._PAD)
                    self.assertEqual(list(cli.pad_from_messages(state["messages"])), list(cli._PAD))
                    self.assertEqual(cli.pad_from_messages(json.loads(json.dumps(state["messages"]))), cli._PAD)
                self.assertLessEqual(len(cli._PAD), cli.MAX_PAD_SECTIONS)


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
            cli.set_pad(cli.pad_from_messages(messages))
            whole = cli.compact_messages(messages, keep_tokens=0)
            self.assertEqual(len(whole), 3)
            self.assertIn("Your scratchpad, as the user sees it:\n[Findings]\n3 of 9 read\n2 mention the funding slip\n[Assumptions]\nECD = end date",
                          whole[1]["content"])
            self.assertEqual(cli.pad_from_messages(whole), cli._PAD)
            self.assertNotIn(cli.MARK, cli._wire(whole)[1])                 # the mark is Eustace's own and is not sent
            self.assertIn("scratchpad", [t["function"]["name"] for t in cli.tools_for(whole)])   # and the tool is still there
            client.rounds.append([text("Summary: read the emails.")])
            part = cli.compact_messages(messages, keep_tokens=12000)        # the latest request stays word for word
            self.assertEqual(part[3]["content"], "carry on")
            self.assertIn("[Findings]", part[1]["content"])
            self.assertNotIn("[Assumptions]", part[1]["content"])           # its call is still in the conversation
            self.assertEqual(cli.pad_from_messages(part), cli._PAD)

    def test_a_conversation_with_no_notes_is_summarized_as_before(self):
        client = ScriptedClient([text("Summary.")])
        with sandbox(client=client):
            done = cli.compact_messages([dict(SYSTEM), {"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}], keep_tokens=0)
            self.assertNotIn("scratchpad", done[1]["content"])
            self.assertNotIn(cli.MARK, done[1])

    def test_resume_new_undo_and_fork_each_end_with_the_right_notes(self):
        client = ScriptedClient([call("update_tasks", json.dumps({"tasks": [{"text": "Read", "status": "in_progress"}]}), id="t")],
                                [note("Findings", "first", id="a")], [text("One.")],
                                [note("Findings", "second", id="b"), note("Questions", "Who signs?", id="c", index=1)], [text("Two.")],
                                [note("Aside", "x", id="d")], [text("Three.")])
        with sandbox(client=client, approval=RecordingApproval()):
            state = self.state()
            cli._submit(state, "start reading")
            first = cli.AUTOSAVE_NAME
            self.assertEqual(cli._PAD, {"Findings": "first"})
            cli._submit(state, "keep going")
            self.assertEqual(cli._PAD, {"Findings": "second", "Questions": "Who signs?"})
            cli._cmd_fork(state, "")
            cli._submit(state, "a side question")
            self.assertEqual(list(cli._PAD), ["Findings", "Questions", "Aside"])
            cli._cmd_new(state, "")
            self.assertEqual(cli._PAD, {})                                   # a new conversation starts with none
            cli._cmd_resume(state, first)
            self.assertEqual(cli._PAD, {"Findings": "second", "Questions": "Who signs?"})
            cli._cmd_undo(state, "1")
            self.assertEqual(cli._PAD, {"Findings": "first"})                # what the undone request wrote is gone with it

    def test_clear_is_kept_with_the_conversation_and_the_model_is_told_once(self):
        client = ScriptedClient([call("propose_plan", json.dumps({"summary": "s", "steps": ["a", "b"]}), id="p")],
                                [note("Findings", "first", id="a")], [text("One.")], [text("Two.")], [text("Three.")])
        with sandbox(client=client, approval=RecordingApproval()), unittest.mock.patch.object(cli, "PERMISSION_MODE", "auto"):
            state = self.state()
            cli._cmd_scratchpad(state, "clear")
            self.assertIn("no notes to clear", output())
            self.assertNotIn("pending_note", state)
            cli._submit(state, "start reading")
            name = cli.AUTOSAVE_NAME
            cli._cmd_scratchpad(state, "clear")
            self.assertEqual(cli._PAD, {})
            self.assertIn("notes are cleared", output())
            saved = next(x for x in cli.list_saved_sessions() if x["name"] == name)
            self.assertEqual(cli.pad_from_messages(cli.load_session(saved)), {})   # in the file at once: quitting now keeps it
            cli._submit(state, "carry on")
            self.assertEqual(client.requests[-1]["messages"][-1]["content"],
                             "[Note from Eustace: the user cleared your scratchpad notes]\n\ncarry on")
            self.assertEqual(cli._typed_request(state["messages"][-2]), "carry on")
            self.assertTrue(all(cli.MARK not in m for m in client.requests[-1]["messages"]))
            cli._submit(state, "and on")
            self.assertEqual(client.requests[-1]["messages"][-1]["content"], "and on")
            cli._cmd_new(state, "")
            cli.set_pad({"Stale": "x"})
            cli._cmd_resume(state, name)
            self.assertEqual(cli._PAD, {})                                   # still cleared after a restart


class CommandTests(Base):
    def test_it_shows_the_notes_in_full_or_says_what_they_are_for(self):
        with sandbox():
            state = self.state()
            cli._cmd_scratchpad(state, "")
            self.assertIn("No notes yet", output())
            cli.scratchpad("Gantt", "T1 ███░░\nT2 ░░███")
            cli._cmd_scratchpad(state, "")
            self.assertIn("Eustace's notes", output())
            self.assertIn("T2 ░░███", output())
            cli._cmd_scratchpad(state, "bogus")
            self.assertIn("Usage: /scratchpad [hide|show|clear]", output())
            self.assertIn("/scratchpad", cli.COMMANDS)

    def test_hide_folds_them_away_and_is_remembered_and_show_brings_them_back(self):
        with sandbox(), bare_screen() as screen:
            class Wide: rows, columns = 36, 124
            screen._size = lambda: Wide
            state = self.state()
            cli.scratchpad("Findings", "3 of 9 emails read")
            side = lambda: "".join(t for _, t in screen._side_text())
            self.assertIn(" EUSTACE'S NOTES\n Findings\n 3 of 9 emails read\n", side())
            cli._cmd_scratchpad(state, "hide")
            self.assertIn(" EUSTACE'S NOTES · HIDDEN\n /scratchpad show\n", side())
            self.assertNotIn("3 of 9", side())
            self.assertIs(cli._read_config()["scratchpad_hidden"], True)
            cli._PAD_VIEW.update(hidden=False, config=None)              # another start reads the setting
            self.assertTrue(cli.pad_hidden())
            cli.scratchpad("Findings", "4 of 9 emails read")             # it still keeps them while they are out of sight
            self.assertIn("✓ Noted: Findings", output())
            self.assertNotIn("4 of 9", output())
            cli._cmd_scratchpad(state, "show")
            self.assertIn("4 of 9 emails read", side())
            self.assertIn("4 of 9 emails read", output())
            self.assertIs(cli._read_config()["scratchpad_hidden"], False)

    def test_the_panel_does_not_read_the_settings_file_on_every_repaint(self):
        with sandbox(), unittest.mock.patch.object(cli, "_read_config", wraps=cli._read_config) as read:
            for _ in range(50):
                cli.pad_hidden()
            self.assertEqual(read.call_count, 1)


class PanelTests(Base):
    def side(self, screen):
        return "".join(t for _, t in screen._side_text())

    def test_the_notes_sit_under_their_own_heading_between_the_plan_and_the_users_list(self):
        with sandbox(), bare_screen() as screen:
            class Wide: rows, columns = 40, 124
            screen._size = lambda: Wide
            self.assertFalse(screen.side_shown())
            cli.scratchpad("Assumptions", "- Treating ECD as the end date of each task in the tracker")
            self.assertTrue(screen.side_shown())                          # notes alone bring the panel up
            cli.set_tasks([{"text": "Read the tracker", "status": "in_progress"}])
            cli._ACTIVITY.update(using=["tracker.xlsx"], changed=[])
            cli.change_todos("add", texts=["Call the clinic"])
            shown = self.side(screen)
            self.assertLess(shown.index("PROGRESS"), shown.index("EUSTACE'S NOTES"))
            self.assertLess(shown.index("EUSTACE'S NOTES"), shown.index("USING"))
            self.assertLess(shown.index("USING"), shown.index("YOUR LIST"))
            self.assertIn(" Assumptions\n - Treating ECD as the end date\n   of each task in the tracker\n", shown)
            styles = {t.strip(): s for s, t in screen._side_text()}
            self.assertEqual(styles["Assumptions"], "class:prompt")

    def test_a_table_keeps_its_columns_and_nothing_is_wider_than_the_panel(self):
        width = cli.SIDE_PANEL_WIDTH - 2
        table = "Task   Start  End\n" + "T1     12/01  12/15\n" + "x" * 75 + "\n    indented text that has to go over more than one row\n" \
                + "日本語のテキスト" * 6 + "\nA│███░░░░░░░│"
        self.assertEqual(cli._pad_rows("Task   Start  End", width), ["Task   Start  End"])
        self.assertEqual(cli._pad_rows("x" * 75, width), ["x" * 30, "x" * 30, "x" * 15])
        self.assertEqual(cli._pad_rows("    indented text that has to go over more", width),
                         ["    indented text that has to", "    go over more"])
        for odd in ("", " ", " " * 80, "a" + " " * 80 + "b", "日" * 40, "́" * 50, "x" * 29 + "日日"):
            for narrow in (1, 2, 3, width):
                rows = cli._pad_rows(odd, narrow)
                self.assertTrue(all(cli.cell_len(r) <= max(narrow, 2) for r in rows), (odd, narrow, rows))
                self.assertEqual("".join(rows).replace(" ", ""), odd.replace(" ", ""), (odd, narrow))   # nothing is lost
        with sandbox(), bare_screen() as screen:
            class Wide: rows, columns = 60, 124
            screen._size = lambda: Wide
            cli.scratchpad("A heading 日本語日本語日本語", table)
            shown = self.side(screen)
            self.assertIn(" Task   Start  End\n T1     12/01  12/15\n", shown)
            self.assertIn(" A│███░░░░░░░│\n", shown)
            self.assertTrue(all(cli.cell_len(line) <= cli.SIDE_PANEL_WIDTH for line in shown.splitlines()), shown)

    def test_full_notes_never_push_the_plan_or_the_users_list_off_the_panel(self):
        with sandbox(), bare_screen() as screen:
            screen.started = True
            for n in range(cli.MAX_PAD_SECTIONS):
                cli.scratchpad(f"Section {n}", "\n".join(f"row {r} of section {n}" for r in range(cli.MAX_PAD_LINES)))
            cli.set_tasks([{"text": f"Step {n}", "status": "pending"} for n in range(1, 7)])
            cli._ACTIVITY.update(using=[f"file{n}.docx" for n in range(8)], changed=[(f"/x/out{n}.docx", False) for n in range(8)])
            cli.change_todos("add", texts=[f"Thing {n}" for n in range(1, 21)])
            for rows in (80, 60, 40, 30, 24, 20, 18, 12):
                class Size: columns = 124
                Size.rows = rows
                screen._size = lambda: Size
                shown = self.side(screen)
                self.assertLessEqual(shown.count("\n"), max(rows - 3, 12), rows)   # the plan alone is 9 rows and the list 3
                self.assertIn("Step 6", shown)
                self.assertGreaterEqual(shown.split("YOUR LIST")[1].count("\n"), min(cli.SIDE_TODO_MIN_ROWS - 1, rows - 12), rows)
                self.assertTrue(all(cli.cell_len(line) <= cli.SIDE_PANEL_WIDTH for line in shown.splitlines()))
                if rows <= 18:    # no room under the plan and over the list: the notes are in /scratchpad
                    self.assertNotIn("EUSTACE'S NOTES", shown)
                    continue
                self.assertNotIn("USING", shown)                                 # the files give way first
                self.assertEqual("row 0 of section 0" in shown, rows > 20, rows)   # at the least: how many, and where to read them
                self.assertRegex(shown, r"\n and \d+ more · /scratchpad\n")
                cut = int(shown.split(" more · /scratchpad")[0].split()[-1])
                listed = shown.split("EUSTACE'S NOTES\n")[1].split(" and ")[0].count("\n")
                self.assertEqual(listed + cut, cli.MAX_PAD_SECTIONS * (cli.MAX_PAD_LINES + 1), rows)   # the count is right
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
                saved_console = cli.console
                cli.SCREEN, cli.console = screen, screen.console
                try:
                    cli.scratchpad("Open questions", "Who signs the SOW?")
                    cli.scratchpad("Open questions")
                finally:
                    cli.console = saved_console
                shown = screen.transcript.plain_text()
                self.assertIn("✓ Notes: Open questions removed", shown)
                self.assertEqual("✓ Noted: Open questions" in shown, panel)
                self.assertEqual("Who signs the SOW?" in shown, not panel)

    def test_the_classic_layout_prints_the_note(self):
        with sandbox():
            cli.scratchpad("Key facts", "Quote: $48,750 [bold]not markup[/bold]")
            self.assertIn("Eustace's notes", output())
            self.assertIn("Quote: $48,750 [bold]not markup[/bold]", output())
            line = cli.Text.from_markup(cli._summarize_args("scratchpad", {"section": "Key facts", "content": "Quote: $48,750"})).plain
            self.assertEqual(line, "Writing notes (Key facts)")              # the note is drawn once, by the tool


if __name__ == "__main__":
    unittest.main()
