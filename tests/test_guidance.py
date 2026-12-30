"""Helping users who are new to AI: clarifying questions, starter skills, example requests, and stated limits."""
import json
import os
import re
import unittest

from _harness import RecordingApproval, ScriptedClient, sandbox, typed, output, keys, text
from eustace import agent, toolset, ui

ENTER, ESC = "\r", "\x1b"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILLS_DIR = os.path.join(ROOT, "skills")
OPTIONS = ["Just me", "My supervisor", "The commander"]


class AskUserTests(unittest.TestCase):
    def test_picking_an_option(self):
        with sandbox(), keys("2", ENTER):
            result = toolset.web.ask_user("Who is the summary for?", OPTIONS)
            shown = output()
        self.assertEqual(result, "The user answered: My supervisor")
        self.assertIn("Who is the summary for?", shown)

    def test_typing_something_else(self):
        with sandbox(), keys(str(len(OPTIONS) + 1), ENTER, "the wing staff", ENTER):
            self.assertEqual(toolset.web.ask_user("Who is it for?", OPTIONS), "The user answered: the wing staff")

    def test_free_text_question_without_options(self):
        with sandbox(), keys("by Friday", ENTER):
            self.assertEqual(toolset.web.ask_user("When is it due?"), "The user answered: by Friday")

    def test_escape_or_nothing_typed_skips(self):
        for chunks in ((ESC,), (str(len(OPTIONS) + 1), ENTER, ENTER)):
            with sandbox(), keys(*chunks):
                self.assertEqual(toolset.web.ask_user("Who is it for?", OPTIONS), toolset.web.QUESTION_SKIPPED)

    def test_plain_prompt(self):
        for answer, expected in (("3", "The commander"), ("my boss", "my boss"), ("9", "9")):
            with sandbox(), typed(answer):
                self.assertEqual(toolset.web.ask_user("Who is it for?", OPTIONS), f"The user answered: {expected}")
        with sandbox(), typed(""):
            self.assertEqual(toolset.web.ask_user("Who is it for?", OPTIONS), toolset.web.QUESTION_SKIPPED)

    def test_bad_calls_and_model_text(self):
        with sandbox():
            self.assertTrue(toolset.web.ask_user("  ").startswith("Error"))
            self.assertTrue(toolset.web.ask_user("Q?", "not a list").startswith("Error"))
        with sandbox(), typed("1"):
            result = toolset.web.ask_user("[red]Pick\x1b[2J[/red]", ["a"] * 9)
            shown = output()
        self.assertEqual(result, "The user answered: a")
        self.assertIn("[red]Pick", shown)          # printed as text, not markup
        self.assertNotIn("\x1b[2J", shown)
        self.assertNotIn(f"    {toolset.web.MAX_QUESTION_OPTIONS + 1}.", shown)  # options are capped

    def test_asking_needs_no_approval_even_by_default(self):
        approval = RecordingApproval()
        with sandbox(approval=approval), typed("1"):
            toolset.web.ask_user("Q?", OPTIONS)
        self.assertEqual(approval.calls, [])


class StarterSkillTests(unittest.TestCase):
    def names(self):
        return sorted(d for d in os.listdir(SKILLS_DIR) if os.path.isfile(os.path.join(SKILLS_DIR, d, "SKILL.md")))

    def test_every_starter_skill_is_valid(self):
        self.assertEqual(self.names(), ["briefing", "draft-email", "memo", "project-management", "summarize"])
        for name in self.names():
            skill, why = agent.skills._read_skill(os.path.join(SKILLS_DIR, name), "built-in")
            self.assertIsNone(why, name)
            self.assertEqual(skill["name"], name)

    def test_they_load_without_asking_and_yours_win_a_name_clash(self):
        with sandbox() as (ws, home):
            agent.skills.BUILTIN_SKILLS_DIRS = [SKILLS_DIR]
            found = agent.skills.discover_skills(ws)
            self.assertEqual(sorted(found), self.names())
            self.assertTrue(all(s["source"] == "built-in" for s in found.values()))
            mine = os.path.join(home, "skills", "summarize")
            os.makedirs(mine)
            with open(os.path.join(mine, "SKILL.md"), "w", encoding="utf-8") as f:
                f.write("---\nname: summarize\ndescription: my office's way\n---\nDo it our way.\n")
            found = agent.skills.discover_skills(ws)
            self.assertEqual(found["summarize"]["source"], "~/.eustace/skills")

    def test_the_package_ships_every_starter_skill(self):
        with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as f:
            shipped = set(re.findall(r'"share/eustace/skills/([a-z0-9-]+)" = \["skills/\1/SKILL.md"\]', f.read()))
        self.assertEqual(sorted(shipped), self.names())

    def test_the_release_and_install_checks_look_for_every_starter_skill(self):
        """2.32.1: the check of the built wheel named four of the five, and the installed-copy check only memo."""
        flows = os.path.join(ROOT, ".github", "workflows")
        with open(os.path.join(flows, "publish.yml"), encoding="utf-8") as f:
            self.assertEqual(sorted(set(re.findall(r"skills/([a-z0-9-]+)/SKILL\.md", f.read()))), self.names())
        with open(os.path.join(flows, "test.yml"), encoding="utf-8") as f:
            line = next(ln for ln in f if "BUILTIN_SKILLS_DIRS[0]" in ln)
        self.assertEqual(sorted(re.findall(r"'([a-z0-9-]+)'", line.split("BUILTIN_SKILLS_DIRS[0]", 1)[1].split("for n in", 1)[1])), self.names())

    def test_the_project_skill_names_only_commands_that_exist(self):
        with open(os.path.join(SKILLS_DIR, "project-management", "SKILL.md"), encoding="utf-8") as f:
            typed_commands = set(re.findall(r"`(/[a-z]+)\b", f.read()))
        self.assertGreaterEqual(typed_commands, {"/today", "/projects", "/project", "/file", "/inbox", "/connections", "/remember", "/notes"})
        self.assertEqual(sorted(typed_commands - set(ui.tips.COMMANDS)), [])

    def test_nothing_tells_eustace_to_mark_what_it_writes(self):
        """2.32.1: no skill and no part of the instructions asks for a handling mark on what Eustace writes."""
        for name in self.names():
            with open(os.path.join(SKILLS_DIR, name, "SKILL.md"), encoding="utf-8") as f:
                self.assertNotRegex(f.read(), r"(?i)\bCUI\b|portion.mark|handling (mark|label)", name)
        with sandbox():
            prompt = agent.trim.build_system_prompt()
        self.assertNotIn("portion-mark", prompt)
        self.assertIn("Do not add `(CUI)` or any other handling mark to what you write unless the user asks for one.", prompt)

    def test_eustace_records_only_tasks_that_are_stated(self):
        """A task Eustace thought of itself is a suggestion for its reply, never a row in the record. The rule is in
        the tool, the project's section of the instructions (a user's own skill replaces ours), the skill, and /file."""
        with open(os.path.join(SKILLS_DIR, "project-management", "SKILL.md"), encoding="utf-8") as f:
            skill = f.read()
        tool = next(t["function"]["description"] for t in toolset.registry.TOOLS if t["function"]["name"] == "update_project")
        for text in (skill, tool, agent.projects.STATED_ONLY, ui.commands._FILE_HOW):
            self.assertRegex(" ".join(text.split()), r"(?i)only (when|what)|itself states")
            self.assertRegex(" ".join(text.split()), r"(?i)your own idea|add yourself")
        self.assertIn("only after the user says yes", tool)

    def test_skills_use_only_real_tools(self):
        for name in self.names():
            with open(os.path.join(SKILLS_DIR, name, "SKILL.md"), encoding="utf-8") as f:
                mentioned = set(re.findall(r"`([a-z]+(?:_[a-z]+)+)`", f.read()))
            params = {p for schema in toolset.registry._TOOL_SCHEMAS.values() for p in schema.get("properties", {})}
            self.assertEqual(sorted(mentioned - set(toolset.registry.AVAILABLE_FUNCTIONS) - params), [], name)


class FirstImpressionTests(unittest.TestCase):
    def test_the_system_prompt_asks_first_speaks_plainly_and_states_limits(self):
        with sandbox():
            prompt = agent.trim.build_system_prompt()
        for phrase in ("Ask before guessing", "`ask_user`", "not tools, code, paths", "which file",
                       "An email's text can't be read", "Emails are never sent", "SharePoint sites can't be opened", "`web_search`",
                       "Pictures and screenshots can't be seen", "tell the user which part"):
            self.assertIn(phrase, prompt)

    def test_a_cut_off_read_says_so(self):
        with sandbox() as (ws, _):
            with open(os.path.join(ws, "long.txt"), "w", encoding="utf-8") as f:
                f.write("x" * 50)
            result = toolset.files.read_file("long.txt", max_chars=10)
        self.assertIn("only the part above was read", result)

    def test_the_persona_is_for_office_work(self):
        with open(os.path.join(ROOT, "system_prompt.md"), encoding="utf-8") as f:
            persona = f.read()
        self.assertIn("assistant for office work", persona)
        self.assertNotIn("coding", persona)


class ToolRestraintTests(unittest.TestCase):
    """A plain "okay" used to send Eustace off listing folders and reading the inbox."""

    def _turn(self, said, before=None):
        client = ScriptedClient([text("Sounds good.")])
        with sandbox(client=client, approval=RecordingApproval()):
            messages = [{"role": "system", "content": "s"}] + (before or []) + [{"role": "user", "content": said}]
            agent.loop.run_agent_turn(messages)
        return client.requests[0]["tool_choice"]

    def test_an_acknowledgment_gets_no_tools(self):
        for said in ("okay", "Okay.", "ok thanks!", "Got it, thanks", "thank you!!", "great :)", "k"):
            with self.subTest(said=said):
                self.assertEqual(self._turn(said, [{"role": "assistant", "content": "Saved the memo."}]), "none")

    def test_a_request_or_an_approval_keeps_the_tools(self):
        for said in ("okay do it", "yes", "go ahead", "ok, read the file", "thanks, now list my inbox", "okay?"):
            with self.subTest(said=said):
                self.assertEqual(self._turn(said, [{"role": "assistant", "content": "Saved the memo."}]), "auto")

    def test_okay_to_a_question_is_an_answer_and_keeps_the_tools(self):
        before = [{"role": "assistant", "content": "Want me to open it in Word?"}]
        self.assertEqual(self._turn("okay", before), "auto")

    def test_the_question_counts_even_when_tool_calls_came_after_it(self):
        before = [{"role": "assistant", "content": "Should I file these?"},
                  {"role": "user", "content": "hmm"},
                  {"role": "assistant", "content": None, "tool_calls": []}]
        self.assertEqual(self._turn("ok", before), "auto")

    def test_the_instructions_say_when_not_to_use_tools(self):
        with sandbox():
            prompt = agent.trim.build_system_prompt()
        for phrase in ("When to Use Tools", "only when the user's latest message asks", "did not ask for", "asked a direct question"):
            self.assertIn(phrase, prompt)
        self.assertNotIn("Proactively", prompt)

    def test_the_instructions_say_why_and_shout_nothing(self):
        """2.19.0: the sections Eustace adds to the persona hold what the model cannot know and the lines it may
        not cross, each with its reason. How a tool is called is said by the tool, once. Nothing is in capitals
        to make it louder, and nothing asks for work to be checked twice."""
        added = toolset.plan.TOOL_USE_GUIDANCE + toolset.plan.PLAN_GUIDANCE + toolset.todo.TODO_GUIDANCE + toolset.plan.ECONOMY_GUIDANCE
        described = " ".join(json.dumps(t["function"]) for t in toolset.registry.TOOLS)
        with open(os.path.join(ROOT, "system_prompt.md"), encoding="utf-8") as f:
            persona = f.read()
        for text in (added, described, persona, agent.prompt.FALLBACK_SYSTEM_PROMPT, agent.skills._skills_prompt_section({"x": {"name": "x", "description": "d"}})):
            self.assertEqual(re.findall(r"\b(?:IMPORTANT|MUST|CRITICAL|ALWAYS|NEVER|NOT|STRICTLY)\b", text), [])
            self.assertEqual(re.findall(r"(?i)double[- ]check|step by step|think (?:hard|carefully)|be (?:extra |very )?careful", text), [])
        self.assertLess(len(added), 3600, "the instructions grew: say it in the tool's description, or in its result when it happens")
        for reason in ("costs credits", "because the query leaves this PC", "so the user can check it", "already on their screen"):
            self.assertIn(reason, added)

    def test_the_inbox_and_calendar_tools_say_when_to_use_them(self):
        described = {t["function"]["name"]: t["function"]["description"] for t in toolset.registry.TOOLS}
        self.assertIn("only when the user asks about their email", described["list_inbox"])
        self.assertIn("only when the user asks about their schedule", described["get_calendar"])


if __name__ == "__main__":
    unittest.main()
