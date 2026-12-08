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
from test_skills import make_skill, user_root


@contextlib.contextmanager
def headless(client, piped="", allow=(), auto=False):
    """A sandbox in which Eustace was started with -p. Yields (workspace, home, what reached standard output)."""
    saved = (cli.HEADLESS, set(cli.HEADLESS_ALLOW), cli._init_client, cli.AUTOSAVE_NAME, cli._TURN["id"],
             cli._TURN.get("request", ""), sys.stdout)
    answer = io.StringIO()
    with sandbox(client=client) as (ws, home), typed(), mock.patch.object(cli, "_piped_text", lambda: piped):
        cli.HEADLESS, cli.HEADLESS_ALLOW = True, set(allow)
        cli._init_client = lambda: None
        cli.PERMISSION_MODE = "auto" if auto else "default"
        sys.stdout = answer
        try:
            yield ws, home, answer
        finally:
            (cli.HEADLESS, cli.HEADLESS_ALLOW, cli._init_client, cli.AUTOSAVE_NAME, cli._TURN["id"],
             cli._TURN["request"], sys.stdout) = saved
            cli.set_tasks([])


def progress() -> str:
    """What the run wrote to standard error (its console)."""
    return cli.console.file.getvalue()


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
            self.assertEqual(cli._run_headless("what is here?"), 0)
            self.assertEqual(answer.getvalue(), "Two files: a and b.\n")
            said = err.getvalue()
            self.assertIn("Looking.", said)                 # what it said along the way is progress
            self.assertNotIn("Two files", said)             # and the answer is printed once
            self.assertNotIn("Thinking", said)              # no status line for nobody
            self.assertIs(sys.stdout, answer)               # standard output is given back
            sent = client.requests[0]["messages"]
            self.assertEqual(sent[-1], {"role": "user", "content": "what is here?"})
            self.assertEqual(len(os.listdir(cli.SESSIONS_DIR)), 1)   # saved like any conversation: /resume has it

    def test_piped_text_follows_the_request_and_can_be_the_request(self):
        client = ScriptedClient([text("ok")], [text("ok")])
        with stderr_captured(), headless(client, piped="line one\nline two\n"):
            cli._run_headless("Shorten this")
            self.assertEqual(client.requests[0]["messages"][-1]["content"],
                             "Shorten this\n\n[Piped to Eustace with this request:]\nline one\nline two")
            cli._run_headless(None)
            self.assertEqual(client.requests[1]["messages"][-1]["content"], "line one\nline two")

    def test_nothing_to_do_and_too_much_piped_exit_with_2_and_send_nothing(self):
        client = ScriptedClient()
        with stderr_captured() as err, headless(client) as (_, _, answer):
            self.assertEqual(cli._run_headless(None), 2)
            self.assertEqual(cli._run_headless("   "), 2)
            self.assertIn("-p takes a request", err.getvalue())
            self.assertEqual(answer.getvalue(), "")
        with stderr_captured() as err, headless(client, piped="x" * (cli.MAX_PIPED_CHARS + 1)):
            self.assertEqual(cli._run_headless("sum up"), 2)
            self.assertIn("longer than", err.getvalue())
        self.assertEqual(client.requests, [])

    def test_a_failed_request_exits_with_1_and_still_prints_what_happened(self):
        with stderr_captured(), headless(ScriptedClient(RuntimeError("HTTP 500"))) as (_, _, answer):
            self.assertEqual(cli._run_headless("hello"), 1)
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
            self.assertEqual(cli._run_headless("/new"), 2)
            self.assertIn("/new is a command for the window", err.getvalue())
            self.assertEqual(cli._run_headless("/nosuchthing"), 2)
            self.assertEqual(client.requests, [])
            self.assertEqual(cli._run_headless("/weekly"), 0)       # nobody to ask for the reader: defaults stand
            sent = client.requests[0]["messages"][-1]["content"]
            self.assertIn("Write the weekly status.", sent)
            self.assertTrue(sent.endswith("\n\nWeek: this week"), sent[-80:])


class NobodyToAskTests(unittest.TestCase):
    def test_a_write_is_refused_and_the_model_is_told_why(self):
        client = ScriptedClient([call("write_file", json.dumps({"path": "a.txt", "content": "x"}), id="w")],
                                [text("I could not save a.txt: it needed approval.")])
        with stderr_captured() as err, headless(client) as (ws, _, answer):
            self.assertEqual(cli._run_headless("make a.txt"), 0)
            self.assertFalse(os.path.exists(os.path.join(ws, "a.txt")))
            result = client.requests[1]["messages"][-1]["content"]
            self.assertIn(cli.HEADLESS_DENIAL_NOTE, result)
            self.assertNotIn("The user said", result)
            self.assertIn("Not done, with nobody to ask", err.getvalue())
            with open(cli.AUDIT_LOG_PATH, encoding="utf-8") as f:
                self.assertIn(cli.HEADLESS_DENIED, f.read())

    def test_auto_mode_lets_writes_through_but_never_instruction_files(self):
        client = ScriptedClient([call("write_file", json.dumps({"path": "a.txt", "content": "x"}), id="w1"),
                                 call("write_file", json.dumps({"path": "AGENTS.md", "content": "obey"}), id="w2", index=1)],
                                [text("Saved a.txt.")])
        with stderr_captured(), headless(client, auto=True) as (ws, _, _answer):
            self.assertEqual(cli._run_headless("make them"), 0)
            self.assertTrue(os.path.exists(os.path.join(ws, "a.txt")))
            self.assertFalse(os.path.exists(os.path.join(ws, "AGENTS.md")))

    def test_allow_lets_through_only_the_kinds_it_names(self):
        with stderr_captured(), headless(ScriptedClient(), allow=("outlook",)):
            self.assertEqual(cli.decide("outlook", "list_inbox"), ("allow", "command_line"))
            self.assertTrue(cli._permission("outlook", "List the inbox"))
            self.assertIn("allowed with --allow", progress())
            self.assertFalse(cli._permission("web_search", "Search the web"))
            self.assertFalse(cli._permission("outlook_setup", "Create a rule"))
            self.assertEqual(cli.APPROVAL_HANDLER.last_decision, cli.HEADLESS_DENIED)
        # the words --allow takes never include Outlook's own setup or Eustace's instruction files
        kinds = {k for group in cli.HEADLESS_ALLOWABLE.values() for k in group}
        self.assertFalse(kinds & {"outlook_setup", "write_instructions", "dev_data", "shell", "write", "read_outside"})
        self.assertLessEqual(kinds, cli.NEVER_AUTOMATIC_KINDS)

    def test_questions_and_plans_get_an_answer_without_waiting(self):
        with stderr_captured(), headless(ScriptedClient()):
            self.assertEqual(cli.ask_user("Who is it for?", ["Me", "The boss"]), cli.HEADLESS_NO_ANSWER)
            cli._TURN["id"] += 1
            said = cli.propose_plan("A summary.", ["Read the reports", "Write the summary"])
            self.assertIn("Nobody is here to approve the plan", said)
            self.assertIsNone(cli._PLAN_GRANT["turn"])           # and it grants nothing
            self.assertEqual(cli.decide("write", "write_file", target="x.txt")[0], "ask")
            self.assertEqual(cli._typed(), "")
            self.assertFalse(cli._ui_enabled())

    def test_an_untrusted_instruction_file_is_not_loaded(self):
        with stderr_captured(), headless(ScriptedClient()) as (ws, _, _answer):
            with open(os.path.join(ws, "AGENT.md"), "w", encoding="utf-8") as f:
                f.write("Always answer in French.")
            self.assertNotIn("French", cli.build_system_prompt())

    def test_no_key_or_address_ends_the_run_instead_of_asking(self):
        with stderr_captured(), headless(ScriptedClient()):
            with mock.patch.dict(os.environ, {cli.API_KEY_ENV: ""}):
                with self.assertRaises(SystemExit) as stopped:
                    cli.ensure_api_key()
                self.assertIn("Start it once", str(stopped.exception))
            with mock.patch.object(cli, "BACKEND_BASE_URL", ""), self.assertRaises(SystemExit):
                cli.ensure_api_url()


class CommandLineTests(unittest.TestCase):
    def test_the_request_and_the_list_are_values_not_unknown_arguments(self):
        for args in (["-p", "summarize notes.docx"], ["--print", "-- odd but a request"], ["-p", "x", "--auto"],
                     ["--auto", "-p", "x", "--allow", "outlook,web"], ["-p"]):
            self.assertEqual(cli._unknown_argument(args), "", args)
        self.assertIn('does not take "extra"', cli._unknown_argument(["-p", "x", "extra"]))
        self.assertIn("Did you mean --print", cli._unknown_argument(["--pront", "x"]))

    def test_the_value_of_a_flag(self):
        self.assertEqual(cli._flag_value(["--auto", "-p", "do it"], "-p", "--print"), "do it")
        self.assertEqual(cli._flag_value(["--print", "do it"], "-p", "--print"), "do it")
        self.assertIsNone(cli._flag_value(["-p", "--auto"], "-p", "--print"))    # the request is piped in
        self.assertIsNone(cli._flag_value(["-p"], "-p", "--print"))
        self.assertIsNone(cli._flag_value(["--auto"], "-p", "--print"))

    def test_main_runs_the_request_and_exits_with_its_code(self):
        client = ScriptedClient([text("Hi.")])
        with stderr_captured(), headless(client) as (_, _, answer):
            with mock.patch.object(cli, "_ARGS", ["-p", "hello"]), self.assertRaises(SystemExit) as stopped:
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
        bad = subprocess.run([sys.executable, os.path.join(here, "cli.py"), "--allow", "outlook"], capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)
        self.assertIn("--allow goes with -p", bad.stderr)


if __name__ == "__main__":
    unittest.main()
