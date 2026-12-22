"""2.12.0: the user's own to-do list. It is kept in the settings folder, changed by one tool (when the user
asks) and by /todo (with no request to the model), and outlives the conversation. The side panel's part of it
is in test_screen and test_textual."""
import json
import os
import unittest

from _harness import ScriptedClient, RecordingApproval, sandbox, text, call, output
from eustace import agent, core, security, toolset, ui

THREE = ["Call the clinic", "Send the trip report to Maj Smith", "Book travel for the conference"]


def texts():
    return [t["text"] for t in toolset.todo.todo_items()]


def marks():
    return [t["done"] for t in toolset.todo.todo_items()]


def on_disk():
    with open(toolset.todo._todo_path(), encoding="utf-8") as f:
        return json.load(f)


class StoreTests(unittest.TestCase):
    def test_the_list_is_kept_in_the_settings_folder_and_read_back_by_a_new_run(self):
        with sandbox() as (_, home):
            self.assertEqual(toolset.todo.todo_items(), [])
            self.assertFalse(os.path.exists(os.path.join(home, toolset.todo.TODO_FILE)))   # looking at the list writes nothing
            self.assertEqual(toolset.todo.change_todos("add", texts=THREE), (True, "Added: 3 items"))
            self.assertEqual(toolset.todo._todo_path(), os.path.join(home, "todo.json"))
            self.assertEqual([t["text"] for t in on_disk()["items"]], THREE)
            toolset.todo._TODO.update(items=[], before=None, stamp=None, seen=None)        # Eustace is started again
            self.assertEqual(texts(), THREE)
            self.assertEqual(toolset.todo.todo_open(), 3)

    def test_a_change_made_in_another_window_is_picked_up_and_not_written_over(self):
        with sandbox():
            toolset.todo.change_todos("add", texts=THREE)
            core.config._write_json_atomic(toolset.todo._todo_path(), {"items": [{"text": "Written by the other window", "done": False}]})
            self.assertEqual(texts(), ["Written by the other window"])
            toolset.todo.change_todos("add", texts=["Mine"])
            self.assertEqual([t["text"] for t in on_disk()["items"]], ["Written by the other window", "Mine"])

    def test_a_file_that_is_not_a_list_is_set_aside_and_never_written_over(self):
        for content in ("{ this is not json", '["a", "b"]', '{"items": "nope"}'):
            with self.subTest(content=content), sandbox():
                with open(toolset.todo._todo_path(), "w", encoding="utf-8") as f:
                    f.write(content)
                self.assertEqual(toolset.todo.todo_items(), [])
                toolset.todo.change_todos("add", texts=["Start over"])
                with open(toolset.todo._todo_path() + ".unreadable", encoding="utf-8") as f:
                    self.assertEqual(f.read(), content)
                self.assertEqual(texts(), ["Start over"])

    def test_what_a_file_holds_is_cleaned_before_it_is_shown(self):
        with sandbox():
            core.config._write_json_atomic(toolset.todo._todo_path(), {"items": [
                {"text": "done one", "done": True}, {"text": "  two\nlines\x1b[2J  "}, {"text": ""}, "a string", {"done": True},
                {"text": "x" * 500, "done": "yes"}], "before": "nonsense"})
            items = toolset.todo.todo_items()
            self.assertEqual(len(items), 3)
            self.assertEqual(items[0]["text"], "two lines\\x1b[2J")
            self.assertEqual([t["done"] for t in items], [False, False, True])    # what is left to do comes first
            self.assertEqual(len(items[1]["text"]), toolset.todo.MAX_TODO_TEXT)
            self.assertEqual(toolset.todo.change_todos("undo"), (False, "there is no change to take back"))

    def test_a_list_that_cannot_be_saved_is_left_as_it_was(self):
        with sandbox():
            toolset.todo.change_todos("add", texts=THREE)
            saved = core.config._write_json_atomic

            def refuse(path, data):
                raise PermissionError(13, "Access is denied")
            core.config._write_json_atomic = refuse
            try:
                made, note = toolset.todo.change_todos("remove", numbers=[1])
                result = toolset.todo.update_todo_list("add", items=["One more"])
            finally:
                core.config._write_json_atomic = saved
            self.assertFalse(made)
            self.assertIn("could not be saved", note)
            self.assertTrue(result.startswith("Nothing was changed: the list could not be saved"))
            self.assertEqual(texts(), THREE)


class ChangeTests(unittest.TestCase):
    def test_adding_skips_what_is_already_there_and_stops_at_the_limit(self):
        with sandbox():
            toolset.todo.change_todos("add", texts=THREE)
            self.assertEqual(toolset.todo.change_todos("add", texts=["call the CLINIC", "  "]), (False, "that is already on the list"))
            self.assertEqual(toolset.todo.change_todos("add", texts=[" ", ""]), (False, "say what to add"))
            self.assertEqual(toolset.todo.change_todos("add", texts=["Book travel for the conference", "New one", "new ONE"]),
                             (True, "Added: New one"))
            made, note = toolset.todo.change_todos("add", texts=[f"item {n}" for n in range(toolset.todo.MAX_TODO_ITEMS)])
            self.assertFalse(made)
            self.assertIn(f"at most {toolset.todo.MAX_TODO_ITEMS}", note)
            self.assertEqual(len(texts()), 4)
            toolset.todo.change_todos("done", numbers=[1])
            self.assertTrue(toolset.todo.change_todos("add", texts=["Call the clinic"])[0])   # done once, to do again

    def test_checking_off_moves_an_item_below_what_is_left_and_reopening_brings_it_back(self):
        with sandbox():
            toolset.todo.change_todos("add", texts=THREE)
            self.assertEqual(toolset.todo.change_todos("done", numbers=[1]), (True, "Checked off: Call the clinic"))
            self.assertEqual(texts(), [THREE[1], THREE[2], THREE[0]])
            self.assertEqual(marks(), [False, False, True])
            self.assertEqual(toolset.todo.change_todos("done", numbers=[3]), (False, "already checked off"))
            self.assertEqual(toolset.todo.change_todos("done", numbers=[1, 2, 3]), (True, "Checked off: 2 items"))
            self.assertEqual(toolset.todo.change_todos("reopen", numbers=[3]), (True, "Back on the list: Call the clinic"))
            self.assertEqual(marks(), [False, True, True])
            self.assertEqual(toolset.todo.change_todos("reopen", numbers=[1]), (False, "not checked off"))

    def test_items_are_named_by_number_or_by_a_few_of_their_words(self):
        with sandbox():
            toolset.todo.change_todos("add", texts=THREE + ["Call the clinic about the bill"])
            self.assertEqual(toolset.todo.change_todos("done", words=["TRIP report"]), (True, "Checked off: " + THREE[1]))
            made, note = toolset.todo.change_todos("remove", words=["clinic"])
            self.assertEqual((made, note), (False, '"clinic" matches items 1, 3; say which by number'))
            self.assertEqual(toolset.todo.change_todos("remove", words=["call the clinic"]), (True, "Removed: Call the clinic"))   # the whole text of one
            self.assertEqual(toolset.todo.change_todos("remove", words=["dentist"]), (False, 'nothing on the list matches "dentist"'))
            self.assertEqual(toolset.todo.change_todos("remove", numbers=[9]), (False, "there is no item 9; the list has 3"))
            self.assertEqual(toolset.todo.change_todos("remove", numbers=[0]), (False, "there is no item 0; the list has 3"))
            self.assertEqual(toolset.todo.change_todos("remove"), (False, "say which item, by its number or by a few of its words"))
            self.assertEqual(len(texts()), 3)

    def test_words_that_fit_two_items_choose_the_one_the_change_can_apply_to(self):
        with sandbox():
            toolset.todo.change_todos("add", texts=["Call the clinic", "Call the clinic again"])
            toolset.todo.change_todos("done", numbers=[1])
            self.assertEqual(toolset.todo.change_todos("done", words=["clinic"]), (True, "Checked off: Call the clinic again"))
            toolset.todo.change_todos("reopen", numbers=[1])
            self.assertEqual(toolset.todo.change_todos("reopen", words=["clinic"])[0], True)
            self.assertEqual(marks(), [False, False])

    def test_one_wrong_item_changes_none(self):
        with sandbox():
            toolset.todo.change_todos("add", texts=THREE)
            self.assertFalse(toolset.todo.change_todos("remove", numbers=[1, 7])[0])
            self.assertFalse(toolset.todo.change_todos("done", numbers=[2], words=["nothing like it"])[0])
            self.assertEqual((texts(), marks()), (THREE, [False] * 3))

    def test_edit_move_clear_and_undo(self):
        with sandbox():
            toolset.todo.change_todos("add", texts=THREE)
            self.assertEqual(toolset.todo.change_todos("edit", texts=["Call the clinic by noon"], numbers=[1]),
                             (True, "Item 1 now reads: Call the clinic by noon"))
            self.assertEqual(toolset.todo.change_todos("edit", texts=["Call the clinic by noon"], numbers=[1]), (False, "that changes nothing"))
            for bad in ({"texts": ["x"], "numbers": [1, 2]}, {"texts": [], "numbers": [1]}, {"texts": ["a", "b"], "numbers": [1]},
                        {"texts": [" "], "numbers": [1]}):
                self.assertEqual(toolset.todo.change_todos("edit", **bad), (False, "an edit takes one item and its new wording"), bad)
            self.assertEqual(toolset.todo.change_todos("move", numbers=[3, 1]), (True, "Moved to place 1: " + THREE[2]))
            self.assertEqual(texts()[0], THREE[2])
            for bad in ([3], [3, 9], [0, 1], [1, 2, 3]):
                self.assertFalse(toolset.todo.change_todos("move", numbers=bad)[0], bad)
            self.assertEqual(toolset.todo.change_todos("clear"), (False, "nothing is checked off"))
            toolset.todo.change_todos("done", numbers=[1, 2])
            self.assertEqual(toolset.todo.change_todos("clear"), (True, "Cleared 2 checked-off items"))
            self.assertEqual(texts(), [THREE[1]])
            self.assertEqual(toolset.todo.change_todos("undo"), (True, "Took back the last change"))
            self.assertEqual(len(texts()), 3)
            self.assertEqual(toolset.todo.change_todos("undo")[0], True)        # and the undo itself can be taken back
            self.assertEqual(texts(), [THREE[1]])
            toolset.todo._TODO.update(items=[], before=None, stamp=None)        # the list before the last change is on disk too
            self.assertEqual(toolset.todo.change_todos("undo")[0], True)
            self.assertEqual(len(texts()), 3)
            self.assertEqual(toolset.todo.change_todos("shred"), (False, "'shred' is not something the list does"))

    def test_an_item_is_one_clean_line(self):
        with sandbox():
            toolset.todo.change_todos("add", texts=["  Call\n the [red]clinic[/red]\x1b[2J  ", "y" * 500])
            self.assertEqual(texts()[0], "Call the [red]clinic[/red]\\x1b[2J")
            self.assertEqual(len(texts()[1]), toolset.todo.MAX_TODO_TEXT)
            toolset.todo._print_todos()
            self.assertIn("[red]clinic[/red]", output())   # printed as text, not as markup


class ToolTests(unittest.TestCase):
    def test_the_model_adds_reads_and_checks_off_and_each_answer_carries_the_list(self):
        approval = RecordingApproval()
        with sandbox(approval=approval):
            self.assertEqual(toolset.todo.update_todo_list("list"), "The user's to-do list is empty.")
            result = toolset.todo.update_todo_list("add", items=THREE)
            self.assertTrue(result.startswith("Added: 3 items\nThe user's to-do list (3 to do, 0 done):\n1. Call the clinic\n"))
            self.assertIn("do not repeat the list", result)
            result = toolset.todo.update_todo_list("done", numbers=[2])
            self.assertIn("3. (done) Send the trip report to Maj Smith", result)
            self.assertIn("Item 1 now reads: Ring the clinic", toolset.todo.update_todo_list("edit", items=["Ring the clinic"], numbers=[1]))
            self.assertIn("Back on the list", toolset.todo.update_todo_list("reopen", items=["trip report"]))
            self.assertIn("Removed: Ring the clinic", toolset.todo.update_todo_list("remove", items=["ring"]))
            self.assertEqual(texts(), [THREE[2], THREE[1]])
            self.assertEqual(approval.calls, [])   # the list is the user's own note to themselves: no approval
            shown = output()
            self.assertIn("Your list · Added: 3 items", shown)
            self.assertIn("Removed: Ring the clinic (/todo undo puts it back)", shown)

    def test_a_number_is_acted_on_only_when_it_was_read_from_the_list_as_it_is_now(self):
        with sandbox():
            toolset.todo.change_todos("add", texts=THREE)                       # the user's own /todo: the model has not seen it
            refused = toolset.todo.update_todo_list("remove", numbers=[1])
            self.assertTrue(refused.startswith("Nothing was changed: the list is not as you last saw it"))
            self.assertIn("1. Call the clinic", refused)
            self.assertEqual(texts(), THREE)
            self.assertIn("Checked off", toolset.todo.update_todo_list("done", numbers=[1]))   # it has now
            ui.commands._cmd_todo({}, "remove 1")                              # the user changes it in between
            self.assertTrue(toolset.todo.update_todo_list("done", numbers=[1]).startswith("Nothing was changed"))
            self.assertEqual(marks(), [False, True])
            self.assertIn("Checked off: Book travel", toolset.todo.update_todo_list("done", items=["book travel"]))   # words need no numbers
            ui.commands._open_conversation({}, [{"role": "system", "content": "s"}])   # /new or /resume: another conversation
            self.assertTrue(toolset.todo.update_todo_list("reopen", numbers=[1]).startswith("Nothing was changed"))
            self.assertEqual(len(texts()), 2)                          # and the list itself is still there

    def test_adding_needs_no_reading_first(self):
        with sandbox():
            toolset.todo.change_todos("add", texts=THREE)
            self.assertTrue(toolset.todo.update_todo_list("add", items=["One more"], numbers=[1]).startswith("Added: One more"))

    def test_calls_a_model_gets_wrong(self):
        with sandbox():
            toolset.todo.update_todo_list("add", items=THREE)
            self.assertTrue(toolset.todo.update_todo_list("destroy").startswith("Error: action must be one of add, done"))
            for bad in ({"numbers": ["two"]}, {"numbers": [1.5]}, {"numbers": [True]}, {"numbers": [-1]}, {"items": [1, 2]}, {"items": {"a": 1}}):
                self.assertIn("Nothing was changed", toolset.todo.update_todo_list("remove", **bad), bad)
            self.assertIn("Checked off: 2 items", toolset.todo.update_todo_list(" Done ", numbers=["1", 2.0]))     # "1" and 2.0 are numbers
            self.assertIn("Added: Buy stamps", toolset.todo.update_todo_list("add", items="Buy stamps"))            # one string for a list of one
            failed = toolset.todo.update_todo_list("remove", items=["nothing like it"])
            self.assertTrue(failed.startswith('Nothing was changed: nothing on the list matches "nothing like it".\nThe user\'s to-do list'))
            self.assertEqual(len(texts()), 4)

    def test_the_tool_and_the_instructions_say_the_list_is_only_touched_when_asked(self):
        described = {t["function"]["name"]: t["function"] for t in toolset.registry.TOOLS}["update_todo_list"]
        self.assertIn("only when the user asks", described["description"])
        self.assertIn("Never change it on your own", described["description"])
        self.assertEqual(described["parameters"]["required"], ["action"])
        self.assertEqual(described["parameters"]["properties"]["action"]["enum"], list(toolset.todo.TODO_ACTIONS))
        with sandbox():
            toolset.todo.change_todos("add", texts=THREE)
            prompt = agent.trim.build_system_prompt()
        for phrase in ("# The user's to-do list", "`update_todo_list`", "It is not your checklist", "do not write the list out again"):
            self.assertIn(phrase, prompt)
        self.assertNotIn("Call the clinic", prompt)   # the list is never in the instructions: they stay the same bytes

    def test_in_a_request_the_list_is_changed_without_an_action_line_or_an_approval(self):
        client = ScriptedClient([call("update_todo_list", json.dumps({"action": "add", "items": THREE[:2]}), id="t1")],
                                [text("Both are on your list.")])
        approval = RecordingApproval()
        with sandbox(client=client, approval=approval):
            messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "add these to my to-do list"}]
            agent.loop.run_agent_turn(messages)
            self.assertEqual(texts(), THREE[:2])
            self.assertEqual(approval.calls, [])
            result = next(m for m in messages if m.get("role") == "tool")["content"]
            self.assertIn("2. Send the trip report", result)
            self.assertIn("Your list · Added: 2 items", output())
            with open(security.guard.AUDIT_LOG_PATH, encoding="utf-8") as f:
                logged = f.read()
            self.assertIn('"tool": "update_todo_list"', logged)
            self.assertNotIn("clinic", logged)      # the audit log says the list was changed, not what is on it
        self.assertIn("update_todo_list", agent.calls.SELF_DESCRIBING_TOOLS)

    def test_a_refused_change_keeps_what_is_on_the_list_out_of_the_audit_log(self):
        client = ScriptedClient([call("update_todo_list", json.dumps({"action": "remove", "items": ["dentist"]}), id="t1")], [text("Not there.")])
        with sandbox(client=client, approval=RecordingApproval()):
            toolset.todo.change_todos("add", texts=THREE)
            agent.loop.run_agent_turn([{"role": "system", "content": "s"}, {"role": "user", "content": "take the dentist off my list"}])
            with open(security.guard.AUDIT_LOG_PATH, encoding="utf-8") as f:
                self.assertNotIn("clinic", f.read())
            self.assertEqual(texts(), THREE)


class CommandTests(unittest.TestCase):
    def test_todo_shows_and_changes_the_list_without_the_model(self):
        client = ScriptedClient()   # any request to the model fails the test
        with sandbox(client=client):
            state = {"messages": [{"role": "system", "content": "s"}]}
            ui.commands._cmd_todo(state, "")
            self.assertIn("Your list is empty", output())
            ui.commands._cmd_todo(state, "call the clinic")
            ui.commands._cmd_todo(state, "add Done with the slides?  ")
            ui.commands._cmd_todo(state, "Add book travel")
            self.assertEqual(texts(), ["call the clinic", "Done with the slides?", "book travel"])
            ui.commands._cmd_todo(state, "done 1 3")
            self.assertEqual(marks(), [False, True, True])
            ui.commands._cmd_todo(state, "reopen clinic")
            ui.commands._cmd_todo(state, "edit 2 Call the clinic by noon")
            ui.commands._cmd_todo(state, "move 2 1")
            self.assertEqual(texts(), ["Call the clinic by noon", "Done with the slides?", "book travel"])
            ui.commands._cmd_todo(state, "rm slides")
            ui.commands._cmd_todo(state, "clear")
            self.assertEqual(texts(), ["Call the clinic by noon"])
            ui.commands._cmd_todo(state, "undo")
            self.assertEqual(len(texts()), 2)
            ui.commands._cmd_todo(state, "")
            shown = output()
            self.assertIn("Your list · 1 to do", shown)
            self.assertIn("(/todo undo puts it back)", shown)
            self.assertEqual(client.requests, [])
            self.assertEqual(state["messages"], [{"role": "system", "content": "s"}])   # nothing is added to the conversation

    def test_spans_of_numbers(self):
        self.assertEqual(ui.commands._number_spans(["2", "4-6,", "9"]), [2, 4, 5, 6, 9])
        for bad in ([], ["two"], ["2", "x"], ["3-"], ["-3"], ["1234"], ["2.5"]):
            self.assertIsNone(ui.commands._number_spans(bad), bad)
        self.assertEqual(ui.commands._number_spans(["6-4"]), None)   # a span backwards is no span
        with sandbox():
            toolset.todo.change_todos("add", texts=[f"item {n}" for n in range(1, 8)])
            ui.commands._cmd_todo({}, "done 2 4-6")
            self.assertEqual(sum(marks()), 4)

    def test_a_slip_of_a_command_is_not_added_as_an_item(self):
        with sandbox():
            toolset.todo.change_todos("add", texts=THREE)
            for slip in ("dnoe 3", "help", "remvoe 1-2", "clear all", "undo 2", "milk"):
                ui.commands._cmd_todo({}, slip)
            self.assertEqual(texts(), THREE)
            self.assertEqual(output().count("/todo done 2               check off item 2"), 6)

    def test_what_went_wrong_is_said_and_nothing_changes(self):
        with sandbox():
            toolset.todo.change_todos("add", texts=THREE)
            for bad, why in (("done 9", "there is no item 9"), ("done", "say which item"), ("remove nothing like it", "nothing on the list matches"),
                             ("edit 2", "an edit takes one item"), ("edit two words", "say which item"), ("move 2", "a move takes"),
                             ("add", "say what to add"), ("add Call the clinic", "that is already on the list")):
                ui.commands._cmd_todo({}, bad)
                self.assertIn(f"Your list was not changed: {why}", output(), bad)
            self.assertEqual((texts(), marks()), (THREE, [False] * 3))

    def test_the_command_is_listed_and_the_classic_layout_says_when_there_is_something_to_do(self):
        self.assertIs(ui.tips.COMMANDS["/todo"][1], ui.commands._cmd_todo)
        with sandbox():
            ui.startscreen._print_where_things_stand()
            self.assertNotIn("Your list has", output())
            toolset.todo.change_todos("add", texts=THREE)
            toolset.todo.change_todos("done", numbers=[1])
            ui.startscreen._print_where_things_stand()
            self.assertIn("Your list has 2 to do:", output())

    def test_a_long_list_is_cut_short_after_a_change_and_shown_whole_by_todo(self):
        with sandbox():
            toolset.todo.update_todo_list("add", items=[f"thing number {n}" for n in range(1, 31)])
            shown = output()
            self.assertIn(f"thing number {toolset.todo.TODO_PRINT_ROWS - 1} ", shown)
            self.assertNotIn(f"thing number {toolset.todo.TODO_PRINT_ROWS} ", shown)
            self.assertIn(f"and {30 - toolset.todo.TODO_PRINT_ROWS + 1} more: /todo shows them all", shown)
            ui.commands._cmd_todo({}, "")
            self.assertIn("thing number 30", output())


if __name__ == "__main__":
    unittest.main()
