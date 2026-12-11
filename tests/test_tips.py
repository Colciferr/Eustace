"""A short start screen, and the features taught elsewhere. /tips lists what Eustace can do, by job, with
something to type for each. Under a reply, Eustace may name one feature the request touched: one dim line, once
per feature, at most once per run, never for a feature the user has already used, and never if switched off.
None of it is sent to the model except a note about a tip that was shown."""
import json
import os
import re
import unittest

from _harness import cli, ScriptedClient, RecordingApproval, sandbox, typed, text, call, output
from rich.cells import cell_len
from eustace import agent, core, program, security, service, toolset, ui


def saved_tips():
    with open(ui.tips._tips_path(), encoding="utf-8") as f:
        return json.load(f)


def new_run():
    """What a restart of Eustace does to the tips: read the file again, and one more tip may be given."""
    ui.tips._TIPS.update(used=None, told=None, given=False)


def by_key(key):
    return next(f for f in ui.tips.FEATURES if f.key == key)


class StartScreenTests(unittest.TestCase):
    def test_the_full_screen_start_is_a_greeting_two_pointers_and_the_notice(self):
        with sandbox():
            agent.skills.SKILLS.update({"summarize": {"description": "x"}, "memo": {"description": "y"}})
            ui.startscreen._print_start_screen()
            shown = output()
        rows = [r for r in shown.splitlines() if r.strip()]
        self.assertEqual(len(rows), 3, rows)
        self.assertIn("What do you need done?", rows[0])
        self.assertIn("/tips shows what Eustace can do · /help lists commands and keys", rows[1])
        self.assertIn(ui.tips.AI_NOTICE, rows[2])
        for gone in ("TRY ASKING", "SHORTCUTS", "/summarize", "coworker", "RECENT"):
            self.assertNotIn(gone, shown)

    def test_the_notice_is_worded_as_asked(self):
        self.assertEqual(ui.tips.AI_NOTICE, "Eustace is an AI. AI can make mistakes. Double check any important information.")

    def test_one_earlier_conversation_is_named_however_many_there_are(self):
        with sandbox():
            for n in range(4):
                agent.sessions.save_session([{"role": "user", "content": f"Request number {n}"}, {"role": "assistant", "content": "ok"}],
                                 name=f"auto_{n}", quiet=True)
            ui.startscreen._print_start_screen()
            shown = output()
        self.assertEqual(len(re.findall(r"Request number \d", shown)), 1)
        self.assertEqual(shown.count("/resume"), 1)
        rows = [r for r in shown.splitlines() if r.strip()]
        self.assertEqual(len(rows), 4)
        self.assertIn("/resume goes back to Request number", rows[1])

    def test_a_narrow_window_wraps_inside_the_margin(self):
        with sandbox():
            for width in (40, 60, 80):
                core.term.console.width = width
                before = len(output())
                ui.startscreen._print_start_screen()
                for row in output()[before:].splitlines():
                    self.assertLessEqual(cell_len(row), width)
                    self.assertTrue(not row.strip() or row.startswith("  "), repr(row))

    def test_warnings_still_show(self):
        with sandbox():
            security.permissions.ELEVATED = True
            ui.startscreen._print_start_screen()
            self.assertIn("Running as Administrator", output())

    def test_the_classic_panel_drops_the_command_list(self):
        with sandbox():
            toolset.todo.change_todos("add", texts=["Call the clinic"])
            agent.sessions.save_session([{"role": "user", "content": "Leave schedule"}, {"role": "assistant", "content": "ok"}],
                             name="auto_1", quiet=True)
            ui.startscreen._print_banner()
            ui.startscreen._print_where_things_stand()
            shown = output()
        self.assertIn(f"Eustace v{core.base.VERSION}", shown)
        self.assertIn("/tips", shown)
        self.assertIn(ui.tips.AI_NOTICE, shown)
        self.assertIn("Leave schedule", shown)
        self.assertIn("Your list has 1 to do", shown)
        for gone in ("Commands:", "/compact", "Audit Log", "Tip:", "Try asking", " tools"):
            self.assertNotIn(gone, shown)
        self.assertLessEqual(len(shown.splitlines()), 8)

    def test_help_has_the_commands_the_keys_and_the_notice(self):
        with sandbox():
            ui.commands._cmd_help({}, "")
            shown = output()
        for name, (description, _) in ui.tips.COMMANDS.items():
            self.assertIn(name, shown)
        for key, does in ui.commands.HELP_KEYS:
            self.assertIn(key, shown)
            self.assertIn(does, shown)
        self.assertIn(ui.tips.AI_NOTICE, shown)


class CatalogTests(unittest.TestCase):
    def test_every_feature_names_real_tools_commands_and_skills(self):
        shipped = set(os.listdir(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "skills")))
        keys = [f.key for f in ui.tips.FEATURES]
        self.assertEqual(len(keys), len(set(keys)))
        for f in ui.tips.FEATURES:
            self.assertTrue(f.what[0].islower() and not f.what.endswith("."), f.key)   # reads after "Eustace can also"
            self.assertTrue(f.example, f.key)
            self.assertNotIn("\u2014", f.what + f.example)
            if f.skill:
                self.assertIn(f.skill, shipped, f.key)
            for use in f.uses:
                if use.startswith("/"):
                    self.assertTrue(use in ui.tips.COMMANDS or use[1:] in shipped, (f.key, use))
                else:
                    self.assertIn(use.split(":")[0], toolset.registry.AVAILABLE_FUNCTIONS, (f.key, use))
            example = f.example.split()[0]
            if example.startswith("/"):   # an example that is a command has to be one
                self.assertTrue(example.rstrip(",") in ui.tips.COMMANDS or example[1:] == f.skill, f.key)

    def test_a_feature_with_words_can_be_marked_used_or_it_would_be_told_to_someone_who_uses_it(self):
        for f in ui.tips.FEATURES:
            if f.words:
                self.assertTrue(f.uses, f.key)

    def test_the_jobs_are_listed_together(self):
        jobs = [f.job for f in ui.tips.FEATURES]
        self.assertEqual(len([1 for a, b in zip(jobs, jobs[1:]) if a != b]) + 1, len(set(jobs)))

    def test_words_match_whole_words_only(self):
        self.assertIsNone(ui.tips.tip_for("forward this"))               # "word" inside "forward"
        self.assertIsNone(ui.tips.tip_for("what is the formula for it"))   # "form" inside "formula"
        self.assertIsNone(ui.tips.tip_for("the password policy"))

    def test_everyday_requests_that_only_sound_like_a_feature_get_nothing(self):
        with sandbox():
            agent.skills.SKILLS.update({n: {} for n in ("summarize", "memo", "briefing", "project-management")})
            for request in ("what's another word for happy", "make a copy of report.docx", "is the printer online",
                            "rename the files from yesterday", "google is down again", "thanks", "continue",
                            "how many days until the 15th", "x" * 500 + " check my inbox"):
                self.assertIsNone(ui.tips.tip_for(request), request)

    def test_two_windows_do_not_forget_each_others_tips(self):
        with sandbox():
            ui.tips.note_feature_use("emails_to_pdf")
            mine = (set(ui.tips._TIPS["used"]), set(ui.tips._TIPS["told"]))
            new_run()                                   # the other window ...
            ui.tips.offer_tip({}, "what meetings do I have")
            ui.tips._TIPS.update(used=mine[0], told=mine[1], given=False)   # ... and back in this one, which has not seen that
            ui.tips.note_feature_use("read_clipboard")
            self.assertEqual(saved_tips(), {"used": ["clipboard", "email_pdf", "read_email"], "told": ["calendars"]})


class ListTests(unittest.TestCase):
    def test_tips_lists_every_feature_by_job_with_something_to_type(self):
        with sandbox():
            core.term.console.width = 200
            agent.skills.SKILLS.update({n: {} for n in ("summarize", "memo", "briefing", "project-management")})
            ui.tips._cmd_tips({}, "")
            shown = output()
        for f in ui.tips.FEATURES:
            self.assertIn(f.what[0].upper() + f.what[1:], shown)
            self.assertIn(f.example, shown)
        for job in {f.job for f in ui.tips.FEATURES}:
            self.assertIn(job.upper(), shown)
        self.assertLess(shown.index("EMAIL AND CALENDAR"), shown.index("DOCUMENTS"))
        self.assertIn("/tips off stops that", shown)

    def test_no_row_is_wider_than_the_window_or_breaks_a_feature_in_two(self):
        with sandbox():
            agent.skills.SKILLS.update({n: {} for n in ("summarize", "memo", "briefing", "project-management")})
            for width in (64, 80, 100, 160):
                core.term.console.width = width
                before = len(output())
                ui.tips._cmd_tips({}, "")
                rows = output()[before:].splitlines()
                for f in ui.tips.FEATURES:   # each feature and each example whole, on one row
                    self.assertEqual(len([r for r in rows if f.what[1:] in r]), 1, (width, f.key))
                    self.assertTrue(any(f.example in r for r in rows), (width, f.key))
                self.assertTrue(all(cell_len(r) <= width for r in rows), width)

    def test_a_feature_whose_skill_is_not_loaded_is_left_out(self):
        with sandbox():
            core.term.console.width = 200
            ui.tips._cmd_tips({}, "")
            shown = output()
            self.assertNotIn("/summarize", shown)
            self.assertNotIn("/memo", shown)
            self.assertIn("Turn the emails in this folder into PDFs", shown)
            self.assertIsNone(ui.tips.tip_for("summarize the report"))

    def test_looking_at_the_list_spends_no_tip_and_writes_nothing(self):
        with sandbox():
            ui.tips._cmd_tips({}, "")
            self.assertFalse(os.path.exists(ui.tips._tips_path()))
            self.assertEqual(ui.tips.tip_for("check my inbox").key, "read_email")

    def test_off_and_on(self):
        with sandbox():
            ui.tips._cmd_tips({}, "off")
            self.assertFalse(ui.tips.tips_enabled())
            self.assertIsNone(ui.tips.tip_for("check my inbox"))
            ui.tips._cmd_tips({}, "")
            self.assertIn("Tips under replies are off", output())
            ui.tips._cmd_tips({}, "ON")
            self.assertTrue(ui.tips.tips_enabled())
            self.assertEqual(ui.tips.tip_for("check my inbox").key, "read_email")
            ui.tips._cmd_tips({}, "sideways")
            self.assertIn("Usage: /tips", output())

    def test_only_false_in_the_settings_file_switches_them_off(self):
        with sandbox():
            for value, on in ((False, False), (True, True), (None, True), ("no", True), (0, True)):
                core.config._update_config(tips=value)
                self.assertEqual(ui.tips.tips_enabled(), on, value)


class TipTests(unittest.TestCase):
    def test_a_request_gets_the_first_unknown_feature_it_touches(self):
        with sandbox():
            self.assertEqual(ui.tips.tip_for("anything in my inbox from Capt Lee?").key, "read_email")
            self.assertEqual(ui.tips.tip_for("What MEETINGS do I have").key, "calendars")
            self.assertEqual(ui.tips.tip_for("fix the totals in budget.xlsx").key, "excel")
            self.assertEqual(ui.tips.tip_for("where is the cabling project at").key, "project_status")   # its skill is not loaded
            self.assertIsNone(ui.tips.tip_for("what is the capital of Japan"))
            self.assertIsNone(ui.tips.tip_for(""))
            self.assertIsNone(ui.tips.tip_for("/memo about the inbox"))

    def test_one_line_once_per_feature_and_once_per_run(self):
        with sandbox():
            state = {}
            core.term.console.width = 200
            ui.tips.offer_tip(state, "anything in my inbox?")
            first = output()
            self.assertIn("Tip: Eustace can also read an email you drag in from Outlook.", first)
            self.assertIn("/tips off stops them", first)              # said with the first tip ever, and only then
            self.assertEqual(saved_tips(), {"used": [], "told": ["read_email"]})
            ui.tips.offer_tip(state, "anything in my inbox?")
            ui.tips.offer_tip(state, "what's on my calendar")
            self.assertEqual(output(), first)                          # nothing more in this run
            new_run()
            ui.tips.offer_tip(state, "anything in my inbox?")
            second = output()[len(first):]
            self.assertIn("save emails as PDFs", second)               # the next one about email, not the same again
            self.assertEqual(second.count("\n"), 1)
            self.assertNotIn("/tips off", second)
            for _ in range(len(ui.tips.FEATURES)):
                new_run()
                ui.tips.offer_tip(state, "anything in my inbox?")
            done = output()
            new_run()
            ui.tips.offer_tip(state, "anything in my inbox?")
            self.assertEqual(output(), done)                           # every email tip given: silence from then on
            self.assertEqual(done.count("Tip:"), len([f for f in ui.tips.FEATURES if f.words == ui.tips._MAIL_WORDS]))

    def test_the_model_is_told_which_tip_was_shown(self):
        with sandbox():
            state = {"pending_note": "earlier note"}
            ui.tips.offer_tip(state, "check my inbox")
            self.assertTrue(state["pending_note"].startswith("earlier note\n"))
            self.assertIn(ui.tips._tip_line(by_key("read_email")), state["pending_note"])
            state = {}
            ui.tips.offer_tip(state, "check my inbox")                     # none given: nothing to tell
            self.assertEqual(state, {})

    def test_a_feature_in_use_is_never_a_tip(self):
        with sandbox():
            ui.tips.note_feature_use("emails_to_pdf", {"source": "."})
            ui.tips.note_feature_use("read_file", {"path": "notes.txt"})   # not an email
            self.assertEqual(saved_tips(), {"used": ["email_pdf", "read_email"], "told": []})
            self.assertEqual(ui.tips.tip_for("check my inbox").key, "draft_email")
            ui.tips.note_feature_use("load_skill", {"name": "Draft-Email"})
            ui.tips.note_feature_use("read_file", {"path": "C:\\x\\FW Quote.MSG"})
            ui.tips.note_feature_use("/todo")
            self.assertEqual(ui.tips.tip_for("check my inbox").key, "mail_rules")
            self.assertIsNone(ui.tips.tip_for("add it to my to-do list"))
            new_run()
            self.assertEqual(ui.tips.tip_for("check my inbox").key, "mail_rules")   # read back from the file

    def test_use_that_teaches_nothing_writes_nothing(self):
        with sandbox():
            for name, args in (("list_directory", {}), ("read_file", None), ("load_skill", {}), ("load_skill", {"name": None}),
                               ("/help", None), ("read_file", {"path": 7}), ("nonsense", {"x": 1})):
                ui.tips.note_feature_use(name, args)
            self.assertFalse(os.path.exists(ui.tips._tips_path()))

    def test_a_damaged_file_is_an_empty_one(self):
        for body in ("", "{", "[]", '"x"', '{"used": "email_pdf"}', '{"used": [1, null, {}], "told": 5}', "\ufeff{}", "null"):
            with sandbox():
                with open(ui.tips._tips_path(), "w", encoding="utf-8") as f:
                    f.write(body)
                self.assertEqual(ui.tips.tip_for("check my inbox").key, "read_email", body)
                ui.tips.offer_tip({}, "check my inbox")
                self.assertEqual(saved_tips(), {"used": [], "told": ["read_email"]}, body)

    def test_a_file_that_cannot_be_written_costs_only_a_repeat(self):
        with sandbox():
            os.makedirs(ui.tips._tips_path())      # a folder where the file should be
            ui.tips.offer_tip({}, "check my inbox")
            self.assertIn("Tip:", output())
            ui.tips.note_feature_use("emails_to_pdf")

    def test_markup_in_a_tip_is_text(self):
        with sandbox():
            saved = ui.tips.FEATURES
            ui.tips.FEATURES = (ui.tips.Feature("x", "Job", "do [bold]this[/bold]", "type [red]that[/red]", "zebra", ("read_file",)),)
            ui.tips._FEATURE_WORDS["x"] = re.compile("zebra")
            try:
                ui.tips.offer_tip({}, "zebra")
                ui.tips._cmd_tips({}, "")
            finally:
                ui.tips.FEATURES = saved
                del ui.tips._FEATURE_WORDS["x"]
            self.assertIn("do [bold]this[/bold]", output())
            self.assertIn("type [red]that[/red]", output())


class SessionTests(unittest.TestCase):
    """The whole loop: what is typed, what runs, and what is shown under the reply."""

    def run_session(self, client, *lines, skills=()):
        saved = service.client._init_client, core.models.MODEL, agent.sessions.AUTOSAVE_NAME
        service.client._init_client = lambda: None
        try:
            with sandbox(client=client, approval=RecordingApproval(default=True)) as (ws, home):
                for name in skills:
                    folder = os.path.join(home, "skills", name)
                    os.makedirs(folder)
                    with open(os.path.join(folder, "SKILL.md"), "w", encoding="utf-8") as f:
                        f.write(f"---\nname: {name}\ndescription: test skill\n---\nDo the thing.\n")
                with typed(*lines, "/exit"):
                    cli.main()
                tips = saved_tips() if os.path.exists(ui.tips._tips_path()) else None
                return output(), tips
        finally:
            service.client._init_client, core.models.MODEL, agent.sessions.AUTOSAVE_NAME = saved

    def test_a_tip_follows_the_reply_and_the_next_request_carries_it(self):
        client = ScriptedClient([text("Nothing new.")], [text("Sure.")], [text("Fine.")])
        shown, tips = self.run_session(client, "anything in my inbox?", "yes, do that", "and my calendar?")
        self.assertEqual(shown.count("Tip:"), 1)
        self.assertLess(shown.index("Nothing new."), shown.index("Tip: Eustace can also read an email"))
        self.assertEqual(tips, {"used": [], "told": ["read_email"]})
        first, second, third = (r["messages"] for r in client.requests)
        self.assertNotIn("Tip", json.dumps(first))
        self.assertIn("Under your last reply the user was shown this tip", second[-1]["content"])
        self.assertTrue(second[-1]["content"].endswith("yes, do that"))
        self.assertEqual(third[-1]["content"], "and my calendar?")     # said once, and no second tip in this run

    def test_a_tool_that_ran_is_learned_and_not_tipped(self):
        client = ScriptedClient([call("read_clipboard", "{}", id="c1")], [text("Done.")])
        shown, tips = self.run_session(client, "tidy what I copied")
        self.assertNotIn("Tip:", shown)
        self.assertEqual(tips, {"used": ["clipboard"], "told": []})

    def test_commands_and_skills_typed_are_learned_and_never_tipped(self):
        client = ScriptedClient([text("Memo written.")])
        shown, tips = self.run_session(client, "/todo call the clinic", "/tips", "/memo about the inbox", skills=("memo",))
        self.assertNotIn("Tip:", shown)
        self.assertEqual(tips, {"used": ["memo", "todo"], "told": []})

    def test_no_tip_after_a_reply_that_failed_or_was_switched_off(self):
        shown, tips = self.run_session(ScriptedClient(RuntimeError("boom")), "anything in my inbox?")
        self.assertNotIn("Tip:", shown)
        self.assertIsNone(tips)
        shown, tips = self.run_session(ScriptedClient([text("Nothing new.")]), "/tips off", "anything in my inbox?")
        self.assertNotIn("Tip:", shown)
        self.assertIsNone(tips)


class FullScreenTests(unittest.TestCase):
    def test_the_tip_sits_under_the_reply_in_the_full_screen_view_too(self):
        from test_screen import fullscreen, mode, wait_for, ENTER, CTRL_D

        def script(pipe, screen):
            mode(screen, "input")
            seen["start"] = screen.transcript.plain_text()
            pipe.send_text("anything in my inbox?" + ENTER)
            wait_for(lambda: "Tip:" in screen.transcript.plain_text())
            mode(screen, "input")
            seen["after"] = screen.transcript.plain_text()
            pipe.send_text(CTRL_D)

        seen = {}
        saved = service.client._init_client, core.models.MODEL, agent.sessions.AUTOSAVE_NAME
        service.client._init_client = lambda: None
        try:
            with sandbox(client=ScriptedClient([text("Nothing new.")]), approval=RecordingApproval()):
                fullscreen(program.main._session, script)
        finally:
            service.client._init_client, core.models.MODEL, agent.sessions.AUTOSAVE_NAME = saved
        self.assertIn("/tips shows what Eustace can do", seen["start"])
        self.assertIn(ui.tips.AI_NOTICE, " ".join(seen["start"].split()))
        self.assertNotIn("Tip:", seen["start"])
        self.assertLess(seen["after"].index("Nothing new."), seen["after"].index("Tip: Eustace can also"))
        self.assertEqual(seen["after"].count("Tip:"), 1)

    def test_tips_is_in_the_slash_menu(self):
        self.assertIs(ui.tips.COMMANDS["/tips"][1], ui.tips._cmd_tips)
        self.assertEqual(list(ui.tips.COMMANDS)[:2], ["/help", "/tips"])


if __name__ == "__main__":
    unittest.main()
