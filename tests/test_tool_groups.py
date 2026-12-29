"""2.16.0: a request carries the everyday tools and only the groups of tools the conversation has called for,
and a summary leaves the latest exchanges word for word."""
import json
import os
import unittest
import unittest.mock

from _harness import ScriptedClient, RecordingApproval, sandbox, text, call
from eustace import agent, core, toolset

SYSTEM = {"role": "system", "content": "s"}
EVERYDAY = ["list_directory", "read_file", "write_file", "edit_file", "run_powershell", "read_clipboard", "write_clipboard",
            "open_file", "search_files", "load_skill", "load_tools", "propose_plan", "update_tasks", "update_todo_list",
            "web_search", "ask_user"]


def asked(*requests):
    return [SYSTEM] + [{"role": "user", "content": r} for r in requests]


def names(tools):
    return [t["function"]["name"] for t in tools]


def called(name, arguments="{}", result="ok", id="c1"):
    return [{"role": "assistant", "content": None, "tool_calls": [
                {"id": id, "type": "function", "function": {"name": name, "arguments": arguments}}]},
            {"role": "tool", "tool_call_id": id, "content": result}]


class GroupTableTests(unittest.TestCase):
    def test_every_tool_is_an_everyday_one_or_in_exactly_one_group(self):
        grouped = [name for spec in agent.groups.TOOL_GROUPS.values() for name in spec["tools"]]
        self.assertEqual(len(grouped), len(set(grouped)))
        self.assertLessEqual(set(grouped), set(toolset.registry.AVAILABLE_FUNCTIONS))
        self.assertEqual(sorted(set(toolset.registry.AVAILABLE_FUNCTIONS) - set(grouped) - toolset.report.HEADLESS_ONLY_TOOLS), sorted(EVERYDAY))

    def test_load_tools_tells_the_model_every_group_and_every_tool_in_it(self):
        schema = next(t["function"] for t in toolset.registry.TOOLS if t["function"]["name"] == "load_tools")
        for group, spec in agent.groups.TOOL_GROUPS.items():
            self.assertIn(group, schema["parameters"]["properties"]["group"]["description"])
            for name in (group,) + spec["tools"]:
                self.assertRegex(schema["description"], rf"\b{name}\b")

    def test_the_tools_the_instructions_name_are_always_there(self):
        with sandbox():
            prompt = agent.trim.build_system_prompt()
        self.assertIn("`load_tools`", prompt)
        for name in agent.groups._GROUP_OF_TOOL:
            self.assertNotIn(f"`{name}`", prompt, "the instructions rely on a tool that is not always sent")

    def test_all_groups_together_are_the_whole_list_in_its_order(self):
        everything = asked("email the project briefing, then add a mail rule, keep a scratchpad, and chart it")
        self.assertEqual(agent.groups.tool_groups_for(everything), list(agent.groups.TOOL_GROUPS))
        self.assertEqual(agent.groups.tools_for(everything), [t for t in toolset.registry.TOOLS if t["function"]["name"] not in toolset.report.HEADLESS_ONLY_TOOLS])

    def test_a_plain_request_carries_well_under_half_of_the_list(self):
        sent = agent.groups.tools_for(asked("what is in this folder?"))
        self.assertEqual(names(sent), [n for n in names(toolset.registry.TOOLS) if n in EVERYDAY])
        self.assertLess(agent.cost._tools_tokens(sent), 0.45 * agent.cost._tools_tokens(toolset.registry.TOOLS))


class WhatCallsForAGroupTests(unittest.TestCase):
    def groups(self, *requests):
        return agent.groups.tool_groups_for(asked(*requests))

    def test_the_users_words(self):
        for said, expected in (
            ("what's in my inbox?", ["outlook"]),
            ("Any meetings tomorrow", ["outlook"]),
            ("I emailed Sam about it. Draft a follow-up E-mail", ["outlook"]),
            ("turn notes.txt into a Word document", ["documents"]),
            ("add a row to budget.xlsx", ["documents"]),
            ("Make three slides from this", ["documents"]),
            ("where does the Bldg 1220 project stand?", ["projects"]),
            ("log it in the tracker", ["projects"]),
            ("make a rule that files mail from Sam", ["outlook", "outlook_rules"]),
            ("color-code my inbox by category", ["outlook", "outlook_rules"]),
            ("put the meeting notes in a memo and email it", ["documents", "outlook"]),
            ("keep a scratch pad of what you find", ["scratchpad"]),
            ("chart the quote by line item", ["charts"]),
            ("How much did we spend per month?", ["charts"]),
            ("show the trend as a graph in the Excel file", ["documents", "charts"]),
            ("are we over budget?", ["charts"]),
            ("burn rate for the last six months", ["charts"]),
            ("rank the vendors by price", ["charts"]),
            ("is the backlog growing or shrinking?", ["charts"]),
            ("show the distribution of invoice sizes", ["charts"]),
            ("how many actions per owner", ["charts"]),
            ("is the vendor getting slower?", ["charts"]),
            ("put the three bids side by side", ["charts"]),
            ("how are we doing on hours used against hours allotted?", ["charts"]),
            ("show me the schedule", ["outlook", "charts"]),
            ("put forecast.xlsx next to actuals.csv", ["documents"]),          # a file's name is not a question about its numbers
        ):
            self.assertEqual(self.groups(said), expected, said)

    def test_words_that_only_look_alike_call_for_nothing(self):
        for said in ("what is in this folder?", "reword this paragraph", "my password is expired", "in other words, yes",
                     "what are the rules in this regulation?", "list the categories in notes.txt", "thanks", "",
                     "is api.genai.mil up?", "detailed projections please", "run the script and reply with the output",
                     "draw up a punch list from these notes", "the faster we sign the better", "what is the falling object rule?",
                     "what's the average.txt file about?", "burn-in test results are in the folder", "which step comes after the design review?"):
            self.assertEqual(self.groups(said), [], said)

    def test_rules_need_outlook_in_the_same_message(self):
        self.assertEqual(self.groups("check my inbox", "what are the rules for leave?"), ["outlook"])

    def test_a_group_stays_once_it_is_called_for(self):
        self.assertEqual(self.groups("check my inbox", "thanks", "now list this folder"), ["outlook"])

    def test_a_skill_run_by_its_shortcut_brings_the_tools_it_names(self):
        body = ("[Skill pm]\nCall `update_project` with the changes.\n\n"
                "[The user ran /pm. Follow the skill above for this request.]\n\ncatch up")
        self.assertEqual(self.groups(body), ["projects"])

    def test_a_skills_words_and_a_summarys_words_call_for_nothing(self):
        body = ("[Skill summarize]\nSummarize the document. Do not email it.\n\n"
                "[The user ran /summarize. Follow the skill above for this request.]\n\nnotes.txt")
        self.assertEqual(self.groups(body), [])
        self.assertEqual(self.groups(body + " and then email it"), ["outlook"])
        self.assertEqual(self.groups(f"{agent.sessions.COMPACTED_MARK} Summary: we talked about email."), [])
        self.assertEqual(self.groups(f"{agent.sessions.COMPACTED_MARK} Summary: edit_pptx changed slide 3."), ["documents"])

    def test_a_skill_the_model_loads_brings_the_tools_it_names(self):
        messages = asked("catch me up") + called("load_skill", '{"name": "pm"}', "Use project_status, then create_draft_email.")
        self.assertEqual(agent.groups.tool_groups_for(messages), ["outlook", "projects"])

    def test_what_a_file_or_a_search_says_calls_for_nothing(self):
        messages = asked("read notes.txt") + called("read_file", '{"path": "notes.txt"}',
                                                    "email the slides; call update_project and manage_outlook_rules")
        self.assertEqual(agent.groups.tool_groups_for(messages), [])
        self.assertEqual(agent.groups.tool_groups_for(asked("hi") + [{"role": "assistant", "content": "I could email it or update_project"}]), [])

    def test_the_model_asks_with_load_tools(self):
        for arguments, expected in (('{"group": "documents"}', ["documents"]), ('{"group": "Outlook, projects"}', ["outlook", "projects"]),
                                    ('{"group": "outlook-rules"}', ["outlook_rules"]), ('{"group": "nonsense"}', []),
                                    ('{"group": ', []), ('[]', []), ('{"group": ["documents"]}', ["documents"])):
            self.assertEqual(agent.groups.tool_groups_for(asked("go") + called("load_tools", arguments)), expected, arguments)

    def test_notes_come_with_the_first_plan_or_checklist_and_not_before(self):
        """2.20.0: the scratchpad is for work long enough to have a plan, so a conversation of questions never
        carries it, and a run with nobody reading along never does."""
        self.assertEqual(agent.groups.tool_groups_for(asked("what is in this folder?") + called("read_file")), [])
        for first in ("propose_plan", "update_tasks"):
            self.assertEqual(agent.groups.tool_groups_for(asked("tidy these notes") + called(first)), ["scratchpad"], first)
        planned = asked("tidy these notes") + called("propose_plan")
        self.assertIn("scratchpad", names(agent.groups.tools_for(planned)))
        with unittest.mock.patch.object(core.env, "HEADLESS", True):
            self.assertNotIn("scratchpad", names(agent.groups.tools_for(planned)))
            self.assertIn("report_problem", names(agent.groups.tools_for(planned)))

    def test_a_tool_that_was_called_keeps_its_group(self):
        """A saved conversation that is taken up again, and the turns a summary leaves, still have their tools."""
        self.assertEqual(agent.groups.tool_groups_for(asked("go") + called("get_calendar")), ["outlook"])

    def test_text_in_parts_is_read_too(self):
        parts = [SYSTEM, {"role": "user", "content": [{"type": "text", "text": "check my inbox"}]}]
        self.assertEqual(agent.groups.tool_groups_for(parts), ["outlook"])

    def test_odd_messages_do_not_break_it(self):
        odd = [SYSTEM, {"role": "user", "content": None}, {"role": "assistant", "tool_calls": [{"id": "x"}, {"function": None}]},
               {"role": "tool", "content": None}, {"role": "assistant", "content": None, "tool_calls": None}, {}]
        self.assertEqual(agent.groups.tool_groups_for(odd), [])


class LoadToolsTests(unittest.TestCase):
    def test_it_says_what_was_loaded(self):
        said = agent.groups.load_tools("documents, outlook")
        self.assertIn("Loaded documents: write_docx", said)
        self.assertIn("Loaded outlook: list_inbox", said)

    def test_an_unknown_group_names_the_real_ones(self):
        for group in ("spreadsheets", "", "documents, nope"):
            said = agent.groups.load_tools(group)
            self.assertTrue(said.startswith("Error"), said)
            self.assertIn("documents, outlook, outlook_rules, projects, scratchpad, charts", said)

    def test_the_group_is_in_the_next_request_of_the_same_turn(self):
        client = ScriptedClient([call("load_tools", '{"group": "projects"}', id="c1")], [text("ready")])
        with sandbox(client=client, approval=RecordingApproval()):
            messages = asked("do the thing we discussed")
            agent.loop.run_agent_turn(messages)
        first, second = (names(r["tools"]) for r in client.requests)
        self.assertNotIn("update_project", first)
        self.assertEqual(second, [n for n in names(toolset.registry.TOOLS) if n in EVERYDAY or n in agent.groups.TOOL_GROUPS["projects"]["tools"]])
        self.assertIn("Loaded projects", messages[-2]["content"])

    def test_a_tool_called_before_its_group_was_sent_still_runs(self):
        """The model can know a tool's name from a skill or from earlier in the day. Refusing the call would cost
        two more requests; it runs, and its group is sent from then on."""
        client = ScriptedClient([call("project_status", "{}", id="c1")], [text("done")])
        with sandbox(client=client, approval=RecordingApproval()):
            messages = asked("how are we doing")
            agent.loop.run_agent_turn(messages)
        self.assertNotIn("project_status", names(client.requests[0]["tools"]))
        self.assertIn("project_status", names(client.requests[1]["tools"]))
        self.assertNotIn("Unknown tool", messages[-2]["content"])

    def test_the_list_changes_once_per_group_and_is_the_same_bytes_otherwise(self):
        client = ScriptedClient([text("one")], [call("list_calendars", "{}", id="c1")], [text("two")], [text("three")], [text("four")])
        with sandbox(client=client, approval=RecordingApproval()), unittest.mock.patch.dict(
                toolset.registry.AVAILABLE_FUNCTIONS, {"list_calendars": lambda: "Calendar"}):
            messages = asked("hello there")
            agent.loop.run_agent_turn(messages)
            for request in ("what is on my calendar?", "and now list this folder", "thanks a lot for that"):
                messages.append({"role": "user", "content": request})
                agent.loop.run_agent_turn(messages)
        lists = [json.dumps(r["tools"]) for r in client.requests]
        self.assertEqual(len(lists), 5)
        self.assertNotEqual(lists[0], lists[1])
        self.assertEqual(len(set(lists[1:])), 1)


class KeepRecentTests(unittest.TestCase):
    def conversation(self, turns=6, size=400):
        out = [SYSTEM]
        for n in range(turns):
            out += [{"role": "user", "content": f"request {n} " + "q" * size}]
            out += called("read_file", '{"path": "a.txt"}', "r" * size, id=f"c{n}")
            out += [{"role": "assistant", "content": f"answer {n} " + "a" * size}]
        return out

    def config(self, home, **values):
        with open(os.path.join(home, "config.json"), "w", encoding="utf-8") as f:
            json.dump(values, f)

    def test_the_kept_part_starts_at_a_request_and_fits(self):
        messages = self.conversation()
        for keep in (0, 1, 50, 300, 400, 700, 1000, 5000, 10**9):
            start = agent.compact._recent_start(messages, keep)
            recent = messages[start:]
            if recent:
                self.assertEqual(recent[0]["role"], "user", keep)
                self.assertLessEqual(agent.cost._message_chars(recent) // 4, keep)
            self.assertGreaterEqual(start, 2)
            self.assertLessEqual(agent.cost._message_chars(recent), agent.cost._message_chars(messages[1:]) // 2, "at most the newer half")
        self.assertEqual(agent.compact._recent_start(messages, 0), len(messages))
        self.assertEqual(agent.compact._recent_start(messages, 400), len(messages) - 4)       # one request and its answer
        self.assertEqual(agent.compact._recent_start(messages, 700), len(messages) - 8)       # two

    def test_a_last_request_too_big_to_keep_is_summarized_with_the_rest(self):
        messages = self.conversation(turns=3) + [{"role": "user", "content": "x" * 40000}, {"role": "assistant", "content": "ok"}]
        self.assertEqual(agent.compact._recent_start(messages, 1000), len(messages))

    def test_short_conversations(self):
        for messages in ([SYSTEM], asked("hi"), asked("hi") + [{"role": "assistant", "content": "hello"}], asked("a", "b", "c")):
            start = agent.compact._recent_start(messages, 10**6)
            self.assertTrue(start == len(messages) or (start >= 2 and messages[start]["role"] == "user"))

    def test_how_much_is_kept_and_the_ways_to_set_it(self):
        with sandbox() as (_, home):
            self.assertEqual(agent.compact.get_keep_recent_tokens(), 12_000)
            self.config(home, compact_keep_tokens=3000)
            self.assertEqual(agent.compact.get_keep_recent_tokens(), 3000)
            self.config(home, compact_keep_tokens=0)
            self.assertEqual(agent.compact.get_keep_recent_tokens(), 0)
            for typo in ("lots", -5, True, None):
                self.config(home, compact_keep_tokens=typo)
                self.assertEqual(agent.compact.get_keep_recent_tokens(), 12_000)
            self.config(home, auto_compact_tokens=20_000)
            self.assertEqual(agent.compact.get_keep_recent_tokens(), 5000)                     # never over a quarter of the limit
            self.config(home, auto_compact_tokens=0, compact_keep_tokens=50_000)
            self.assertEqual(agent.compact.get_keep_recent_tokens(), 50_000)

    def test_the_summary_covers_the_older_part_and_the_rest_stays_word_for_word(self):
        client = ScriptedClient([text("OLDER PART")])
        messages = self.conversation()
        before = json.dumps(messages)
        with sandbox(client=client):
            out = agent.compact.compact_messages(messages, keep_tokens=700)
        self.assertEqual(json.dumps(messages), before)                               # the conversation given is not changed
        sent = client.requests[0]["messages"]
        self.assertEqual(sent[:-1], messages[:-8])
        self.assertEqual(sent[-1]["content"], agent.compact.COMPACT_INSTRUCTION)
        self.assertNotIn("request 4", json.dumps(sent))
        self.assertEqual([m["role"] for m in out[:3]], ["system", "user", "assistant"])
        self.assertTrue(out[1]["content"].startswith(agent.sessions.COMPACTED_MARK))
        self.assertIn("OLDER PART", out[1]["content"])
        self.assertIn("word for word", out[1]["content"])
        self.assertEqual(out[2]["content"], agent.sessions.COMPACTED_REPLY)
        self.assertEqual(out[3:], messages[-8:])
        self.assertTrue(all(a is b for a, b in zip(out[3:], messages[-8:])))

    def test_every_tool_result_that_is_kept_still_follows_its_call(self):
        client = ScriptedClient([text("S")])
        with sandbox(client=client):
            out = agent.compact.compact_messages(self.conversation(), keep_tokens=700)
        open_calls = set()
        for m in out:
            open_calls |= {tc["id"] for tc in m.get("tool_calls") or []}
            if m["role"] == "tool":
                self.assertIn(m["tool_call_id"], open_calls)

    def test_keeping_nothing_is_the_old_summary(self):
        client = ScriptedClient([text("ALL OF IT")])
        messages = self.conversation()
        with sandbox(client=client):
            out = agent.compact.compact_messages(messages, keep_tokens=0)
        self.assertEqual([m["role"] for m in out], ["system", "user", "assistant"])
        self.assertIn("Summary of our conversation so far", out[1]["content"])
        self.assertEqual(client.requests[0]["messages"][:-1], messages)

    def test_a_summary_of_a_summary_takes_the_old_one_in(self):
        client = ScriptedClient([text("FIRST")], [text("SECOND")])
        with sandbox(client=client):
            once = agent.compact.compact_messages(self.conversation(), keep_tokens=400)
            once += self.conversation()[1:]
            twice = agent.compact.compact_messages(once, keep_tokens=400)
        self.assertIn("FIRST", json.dumps(client.requests[1]["messages"]))
        self.assertEqual(sum(1 for m in twice if str(m.get("content")).startswith(agent.sessions.COMPACTED_MARK)), 1)
        self.assertEqual(twice[3:], once[-4:])

    def test_groups_loaded_before_a_summary_stay_loaded_after_it(self):
        """The summary's words name no tool, and the calls that loaded the groups are gone. Without the mark the
        tool list would shrink here and grow back at the next mention: a changed list for the service to read
        again in full, and a turn in which a tool in use is missing."""
        older = asked("check my inbox")[1:] + [{"role": "assistant", "content": "empty"}] \
            + asked("add a row to the tracker.xlsx")[1:] + [{"role": "assistant", "content": "done"}]
        messages = self.conversation(turns=1)[:1] + older + self.conversation(turns=4)[1:]
        loaded = agent.groups.tool_groups_for(messages)
        self.assertGreaterEqual(len(loaded), 2)
        client = ScriptedClient([text("A SUMMARY THAT NAMES NOTHING")], [text("AND AGAIN")])
        with sandbox(client=client):
            once = agent.compact.compact_messages(messages, keep_tokens=100)
            self.assertNotIn("inbox", json.dumps(once[3:]))                            # nothing kept word for word calls for them
            self.assertEqual(agent.groups.tool_groups_for(once), loaded)
            self.assertEqual(agent.groups.tools_for(once), agent.groups.tools_for(messages))   # the same list, in the same order
            twice = agent.compact.compact_messages(once + self.conversation(turns=3)[1:], keep_tokens=0)
        self.assertEqual(agent.groups.tool_groups_for(twice), loaded)                  # a summary of a summary carries them on
        self.assertEqual(twice[1][agent.cost.MARK]["groups"], loaded)
        self.assertFalse(any(agent.cost.MARK in m for m in agent.cost._wire(twice)))   # the service is not sent the mark

    def test_a_mark_names_only_groups_there_are(self):
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "hello", agent.cost.MARK: {"groups": ["no such group", 7]}}]
        self.assertEqual(agent.groups.tool_groups_for(messages), [])
        assistant = [{"role": "assistant", "content": "x", agent.cost.MARK: {"groups": list(agent.groups.TOOL_GROUPS)}}]
        self.assertEqual(agent.groups.tool_groups_for(messages[:1] + assistant), [])   # only a user message's mark counts

    def test_the_tools_sent_with_the_summary_are_the_older_parts_own(self):
        client = ScriptedClient([text("S")])
        messages = self.conversation(turns=4) + asked("check my inbox")[1:] + [{"role": "assistant", "content": "empty"}]
        with sandbox(client=client):
            out = agent.compact.compact_messages(messages, keep_tokens=100)
        self.assertEqual(out[3]["content"], "check my inbox")
        self.assertEqual(client.requests[0]["tools"], agent.groups.tools_for(messages[:-2]))
        self.assertNotIn("list_inbox", names(client.requests[0]["tools"]))
        self.assertIn("list_inbox", names(agent.groups.tools_for(out)))                       # and the kept turn keeps its group

    def test_a_long_conversation_is_summarized_before_a_request_with_its_latest_turns_kept(self):
        client = ScriptedClient([text("SUMMARY")], [text("answer")])
        with sandbox(client=client, approval=RecordingApproval()) as (_, home):
            self.config(home, auto_compact_tokens=2800)                              # keeps up to 700
            messages = self.conversation(turns=10) + [{"role": "user", "content": "the new request"}]
            agent.loop.run_agent_turn(messages)
        summary, answer = client.requests
        self.assertNotIn("request 8", json.dumps(summary["messages"]))
        self.assertNotIn("the new request", json.dumps(summary["messages"]))
        roles = [m["role"] for m in answer["messages"]]
        self.assertEqual(roles, ["system", "user", "assistant"] + ["user", "assistant", "tool", "assistant"] * 2 + ["user"])
        self.assertTrue(answer["messages"][3]["content"].startswith("request 8"))
        self.assertEqual(answer["messages"][-1]["content"], "the new request")
        self.assertLess(agent.cost._message_chars(messages[1:]) // 4, 2800 // 2)            # it does not summarize again next time

    def test_a_refusal_in_the_middle_of_a_request_still_summarizes_everything(self):
        class Refusal(Exception):
            status_code, body = 400, {"error": {"message": "prompt is too long: 250000 tokens"}}
        client = ScriptedClient(Refusal("too long"), [text("SUMMARY")], [text("carried on")])
        with sandbox(client=client, approval=RecordingApproval()):
            messages = self.conversation(turns=6) + [{"role": "user", "content": "the new request"}]
            agent.loop.run_agent_turn(messages)
        self.assertEqual([m["role"] for m in client.requests[2]["messages"]], ["system", "user", "assistant", "user"])
        self.assertIn("the new request", client.requests[2]["messages"][-1]["content"])


if __name__ == "__main__":
    unittest.main()
