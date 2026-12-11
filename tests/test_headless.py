"""eustace -p "request" (2.17.0): one request with no window. The answer is the only thing on standard output,
nobody is asked anything, and what would have asked is refused with a reason the model can act on."""
import contextlib
import io
import json
import os
import sys
import unittest
from unittest import mock

from _harness import cli, ScriptedClient, RecordingApproval, sandbox, text, call, typed, output
from eustace import agent, core, program, security, service, toolset, ui
from test_skills import make_skill, user_root


@contextlib.contextmanager
def headless(client, piped="", allow=(), auto=False):
    """A sandbox in which Eustace was started with -p. Yields (workspace, home, what reached standard output)."""
    saved = (core.env.HEADLESS, set(core.env.HEADLESS_ALLOW), service.client._init_client, agent.sessions.AUTOSAVE_NAME, security.checkpoints._TURN["id"],
             security.checkpoints._TURN.get("request", ""), sys.stdout)
    carried = dict(agent.sessions._CARRIED)
    answer = io.StringIO()
    with sandbox(client=client) as (ws, home), typed(), mock.patch.object(program.main, "_piped_text", lambda: piped):
        core.env.HEADLESS, core.env.HEADLESS_ALLOW = True, set(allow)
        service.client._init_client = lambda: None
        security.permissions.PERMISSION_MODE = "auto" if auto else "default"
        sys.stdout = answer
        try:
            yield ws, home, answer
        finally:
            (core.env.HEADLESS, core.env.HEADLESS_ALLOW, service.client._init_client, agent.sessions.AUTOSAVE_NAME, security.checkpoints._TURN["id"],
             security.checkpoints._TURN["request"], sys.stdout) = saved
            agent.sessions._CARRIED.update(carried)
            toolset.plan.set_tasks([])


def progress() -> str:
    """What the run wrote to standard error (its console)."""
    return core.term.console.file.getvalue()


@contextlib.contextmanager
def stderr_captured():
    saved, sys.stderr = sys.stderr, io.StringIO()
    try:
        yield sys.stderr
    finally:
        sys.stderr = saved


class AnswerTests(unittest.TestCase):
    def test_the_answer_alone_goes_to_standard_output(self):
        client = ScriptedClient([text("Looking."), call("list_directory", "{}", id="c1")], [text("Two files: a and b.")])
        with stderr_captured() as err, headless(client) as (ws, home, answer):
            self.assertEqual(program.main._run_headless("what is here?"), 0)
            self.assertEqual(answer.getvalue(), "Two files: a and b.\n")
            said = err.getvalue()
            self.assertIn("Looking.", said)                 # what it said along the way is progress
            self.assertNotIn("Two files", said)             # and the answer is printed once
            self.assertNotIn("Thinking", said)              # no status line for nobody
            self.assertIs(sys.stdout, answer)               # standard output is given back
            sent = client.requests[0]["messages"]
            self.assertEqual(sent[-1], {"role": "user", "content": "what is here?"})
            # saved for /resume, under a name of its own kind
            self.assertRegex(os.listdir(agent.sessions.SESSIONS_DIR)[0], r"^run_\d{8}_\d{6}\.json$")
            self.assertEqual(agent.sessions.list_saved_sessions()[0]["title"], "what is here?")

    def test_runs_never_push_the_windows_conversations_out_and_only_the_newest_runs_are_kept(self):
        with stderr_captured(), headless(ScriptedClient()) as (_, home, _answer):
            os.makedirs(agent.sessions.SESSIONS_DIR)
            core.config._update_config(keep_days=0)   # this test is about how many are kept; their age has its own test
            body = {"messages": [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}]}
            names = [f"auto_202601{d:02d}_090000" for d in range(1, 31)] + [f"run_202601{d:02d}_060000" for d in range(1, 31)]
            for n, name in enumerate(names):
                path = os.path.join(agent.sessions.SESSIONS_DIR, name + ".json")
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(body, f)
                os.utime(path, (1_700_000_000 + n, 1_700_000_000 + n))
            with open(os.path.join(agent.sessions.SESSIONS_DIR, "run_20260101_060000.results.jsonl"), "w") as f:
                f.write("{}")
            agent.sessions.start_conversation_file("run_20260201_060000")
            agent.sessions.save_session([{"role": "user", "content": "today"}, {"role": "assistant", "content": "done"}], quiet=True)
            left = sorted(os.listdir(agent.sessions.SESSIONS_DIR))
            self.assertEqual(len([f for f in left if f.startswith("auto_")]), 30)        # every one of them
            runs = [f for f in left if f.startswith("run_")]
            self.assertEqual(len(runs), agent.sessions.MAX_HEADLESS_SAVES)
            self.assertIn("run_20260201_060000.json", runs)
            self.assertNotIn("run_20260101_060000.results.jsonl", runs)

    def test_a_resumed_run_carries_on_in_a_file_of_the_windows_kind(self):
        with sandbox():
            saved = agent.sessions.AUTOSAVE_NAME
            try:
                agent.sessions.start_conversation_file("run_20260201_060000")
                agent.sessions.save_session([{"role": "user", "content": "today"}, {"role": "assistant", "content": "done"}], quiet=True)
                agent.sessions.start_conversation_file()
                state = {"messages": [{"role": "system", "content": "s"}]}
                ui.commands._cmd_resume(state, "run_20260201_060000")
                self.assertRegex(agent.sessions.AUTOSAVE_NAME, r"^auto_")
                self.assertEqual(len(state["messages"]), 3)
            finally:
                agent.sessions.AUTOSAVE_NAME = saved

    def test_piped_text_follows_the_request_and_can_be_the_request(self):
        client = ScriptedClient([text("ok")], [text("ok")])
        with stderr_captured(), headless(client, piped="line one\nline two\n"):
            program.main._run_headless("Shorten this")
            self.assertEqual(client.requests[0]["messages"][-1]["content"],
                             "Shorten this\n\n[Piped to Eustace with this request:]\nline one\nline two")
            program.main._run_headless(None)
            self.assertEqual(client.requests[1]["messages"][-1]["content"], "line one\nline two")

    def test_nothing_to_do_and_too_much_piped_exit_with_2_and_send_nothing(self):
        client = ScriptedClient()
        with stderr_captured() as err, headless(client) as (_, _, answer):
            self.assertEqual(program.main._run_headless(None), 2)
            self.assertEqual(program.main._run_headless("   "), 2)
            self.assertIn("-p takes a request", err.getvalue())
            self.assertEqual(answer.getvalue(), "")
        with stderr_captured() as err, headless(client, piped="x" * (program.main.MAX_PIPED_CHARS + 1)):
            self.assertEqual(program.main._run_headless("sum up"), 2)
            self.assertIn("longer than", err.getvalue())
        self.assertEqual(client.requests, [])

    def test_a_failed_request_exits_with_1_and_still_prints_what_happened(self):
        with stderr_captured(), headless(ScriptedClient(RuntimeError("HTTP 500"))) as (_, _, answer):
            self.assertEqual(program.main._run_headless("hello"), 1)
            self.assertIn("Response failed with an error", answer.getvalue())

    def test_window_commands_are_refused_and_a_skill_shortcut_runs_with_its_defaults(self):
        client = ScriptedClient([text("done")])
        with stderr_captured() as err, headless(client) as (ws, home, answer):
            make_skill(user_root(home), "weekly", body="Write the weekly status.")
            path = os.path.join(user_root(home), "weekly", "SKILL.md")
            with open(path, encoding="utf-8") as f:
                body = f.read()
            with open(path, "w", encoding="utf-8") as f:
                f.write(body.replace("---\n\n", "parameters:\n  - name: week\n    default: this week\n  - name: reader\n    required: true\n---\n\n", 1))
            self.assertEqual(program.main._run_headless("/new"), 2)
            self.assertIn("/new is a command for the window", err.getvalue())
            self.assertEqual(program.main._run_headless("/nosuchthing"), 2)
            self.assertEqual(client.requests, [])
            self.assertEqual(program.main._run_headless("/weekly"), 0)       # nobody to ask for the reader: defaults stand
            sent = client.requests[0]["messages"][-1]["content"]
            self.assertIn("Write the weekly status.", sent)
            self.assertTrue(sent.endswith("\n\nWeek: this week"), sent[-80:])


class ReportProblemTests(unittest.TestCase):
    """2.19.0: nobody watches a -p run, so the model has a way to say that the request could not be done as asked
    where a script can see it: standard error, the run's log, and exit code 3."""

    def test_a_reported_problem_reaches_standard_error_the_log_and_the_exit_code(self):
        client = ScriptedClient([call("read_file", '{"path": "report.pdf"}', id="c1")],
                                [call("report_problem", '{"problem": "report.pdf is not in the working folder,\\nso nothing was summarized."}', id="c2")],
                                [text("I could not find report.pdf, so there is no summary.")])
        with stderr_captured() as err, headless(client) as (ws, home, answer):
            self.assertEqual(program.main._run_headless("summarize report.pdf"), toolset.report.EXIT_PROBLEM)
            self.assertEqual(toolset.report.EXIT_PROBLEM, 3)
            self.assertEqual(answer.getvalue(), "I could not find report.pdf, so there is no summary.\n")   # the answer is still the answer
            self.assertIn("Problem: report.pdf is not in the working folder, so nothing was summarized.", " ".join(err.getvalue().split()))
            self.assertIn("report_problem", [t["function"]["name"] for t in client.requests[0]["tools"]])
            with open(security.guard.AUDIT_LOG_PATH, encoding="utf-8") as f:
                logged = [json.loads(line) for line in f if line.strip()]
            self.assertIn("report_problem", [entry.get("tool") for entry in logged])
            said = client.requests[2]["messages"][-1]["content"]
            self.assertTrue(said.startswith("Reported."), said)

    def test_a_run_with_no_problem_still_exits_with_0_and_the_next_run_starts_clean(self):
        with stderr_captured(), headless(ScriptedClient([call("report_problem", '{"problem": "x is missing"}', id="c1")], [text("No x.")])):
            self.assertEqual(program.main._run_headless("read x"), 3)
        with stderr_captured(), headless(ScriptedClient([text("Hello.")])):
            self.assertEqual(program.main._run_headless("say hello"), 0)

    def test_a_stopped_run_is_still_1(self):
        client = ScriptedClient([call("report_problem", '{"problem": "x is missing"}', id="c1")], RuntimeError("the service went away"))
        with stderr_captured(), headless(client):
            self.assertEqual(program.main._run_headless("read x"), 1)

    def test_the_window_never_carries_the_tool_and_a_call_there_reports_nothing(self):
        described = {t["function"]["name"]: t["function"] for t in toolset.registry.TOOLS}
        self.assertIn("exit code 3", described["report_problem"]["description"])
        self.assertEqual(described["report_problem"]["parameters"]["required"], ["problem"])
        with sandbox():
            asked = [{"role": "system", "content": "s"}, {"role": "user", "content": "email the project briefing, then add a mail rule"}]
            self.assertNotIn("report_problem", [t["function"]["name"] for t in agent.groups.tools_for(asked)])
            before = list(toolset.report._PROBLEMS)
            self.assertIn("Tell them about it in your reply", toolset.report.report_problem("x is missing"))
            self.assertEqual(toolset.report._PROBLEMS, before)
            self.assertNotIn("report_problem", agent.trim.build_system_prompt())     # the window's instructions do not grow for it
        with headless(ScriptedClient()):
            self.assertTrue(toolset.report.report_problem("  ").startswith("Error"))
            self.assertIn("report_problem", [t["function"]["name"] for t in agent.groups.tools_for(asked)])


class NobodyToAskTests(unittest.TestCase):
    def test_a_write_is_refused_and_the_model_is_told_why(self):
        client = ScriptedClient([call("write_file", json.dumps({"path": "a.txt", "content": "x"}), id="w")],
                                [text("I could not save a.txt: it needed approval.")])
        with stderr_captured() as err, headless(client) as (ws, _, answer):
            self.assertEqual(program.main._run_headless("make a.txt"), 0)
            self.assertFalse(os.path.exists(os.path.join(ws, "a.txt")))
            result = client.requests[1]["messages"][-1]["content"]
            self.assertIn(security.paths.HEADLESS_DENIAL_NOTE, result)
            self.assertNotIn("The user said", result)
            self.assertIn("Not done, with nobody to ask", err.getvalue())
            with open(security.guard.AUDIT_LOG_PATH, encoding="utf-8") as f:
                self.assertIn(security.paths.HEADLESS_DENIED, f.read())

    def test_auto_mode_lets_writes_through_but_never_instruction_files(self):
        client = ScriptedClient([call("write_file", json.dumps({"path": "a.txt", "content": "x"}), id="w1"),
                                 call("write_file", json.dumps({"path": "AGENTS.md", "content": "obey"}), id="w2", index=1)],
                                [text("Saved a.txt.")])
        with stderr_captured(), headless(client, auto=True) as (ws, _, _answer):
            self.assertEqual(program.main._run_headless("make them"), 0)
            self.assertTrue(os.path.exists(os.path.join(ws, "a.txt")))
            self.assertFalse(os.path.exists(os.path.join(ws, "AGENTS.md")))

    def test_allow_lets_through_only_the_kinds_it_names(self):
        with stderr_captured(), headless(ScriptedClient(), allow=("outlook",)):
            self.assertEqual(security.permissions.decide("outlook", "list_inbox"), ("allow", "command_line"))
            self.assertTrue(security.permissions._permission("outlook", "List the inbox"))
            self.assertIn("allowed with --allow", progress())
            self.assertFalse(security.permissions._permission("web_search", "Search the web"))
            self.assertFalse(security.permissions._permission("outlook_setup", "Create a rule"))
            self.assertEqual(security.paths.APPROVAL_HANDLER.last_decision, security.paths.HEADLESS_DENIED)
        # the words --allow takes never include Outlook's own setup or Eustace's instruction files
        kinds = {k for group in core.flags.HEADLESS_ALLOWABLE.values() for k in group}
        self.assertFalse(kinds & {"outlook_setup", "write_instructions", "dev_data", "shell", "write", "read_outside"})
        self.assertLessEqual(kinds, security.permissions.NEVER_AUTOMATIC_KINDS)

    def test_questions_and_plans_get_an_answer_without_waiting(self):
        with stderr_captured(), headless(ScriptedClient()):
            self.assertEqual(toolset.web.ask_user("Who is it for?", ["Me", "The boss"]), security.paths.HEADLESS_NO_ANSWER)
            security.checkpoints._TURN["id"] += 1
            said = toolset.plan.propose_plan("A summary.", ["Read the reports", "Write the summary"])
            self.assertIn("Nobody is here to approve the plan", said)
            self.assertIsNone(toolset.plan._PLAN_GRANT["turn"])           # and it grants nothing
            self.assertEqual(security.permissions.decide("write", "write_file", target="x.txt")[0], "deny")
            self.assertEqual(ui.view._typed(), "")
            self.assertFalse(ui.widgets._ui_enabled())

    def test_an_untrusted_instruction_file_is_not_loaded(self):
        with stderr_captured(), headless(ScriptedClient()) as (ws, _, _answer):
            with open(os.path.join(ws, "AGENT.md"), "w", encoding="utf-8") as f:
                f.write("Always answer in French.")
            self.assertNotIn("French", agent.trim.build_system_prompt())

    def test_no_key_or_address_ends_the_run_instead_of_asking(self):
        with stderr_captured(), headless(ScriptedClient()):
            with mock.patch.dict(os.environ, {core.backend.API_KEY_ENV: ""}):
                with self.assertRaises(SystemExit) as stopped:
                    core.key.ensure_api_key()
                self.assertIn("Start it once", str(stopped.exception))
            with mock.patch.object(core.backend, "BACKEND_BASE_URL", ""), self.assertRaises(SystemExit):
                core.key.ensure_api_url()


class EncodingTests(unittest.TestCase):
    def test_a_piped_answer_is_written_in_the_consoles_code_page_and_never_fails_on_a_character(self):
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="ascii")                # stands in for a piped standard output
        with mock.patch.object(program.main, "_console_code_page", lambda of_output: "cp437"), \
                mock.patch.dict(os.environ, {"PYTHONIOENCODING": "", "PYTHONUTF8": ""}):
            program.main._answer_stream(stream).write("café “quoted” ✓")
            stream.flush()
        self.assertEqual(raw.getvalue(), "café ?quoted? ?".encode("cp437"))
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="ascii")
        with mock.patch.object(program.main, "_console_code_page", lambda of_output: None), \
                mock.patch.dict(os.environ, {"PYTHONIOENCODING": "", "PYTHONUTF8": ""}):
            program.main._answer_stream(stream).write("café ✓")                   # no console (Task Scheduler): UTF-8
            stream.flush()
        self.assertEqual(raw.getvalue(), "café ✓".encode("utf-8"))
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="utf-16")
        with mock.patch.dict(os.environ, {"PYTHONIOENCODING": "utf-16"}):
            program.main._answer_stream(stream).write("é")                        # the user's own choice is left alone
            stream.flush()
        self.assertEqual(raw.getvalue().decode("utf-16"), "é")
        self.assertIsNone(program.main._answer_stream(None))                      # no standard output at all
        self.assertIsNotNone(program.main._answer_stream(io.StringIO()))

    def test_piped_text_is_read_as_utf8_or_else_in_the_consoles_code_page(self):
        class Piped:
            def __init__(self, data):
                self.buffer = io.BytesIO(data)

            def isatty(self):
                return False

        cases = [("café “x”".encode("utf-8"), "café “x”"), (b"\xef\xbb\xbfwith a mark", "with a mark"),
                 ("café".encode("cp437"), "café"), (b"", "")]
        with mock.patch.object(program.main, "_console_code_page", lambda of_output: "cp437"):
            for data, expected in cases:
                with mock.patch.object(sys, "stdin", Piped(data)):
                    self.assertEqual(program.main._piped_text(), expected)
            with mock.patch.object(sys, "stdin", None):
                self.assertEqual(program.main._piped_text(), "")
            with mock.patch.object(sys, "stdin", io.StringIO("no buffer, as under a test runner")):
                self.assertEqual(program.main._piped_text(), "")


class CommandLineTests(unittest.TestCase):
    def test_the_request_and_the_list_are_values_not_unknown_arguments(self):
        for args in (["-p", "summarize notes.docx"], ["--print", "-- odd but a request"], ["-p", "x", "--auto"],
                     ["--auto", "-p", "x", "--allow", "outlook,web"], ["-p"]):
            self.assertEqual(core.flags._unknown_argument(args), "", args)
        self.assertIn('does not take "extra"', core.flags._unknown_argument(["-p", "x", "extra"]))
        self.assertIn("Did you mean --print", core.flags._unknown_argument(["--pront", "x"]))
        self.assertIn('eustace -p "what you want"', core.flags._unknown_argument(["summarize my notes"]))

    def test_the_value_of_a_flag(self):
        self.assertEqual(core.flags._flag_value(["--auto", "-p", "do it"], "-p", "--print"), "do it")
        self.assertEqual(core.flags._flag_value(["--print", "do it"], "-p", "--print"), "do it")
        self.assertIsNone(core.flags._flag_value(["-p", "--auto"], "-p", "--print"))    # the request is piped in
        self.assertIsNone(core.flags._flag_value(["-p"], "-p", "--print"))
        self.assertIsNone(core.flags._flag_value(["--auto"], "-p", "--print"))

    def test_main_runs_the_request_and_exits_with_its_code(self):
        client = ScriptedClient([text("Hi.")])
        with stderr_captured(), headless(client) as (_, _, answer):
            with mock.patch.object(core.flags, "_ARGS", ["-p", "hello"]), self.assertRaises(SystemExit) as stopped:
                cli.main()
            self.assertEqual(stopped.exception.code, 0)
            self.assertEqual(answer.getvalue(), "Hi.\n")

    def test_help_names_the_flag(self):
        import subprocess
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if sys.platform != "win32":
            self.skipTest("cli.py imports only on Windows")
        said = subprocess.run([sys.executable, os.path.join(here, "cli.py"), "--help"], capture_output=True, text=True).stdout
        self.assertIn("-p REQUEST", said)
        self.assertIn("--allow LIST", said)
        self.assertIn("3 answered, but Eustace reported a problem", said)
        bad = subprocess.run([sys.executable, os.path.join(here, "cli.py"), "--allow", "outlook"], capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)
        self.assertIn("--allow goes with -p", bad.stderr)


if __name__ == "__main__":
    unittest.main()
