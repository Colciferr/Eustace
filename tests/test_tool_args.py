"""3.6.2: a tool call's arguments are read against the tool's schema before anything runs. What can only mean one
thing is put right, anything else is said to the model by the parameter's name, and what the tools read loosely
on purpose still reaches them as it was sent."""
import json
import random
import unittest

from _harness import sandbox  # noqa: F401  (loads the program)
from eustace import agent, toolset

SCHEMAS = toolset.registry._TOOL_SCHEMAS


def parse(tool, **args):
    return agent.calls._parse_tool_args(tool, json.dumps(args))


class PutRightTests(unittest.TestCase):
    def good(self, tool, sent: dict, run: dict):
        got, err = parse(tool, **sent)
        self.assertIsNone(err)
        self.assertEqual(got, run)
        for name, value in run.items():   # 5 == 5.0 and 1 == True: the kinds have to be the same too
            self.assertIs(type(got[name]), type(value), name)

    def test_a_call_that_keeps_to_the_schema_is_run_as_sent(self):
        self.good("read_file", {"path": "a.txt", "start_line": 5, "whole": True}, {"path": "a.txt", "start_line": 5, "whole": True})
        self.good("edit_file", {"path": "a", "edits": [{"old_text": "x", "new_text": ""}]}, {"path": "a", "edits": [{"old_text": "x", "new_text": ""}]})

    def test_whole_numbers_sent_as_text_or_with_a_point(self):
        for sent in ("5", " 5 ", "+5", "5.0", 5.0):
            self.good("read_file", {"path": "a", "start_line": sent}, {"path": "a", "start_line": 5})
        self.good("get_calendar", {"days_back": "-3"}, {"days_back": -3})

    def test_true_and_false_sent_as_text(self):
        self.good("read_file", {"path": "a", "whole": "true"}, {"path": "a", "whole": True})
        self.good("read_file", {"path": "a", "whole": " False "}, {"path": "a", "whole": False})

    def test_a_number_for_a_text_parameter_becomes_its_text(self):
        self.good("read_file", {"path": "a.pdf", "pages": 3}, {"path": "a.pdf", "pages": "3"})
        self.good("web_search", {"query": 2026}, {"query": "2026"})

    def test_null_for_a_parameter_that_may_be_left_out_is_left_out(self):
        self.good("read_file", {"path": "a", "start_line": None, "sheet": None, "whole": None}, {"path": "a"})
        self.good("ask_user", {"question": "Which?", "options": None}, {"question": "Which?"})
        self.good("edit_file", {"path": "a", "edits": [{"old_text": "x", "new_text": "y", "note": None}]},
                  {"path": "a", "edits": [{"old_text": "x", "new_text": "y", "note": None}]})   # a field the schema does not name stays

    def test_a_list_or_an_object_sent_as_json_text(self):
        self.good("propose_plan", {"summary": "s", "steps": '["one", "two"]'}, {"summary": "s", "steps": ["one", "two"]})
        self.good("edit_file", {"path": "a", "edits": ' [{"old_text": "x", "new_text": "y"}]'}, {"path": "a", "edits": [{"old_text": "x", "new_text": "y"}]})
        self.good("update_excel", {"path": "a.xlsx", "cell_updates": '{"B4": 100}'}, {"path": "a.xlsx", "cell_updates": {"B4": 100}})

    def test_a_choice_in_other_letters_is_the_choice(self):
        self.good("update_todo_list", {"action": " Add ", "items": ["x"]}, {"action": "add", "items": ["x"]})
        got, _ = parse("update_tasks", tasks=[{"text": "a", "status": "IN_PROGRESS"}])
        self.assertEqual(got["tasks"][0]["status"], "in_progress")

    def test_numbers_and_gaps_in_cells_stay_what_they_are(self):
        rows = [["Item", "Cost", "Paid"], ["Cable", 48750, True], ["Tray", 12.5, None]]
        self.good("update_excel", {"path": "a.xlsx", "append_rows": rows, "cell_updates": {"C4": 100, "D4": None}},
                  {"path": "a.xlsx", "append_rows": rows, "cell_updates": {"C4": 100, "D4": None}})
        got, err = parse("write_pptx", path="a.pptx", slides=[{"title": "T", "table": [["Year", 2026], [None, 1.5]]}])
        self.assertIsNone(err)
        self.assertEqual(got["slides"][0]["table"], [["Year", 2026], [None, 1.5]])
        got, err = parse("update_tracker_row", path="a.xlsx", sheet="S", updates=[{"find": {"ID": 7}, "set": {"Done": True, "Cost": None}}])
        self.assertEqual((got["updates"], err), ([{"find": {"ID": 7}, "set": {"Done": True, "Cost": None}}], None))


class LeftToTheToolTests(unittest.TestCase):
    """The shapes a tool reads on purpose beyond its schema reach it as they were sent."""

    def same(self, tool, **args):
        self.assertEqual(parse(tool, **args), (args, None))

    def test_chart_shapes(self):
        self.same("chart", type="Bar Chart", title="T", labels="Q1, Q2", values=["$48,750", "45%", None])
        self.same("chart", type="line", title="T", series={"A": [1, 2], "B": [3, 4]})
        self.same("chart", type="line", title="T", series=[1, 2, 3], labels=[2025, 2026, 2027])
        self.same("chart", type="scatter", title="T", values=[[1, 2], {"x": 3, "y": 4}])
        self.same("update_excel", path="a.xlsx", chart={"type": "bar", "labels": "a, b", "values": ["1", "2"]})
        self.same("write_pptx", path="a.pptx", slides=[{"title": "T", "chart": {"type": "pie", "labels": ["a"], "series": {"A": [1]}}}])

    def test_todo_outlook_shapes(self):
        self.same("update_todo_list", action="add", items="buy milk")
        self.same("update_todo_list", action="done", numbers=3)
        self.same("update_todo_list", action="done", numbers=["3", 4.0])
        self.same("manage_outlook_categories", action="create", categories=["Vendors", {"name": "Funding"}])
        self.same("manage_outlook_rules", action="create", name="r", subject_contains="quote", assign_categories="Vendors")

    def test_every_name_left_to_a_tool_is_a_real_parameter(self):
        for path in toolset.registry.OWN_SHAPES:
            tool, *fields = path.split(".")
            schema = SCHEMAS[tool]
            for field in fields:
                while schema.get("type") == "array":
                    schema = schema["items"]
                self.assertIn(field, schema["properties"], path)
                schema = schema["properties"][field]

    def test_the_tools_own_words_still_reach_the_model(self):
        with sandbox():
            got, err = parse("chart", type="bar", title="T", labels=["a"], values=["soon"])
            self.assertIsNone(err)
            self.assertIn("is not a number that can be drawn", toolset.charts.chart(**got))


class RefusedTests(unittest.TestCase):
    def refused(self, tool, said: str, **args):
        got, err = parse(tool, **args)
        self.assertIsNone(got)
        self.assertIn(said, err)
        self.assertTrue(err.startswith(f"Error: '{tool}' was sent arguments of the wrong kind: "), err)
        self.assertIn("Nothing was run", err)
        return err

    def test_the_wrong_kind_is_named_with_what_was_sent(self):
        self.refused("read_file", 'path must be text, not a list', path=["a.txt"])
        self.refused("read_file", 'path must be text, not true', path=True)
        self.refused("read_file", 'start_line must be a whole number, not the number 2.5', path="a", start_line=2.5)
        self.refused("read_file", 'start_line must be a whole number, not the text "five"', path="a", start_line="five")
        self.refused("read_file", "start_line must be a whole number, not true", path="a", start_line=True)
        self.refused("read_file", 'whole must be true or false, not the text "yes"', path="a", whole="yes")
        self.refused("read_file", "whole must be true or false, not the number 1", path="a", whole=1)
        self.refused("propose_plan", 'steps must be a list, not the text "one, two"', summary="s", steps="one, two")
        self.refused("update_excel", "cell_updates must be an object, not a list", path="a.xlsx", cell_updates=[["B4", 1]])
        self.refused("update_excel", "append_rows[1] must be a list, not the text", path="a.xlsx", append_rows=[["a"], "b"])
        self.refused("update_excel", "append_rows[0][1] must be text, not an object", path="a.xlsx", append_rows=[["a", {"v": 1}]])
        self.refused("write_file", "content must be text, not null", path="a", content=None)

    def test_a_field_inside_is_named_by_where_it_is(self):
        self.refused("edit_file", "edits[1] is missing new_text", path="a", edits=[{"old_text": "x", "new_text": "y"}, {"old_text": "z"}])
        self.refused("edit_file", "edits[0] must be an object, not the text", path="a", edits=["x -> y"])
        self.refused("update_tasks", "tasks[0].status must be one of pending, in_progress, done, not the text \"started\"",
                     tasks=[{"text": "a", "status": "started"}])
        self.refused("edit_pptx", "operations[0].op must be one of ", path="a.pptx", operations=[{"op": "explode"}])
        self.refused("update_tracker_row", "updates[0].find must be an object, not the text", path="a", sheet="s", updates=[{"find": "ID 7", "set": {"a": 1}}])

    def test_a_choice_that_is_none_of_them_lists_them(self):
        err = self.refused("update_todo_list", "action must be one of add, done, reopen, edit, remove, list, not the text \"delete\"", action="delete")
        self.refused("update_todo_list", "action must be one of", action=["add"])
        self.assertNotIn("items", err)

    def test_everything_wrong_is_said_at_once_up_to_a_few(self):
        err = self.refused("search_files", "max_results must be a whole number", query=["a"], max_results="many", regex="maybe")
        self.assertIn("query must be text, not a list", err)
        self.assertIn('regex must be true or false, not the text "maybe"', err)
        err = self.refused("propose_plan", "; and more. Nothing was run", summary="s", steps=[{"n": n} for n in range(40)])
        self.assertEqual(err.count("must be text"), agent.calls.MAX_ARG_PROBLEMS)
        self.assertLess(len(err), 700)

    def test_what_was_sent_is_shown_short_and_with_its_control_characters_visible(self):
        err = self.refused("read_file", "start_line must be a whole number", path="a", start_line="\x1b[2J" + "9" * 500)
        self.assertNotIn("\x1b", err)
        self.assertLess(len(err), 300)

    def test_numbers_no_tool_can_use(self):
        for raw in ('{"path": "a", "start_line": NaN}', '{"path": "a", "start_line": Infinity}', '{"path": "a", "start_line": 1e40}',
                    '{"path": "a", "start_line": "' + "9" * 5000 + '"}', '{"path": NaN}', '{"path": "a", "start_line": "0x10"}',
                    '{"path": "a", "start_line": "1_000"}', '{"path": "a", "start_line": "٣"}'):
            got, err = agent.calls._parse_tool_args("read_file", raw)
            self.assertIsNone(got, raw[:60])
            self.assertIn("of the wrong kind", err)

    def test_the_earlier_refusals_keep_their_words(self):
        self.assertIn("Unknown tool", agent.calls._parse_tool_args("no_such_tool", "{}")[1])
        self.assertIn("were not valid JSON", agent.calls._parse_tool_args("read_file", '{"path": "a')[1])
        self.assertIn("must be a JSON object", agent.calls._parse_tool_args("read_file", '["a"]')[1])
        self.assertIn("does not accept the parameter(s): colour", parse("read_file", path="a", colour="red")[1])
        self.assertIn("is missing required parameter(s): path", parse("read_file")[1])
        self.assertIn("nested too deeply", agent.calls._parse_tool_args("read_file", '{"path": ' + "[" * 100_000 + "]" * 100_000 + "}")[1])
        self.assertEqual(agent.calls._parse_tool_args("read_clipboard", None), ({}, None))
        self.assertEqual(agent.calls._parse_tool_args("read_clipboard", ""), ({}, None))


def example(schema, rng, top=False):
    """A value that keeps to a schema."""
    kind = schema.get("type")
    if "enum" in schema:
        return rng.choice(schema["enum"])
    if kind == "array":
        return [example(schema.get("items", {"type": "string"}), rng) for _ in range(rng.randint(0, 3))]
    if kind == "object":
        named = schema.get("properties", {})
        out = {n: example(s, rng) for n, s in named.items() if n in schema.get("required", []) or rng.random() < 0.6}
        return out if named or top else {"B4": rng.choice([1, "x", None, True])}
    return {"string": rng.choice(["", "a b", "été", "5"]), "integer": rng.randint(-5, 5000), "number": rng.choice([1, 2.5, -3e9]),
            "boolean": rng.random() < 0.5}[kind]


JUNK = [None, True, False, 0, -1, 2.5, 1e308, float("nan"), "", " ", "5", "true", "[", "{", "[1, 2]", '{"a": 1}', "x" * 100,
        [], [[]], [None], [1, "a", {}], {}, {"a": None}, {"type": "bar"}, [[[[[[]]]]]]]


class EveryToolTests(unittest.TestCase):
    def test_every_schema_is_one_the_check_reads_whole(self):
        def walk(schema, where):
            self.assertIn(schema.get("type"), agent.calls._KIND_WORDS, where)   # a kind the check knows
            self.assertLessEqual(set(schema), {"type", "description", "properties", "required", "items", "enum"}, where)
            for name, inner in schema.get("properties", {}).items():
                walk(inner, f"{where}.{name}")
            if "items" in schema:
                walk(schema["items"], where + "[]")
        for tool, schema in SCHEMAS.items():
            walk(schema, tool)

    def test_a_call_that_keeps_to_its_schema_always_passes_unchanged(self):
        rng = random.Random(362)
        for tool, schema in SCHEMAS.items():
            for _ in range(60):
                args = example(schema, rng, top=True)
                self.assertEqual(agent.calls._parse_tool_args(tool, json.dumps(args)), (args, None), (tool, args))

    def test_nothing_sent_makes_the_check_raise_or_answer_in_another_form(self):
        rng = random.Random(3620)
        for tool, schema in SCHEMAS.items():
            names = list(schema["properties"])
            for _ in range(150):
                args = example(schema, rng, top=True)
                for name in rng.sample(names, min(len(names), rng.randint(1, 3))):
                    args[name] = rng.choice(JUNK)
                got, err = agent.calls._parse_tool_args(tool, json.dumps(args))
                self.assertTrue((got is None) != (err is None), (tool, args))
                if err:
                    self.assertTrue(err.startswith("Error: ") and "Nothing was run" in err and len(err) < 1500, err)
                else:
                    self.assertEqual(agent.calls._parse_tool_args(tool, json.dumps(got)), (got, None), (tool, args))   # put right once is right

    def test_the_arguments_sent_are_not_changed_in_place(self):
        schema = {"type": "object", "properties": {"rows": {"type": "array", "items": {"type": "integer"}}, "o": {"type": "object", "properties": {"n": {"type": "integer"}}}}}
        sent = {"rows": ["1", 2.0], "o": {"n": "3", "keep": None}}
        problems = []
        got = agent.calls._fit_fields(sent, schema, "", "t.", problems, direct=True)
        self.assertEqual((got, problems), ({"rows": [1, 2], "o": {"n": 3, "keep": None}}, []))
        self.assertEqual(sent, {"rows": ["1", 2.0], "o": {"n": "3", "keep": None}})

    def test_a_schema_the_check_does_not_know_lets_everything_through(self):
        for schema in ({}, {"type": ["string", "null"]}, {"type": "date"}, {"anyOf": [{"type": "string"}]}, "text", None):
            problems = []
            self.assertEqual(agent.calls._fit([1, {"a": None}], schema, "x", "t.x", problems, direct=True), [1, {"a": None}])
            self.assertEqual(problems, [])


if __name__ == "__main__":
    unittest.main()
