"""What makes the full-screen view usable without knowing a command (2.27): the row of words to click, requests to
start from, files dragged in, failures said in plain words, approval choices without tool names, and the shortcut."""
from types import SimpleNamespace as NS
from unittest import mock
import json
import os
import tempfile
import unittest

import docx

from _harness import ScriptedClient, RecordingApproval, sandbox, call, text, output
from test_permissions import mode
from test_textual import sitting, until, waiting, shown, tv
from eustace import agent, core, install, program, security, service, toolset, ui


def config(home, **values):
    with open(os.path.join(home, "config.json"), "w", encoding="utf-8") as f:
        json.dump(values, f)


def outside():
    """A folder that is not the working folder, and not Eustace's own."""
    return os.path.realpath(tempfile.mkdtemp(prefix="eustace-elsewhere-"))


def put(folder, name, content="x"):
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return path


class Sitting(unittest.TestCase):
    def setUp(self):
        self.saved = (service.client._init_client, core.models.MODEL, agent.sessions.AUTOSAVE_NAME, security.checkpoints._TURN["id"],
                      security.checkpoints._TURN.get("request", ""))
        service.client._init_client = lambda: None
        security.paths._DROPPED.clear()

    def tearDown(self):
        (service.client._init_client, core.models.MODEL, agent.sessions.AUTOSAVE_NAME, security.checkpoints._TURN["id"],
         security.checkpoints._TURN["request"]) = self.saved
        toolset.plan.set_tasks([])
        security.paths._DROPPED.clear()


class MenuRowTests(Sitting):
    def test_a_click_on_a_word_runs_its_command_and_leaves_the_box_alone(self):
        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            self.assertEqual(shown(view, "#menu") is not None, True)
            words = {str(item.render()): item for item in view._part("#menu").query(tv._MenuItem)}
            self.assertEqual(list(words), [long for long, _, _ in ui.tips.MENU])
            await pilot.press(*"half a thought")
            await pilot.click(words["Help"])
            await until(pilot, view, lambda: "COMMANDS" in view.plain_text() and view.mode == "input")
            self.assertEqual(view.composer.text, "half a thought")     # what was being typed is still there
            self.assertIn(" ▌ /help", view.plain_text())               # shown as if it had been typed
            self.assertFalse(view.started)
            await pilot.click(words["What Eustace can do"])
            await until(pilot, view, lambda: "EMAIL AND CALENDAR" in view.plain_text() and view.mode == "input")

        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            sitting(program.main._session, script)

    def test_every_word_is_a_command_eustace_has(self):
        for long, short, command in ui.tips.MENU:
            self.assertIn(command.split()[0], ui.tips.COMMANDS)
            self.assertLessEqual(len(short), len(long))

    def test_a_click_while_eustace_asks_or_works_sends_nothing_and_says_why(self):
        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            new = next(iter(view._part("#menu").query(tv._MenuItem)))
            await pilot.press(*"/resume", "enter")
            await until(pilot, view, lambda: view.mode in ("menu", "input") and "/resume" in view.plain_text())
            view.mode = "busy"
            await pilot.click(new)
            await pilot.pause()
            self.assertIn("Eustace is working", view._flash)
            view.mode = "menu"
            await pilot.click(new)
            await pilot.pause()
            self.assertIn("Answer the question first", view._flash)
            self.assertNotIn("New conversation.", view.plain_text())
            view.mode = "input"

        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            sitting(waiting(None), script)

    def test_the_row_takes_one_row_from_the_conversation_and_can_be_switched_off(self):
        sizes = {}

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            sizes[view.menu] = (view.body_size()[1], shown(view, "#menu") is not None)

        with sandbox() as (_, home):
            sitting(waiting(None), script)
            config(home, menu=False)
            sitting(waiting(None), script)
            config(home, mouse=False)     # nothing can be clicked, so there is nothing to show
            sitting(waiting(None), script)
        self.assertEqual(sizes[True][1], True)
        self.assertEqual(sizes[False], (sizes[True][0] + 1, False))

    def test_a_narrow_window_gets_the_short_words_and_a_tiny_one_no_row(self):
        seen = {}

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            await pilot.pause(0.3)
            seen[view.app.size.width] = shown(view, "#menu") and [str(i.render()) for i in view._part("#menu").query(tv._MenuItem)]

        with sandbox():
            sitting(waiting(None), script, size=(60, 30))
            sitting(waiting(None), script, size=(36, 30))
            sitting(waiting(None), script, size=(120, 12))
        self.assertEqual(seen[60], [short for _, short, _ in ui.tips.MENU])
        self.assertIsNone(seen[36])
        self.assertIsNone(seen[120])

    def test_a_click_on_undo_never_takes_anything_back_by_itself(self):
        asked = []

        def menu(question, options, **more):
            asked.append((question, options))
            return None

        with sandbox(client=ScriptedClient([text("Done.")]), approval=RecordingApproval()):
            state = {"messages": [{"role": "system", "content": "s"}]}
            security.checkpoints._TURN["id"] += 1
            ui.startscreen._submit(state, "one request")
            self.assertEqual(len(ui.commands._undo_points(state["messages"])), 1)
            with mock.patch.object(ui.view, "SCREEN", NS()), mock.patch.object(ui.widgets, "_ask_menu", menu):
                ui.commands._cmd_undo(state, "list")
            self.assertEqual(len(asked), 1)
            self.assertIn("Take this back?", asked[0][0])
            self.assertIn("Undo cancelled", output())
            self.assertEqual(len(ui.commands._undo_points(state["messages"])), 1)   # still there
            ui.commands._cmd_undo(state, "nonsense")
            self.assertIn("/undo list", output())
        self.assertEqual(dict((long, command) for long, _, command in ui.tips.MENU)["Undo"], "/undo list")


class StarterTests(Sitting):
    def test_a_click_puts_a_request_in_the_box_and_the_first_message_takes_them_away(self):
        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input" and view._offered)
            await pilot.pause(0.1)
            said = view.plain_text()
            self.assertIn("Click one to put it in the box", said)
            self.assertEqual(view._offered, [request for _, request in ui.tips.STARTERS][:ui.tips.MAX_STARTERS])
            starters = [item for item in view.items if item.kind == "starter"]
            self.assertIn("Draft an email to ...", said)             # one the user finishes says so
            await pilot.click(starters[2].widget)
            await pilot.pause()
            self.assertEqual(view.composer.text, "Draft an email to ")
            self.assertEqual(view.mode, "input")                       # nothing was sent
            await pilot.click(starters[0].widget)                      # another one takes its place
            await pilot.pause()
            self.assertEqual(view.composer.text, starters[0].fill)
            view.composer.put("my own words")
            await pilot.click(starters[1].widget)                      # never over what the user typed
            await pilot.pause()
            self.assertEqual(view.composer.text, "my own words")
            self.assertIn("already has text", view._flash)
            await pilot.press("enter")
            await until(pilot, view, lambda: "Hi." in view.plain_text() and view.mode == "input")
            self.assertNotIn("Click one to put it in the box", view.plain_text())
            self.assertEqual([item for item in view.items if item.kind in ("lead", "starter")], [])

        with sandbox(client=ScriptedClient([text("Hi.")]), approval=RecordingApproval()):
            sitting(program.main._session, script)

    def test_a_request_whose_feature_was_used_is_not_offered_and_tips_off_offers_none(self):
        with sandbox() as (_, home):
            every = [request for _, request in ui.tips.STARTERS]
            self.assertEqual(ui.tips.starters(), every[:4])
            ui.tips._learn_features(["summarize", "draft_email"])
            self.assertEqual(ui.tips.starters(), [every[1], every[3], every[4], every[5]])
            ui.tips._learn_features(["calendars"], "told")            # mentioned is not used
            self.assertIn(every[1], ui.tips.starters())
            ui.tips._learn_features(key for key, _ in ui.tips.STARTERS)
            self.assertEqual(ui.tips.starters(), [])
            ui.tips._TIPS.update(used=None, told=None)
        with sandbox() as (_, home):
            config(home, tips=False)
            self.assertEqual(ui.tips.starters(), [])

    def test_every_starter_shows_a_feature_on_the_list(self):
        keys = {feature.key for feature in ui.tips.FEATURES}
        for key, request in ui.tips.STARTERS:
            self.assertIn(key, keys)
            self.assertFalse(request.startswith("/"))

    def test_the_other_view_and_a_view_without_the_mouse_show_none(self):
        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            self.assertEqual(view._offered, [])
            self.assertNotIn("Click one", view.plain_text())

        with sandbox(client=ScriptedClient(), approval=RecordingApproval()) as (_, home):
            config(home, mouse=False)
            sitting(program.main._session, script)


class DroppedPathTests(unittest.TestCase):
    def test_only_text_that_is_nothing_but_paths_of_things_that_exist(self):
        folder = outside()
        plain, spaced = put(folder, "Tracker.xlsx"), put(folder, "Q3 budget.docx")
        self.assertEqual(ui.widgets.dropped_paths(plain), [plain])
        self.assertEqual(ui.widgets.dropped_paths(f'  "{spaced}"\n'), [spaced])
        self.assertEqual(ui.widgets.dropped_paths(f'"{spaced}" {plain} "{plain}"'), [spaced, plain])
        self.assertEqual(ui.widgets.dropped_paths(folder), [folder])
        for other in ("", "   ", f"please read {plain}", spaced, plain + ".gone", "Tracker.xlsx", "/help", "/new",
                      f'"{plain}', f'{plain} and "{spaced}"', "x" * 5000):
            with self.subTest(text=other[:40]):
                self.assertEqual(ui.widgets.dropped_paths(other), [])
        many = [put(folder, f"{n}.txt") for n in range(ui.widgets.MAX_DROPPED + 1)]
        self.assertEqual(ui.widgets.dropped_paths(" ".join(many)), [])
        self.assertEqual(len(ui.widgets.dropped_paths(" ".join(many[1:]))), ui.widgets.MAX_DROPPED)

    def test_the_message_carries_the_paths_in_one_line_that_the_screen_turns_back_into_names(self):
        paths = [os.path.join(os.path.expanduser("~"), "Work", "Tracker.xlsx"), os.path.join(os.sep, "elsewhere", "a b.docx")]
        sent = ui.widgets.with_dropped("mark row 4 done", paths)
        self.assertTrue(sent.startswith("mark row 4 done\n\n" + ui.widgets.DROPPED_MARK))
        self.assertEqual(ui.widgets.split_dropped(sent), ("mark row 4 done", paths))
        self.assertEqual(ui.widgets.with_dropped("nothing dropped", []), "nothing dropped")
        for other in ("nothing dropped", sent + "\nand more", ui.widgets.DROPPED_MARK + '"a"]', sent.replace("\n\n", "\n")):
            self.assertEqual(ui.widgets.split_dropped(other), (other, []))
        self.assertEqual(ui.widgets.dropped_label(paths[0]), "Tracker.xlsx (in Work)")
        self.assertEqual(ui.widgets.dropped_label(paths[1]), f"a b.docx (in {os.sep}elsewhere)")

    def test_the_users_message_names_the_files_under_what_was_typed(self):
        with sandbox():
            path = os.path.join(os.sep, "elsewhere", "Tracker.xlsx")
            with mock.patch.object(ui.view, "SCREEN", NS()):
                ui.commands._show_user_message(ui.widgets.with_dropped("mark row 4 done", [path]))
            said = output()
            self.assertIn("mark row 4 done", said)
            self.assertIn("File: Tracker.xlsx (in", said)
            self.assertNotIn(ui.widgets.DROPPED_MARK, said)


class DroppedFileReadTests(unittest.TestCase):
    def setUp(self):
        security.paths._DROPPED.clear()

    tearDown = setUp

    def test_a_dropped_file_is_read_without_asking_and_nothing_else_is(self):
        elsewhere = outside()
        dropped, beside = put(elsewhere, "notes.txt", "what the notes say"), put(elsewhere, "other.txt", "other")
        with sandbox(approval=RecordingApproval()) as (ws, _):
            security.paths.note_dropped([dropped, elsewhere])
            self.assertIn("what the notes say", toolset.files.read_file(dropped))
            self.assertEqual(security.paths.APPROVAL_HANDLER.calls, [])
            self.assertIn("did NOT approve", toolset.files.read_file(beside))            # its neighbor still asks
            self.assertIn("did NOT approve", toolset.files.list_directory(elsewhere))    # and so does the folder it is in
            self.assertEqual(len(security.paths.APPROVAL_HANDLER.calls), 2)
            self.assertIn("did NOT approve", toolset.textio.write_file(dropped, "changed"))   # changing it asks as always
            with open(dropped, encoding="utf-8") as f:
                self.assertEqual(f.read(), "what the notes say")

    def test_a_dropped_file_from_another_folder_still_counts_as_text_from_outside(self):
        # Dropping a file answers "may Eustace read it?", not "can its words be trusted?": whichever tool reads it,
        # the conversation is marked as holding text from outside, and auto mode asks before commands from then on.
        elsewhere = outside()
        dropped = put(elsewhere, "notes.txt", "what the notes say")
        template = os.path.join(elsewhere, "memo.docx")
        doc = docx.Document()
        doc.add_paragraph("Dear [NAME]")
        doc.save(template)
        with sandbox(approval=RecordingApproval(default=True)):
            security.paths.note_dropped([dropped, template])
            security.permissions._OUTSIDE_TEXT.update(returned=False, outside=False)   # as before each tool call
            self.assertTrue(security.paths._confirm_outside_workspace(dropped, "Read file"))
            self.assertTrue(security.permissions._OUTSIDE_TEXT["outside"])
            self.assertEqual(security.paths.APPROVAL_HANDLER.calls, [])
            # a tool that names no path of its own to go by (unlike read_file) brings the mark through the turn
            args = {"template_path": template, "output_path": "out.docx", "replacements": {"[NAME]": "Pat"}}
            core.key.client = ScriptedClient([call("fill_docx_template", json.dumps(args), id="c0")], [text("Done.")])
            agent.loop.run_agent_turn([{"role": "system", "content": "s"}, {"role": "user", "content": "go"}])
            self.assertTrue(os.path.exists("out.docx"))
            self.assertEqual(len(security.paths.APPROVAL_HANDLER.calls), 1)       # the write alone was asked about
            self.assertEqual(security.permissions._UNTRUSTED["sources"], [security.permissions.OUTSIDE_FILE])
            with mode("auto"):
                self.assertEqual(security.permissions.decide("shell", "run_powershell", command="Get-Date")[0], "ask")

    def test_a_protected_file_is_not_let_through_by_dropping_it(self):
        with sandbox(approval=RecordingApproval()) as (ws, home):
            secret = put(home, ".env", "API_KEY=1")
            security.paths.note_dropped([secret, os.path.join(home, "no such file")])
            self.assertEqual(security.paths._DROPPED, set())
            self.assertNotIn("API_KEY", toolset.files.read_file(secret))

    def test_another_conversation_starts_with_none(self):
        elsewhere = outside()
        dropped = put(elsewhere, "notes.txt")
        with sandbox(approval=RecordingApproval()):
            security.paths.note_dropped([dropped])
            self.assertEqual(len(security.paths._DROPPED), 1)
            ui.commands._open_conversation({}, [{"role": "system", "content": "s"}])
            self.assertEqual(security.paths._DROPPED, set())
            self.assertIn("did NOT approve", toolset.files.read_file(dropped))

    def test_a_file_swapped_for_a_folder_after_the_drop_is_not_let_through(self):
        elsewhere = outside()
        dropped = put(elsewhere, "notes.txt")
        with sandbox(approval=RecordingApproval()):
            security.paths.note_dropped([dropped])
            os.remove(dropped)
            os.mkdir(dropped)
            put(dropped, "inside.txt")
            self.assertIn("did NOT approve", toolset.files.list_directory(dropped))


class DropInTheViewTests(Sitting):
    def test_a_pasted_path_goes_above_the_box_by_name_and_travels_with_the_message(self):
        elsewhere = outside()
        path = put(elsewhere, "Tracker 2026.xlsx", "rows")
        client = ScriptedClient([text("Done.")])

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            view.composer.paste(f'"{path}"')
            await pilot.pause()
            self.assertEqual(view.composer.text, "")
            self.assertEqual(view.attached, [path])
            self.assertIn("Tracker 2026.xlsx", shown(view, "#attached"))
            self.assertNotIn(elsewhere, shown(view, "#attached"))
            self.assertIn("is ready", view._flash)
            await pilot.press("enter")                                 # nothing to do with it yet: nothing is sent
            await pilot.pause()
            self.assertEqual(view.mode, "input")
            self.assertIn("Say what to do with Tracker 2026.xlsx", view._flash)
            await pilot.press(*"sum it up", "enter")
            await until(pilot, view, lambda: "Done." in view.plain_text() and view.mode == "input")
            self.assertEqual(view.attached, [])
            self.assertIsNone(shown(view, "#attached"))

        with sandbox(client=client, approval=RecordingApproval()):
            view = sitting(program.main._session, script)
            sent = client.requests[0]["messages"][-1]["content"]
            self.assertTrue(sent.endswith(ui.widgets.with_dropped("sum it up", [path])))
            self.assertIn(os.path.normcase(path), security.paths._DROPPED)
        said = view.plain_text()
        self.assertIn("File: Tracker 2026.xlsx (in", said)
        self.assertNotIn(ui.widgets.DROPPED_MARK, said)

    def test_a_path_the_console_types_is_taken_out_of_the_box_and_a_typed_sentence_is_not(self):
        elsewhere = outside()
        path = put(elsewhere, "notes.txt")

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            await pilot.press(*"about ")
            with mock.patch.object(tv, "PASTE_GAP_SECONDS", 3600):     # every key counts as faster than typing
                await pilot.press(*path)
                await pilot.pause(tv.DROP_SETTLE_SECONDS * 4)
            self.assertEqual(view.composer.text, "about ")
            self.assertEqual(view.attached, [path])
            view.attached = []
            view.composer.put("")
            with mock.patch.object(tv, "PASTE_GAP_SECONDS", 3600):     # a pause in the middle of the path, on a slow PC:
                await pilot.press(*(elsewhere + os.sep))               # the folder so far is not what was dropped
                await pilot.pause(tv.DROP_SETTLE_SECONDS * 4)
                self.assertEqual((view.composer.text, view.attached), (elsewhere + os.sep, []))
                await pilot.press(*"notes.txt")
                await pilot.pause(tv.DROP_SETTLE_SECONDS * 4)
            self.assertEqual((view.composer.text, view.attached), ("", [path]))
            view.composer.put("about ")
            with mock.patch.object(tv, "PASTE_GAP_SECONDS", 3600):     # pasted text that is not a path stays text
                await pilot.press(*"see notes.txt")
                await pilot.pause(tv.DROP_SETTLE_SECONDS * 4)
            self.assertEqual(view.composer.text, "about see notes.txt")
            view.composer.put("")
            await pilot.press(*"/tmp")                                 # typed by hand, key by key: no run, so nothing is looked at
            self.assertEqual((view.composer._run[1], view.composer._run_timer), (1, None))
            self.assertEqual(view.attached, [path])

        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            sitting(waiting(None), script)

    def test_a_name_is_taken_out_by_a_click_backspace_or_ctrl_c(self):
        elsewhere = outside()
        one, two, three = (put(elsewhere, name) for name in ("one.txt", "two.txt", "three.txt"))

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            view.composer.paste(f"{one} {two}")
            view.composer.paste(three)
            view.composer.paste(one)                                   # twice is once
            await pilot.pause()
            self.assertEqual(view.attached, [one, two, three])
            row = view._part("#attached", tv._Attached)
            await pilot.click(row, offset=(row._spans[1][0] + 1, 0))
            await pilot.pause()
            self.assertEqual(view.attached, [one, three])
            await pilot.press("backspace")
            await pilot.pause()
            self.assertEqual(view.attached, [one])
            await pilot.press("ctrl+c")                                # clears what is waiting; it does not leave Eustace
            await pilot.pause()
            self.assertEqual((view.attached, view.mode, view.closed), ([], "input", False))

        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            sitting(waiting(None), script)

    def test_after_a_command_the_paths_are_the_commands_own_words(self):
        elsewhere = outside()
        got = []

        def session():
            try:
                while True:
                    got.append(ui.view.SCREEN.read_input())
            except EOFError:
                pass

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            view.composer.paste(elsewhere)
            await pilot.press(*"/cd", "enter")
            await until(pilot, view, lambda: len(got) == 1)

        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            sitting(session, script)
        self.assertEqual(got, [f'/cd "{elsewhere}"'])
        self.assertEqual(security.paths._DROPPED, set())               # a folder is named, never opened up


class FailureTests(unittest.TestCase):
    def refusal(self, status, message="", headers=None):
        e = Exception(f"Error code: {status}")
        e.status_code, e.body = status, ({"error": {"message": message}} if message else None)
        e.response = NS(headers=headers or {}, text="", url="https://x")
        return e

    def test_each_kind_of_failure_says_what_to_do_next_without_a_status_number(self):
        with sandbox():
            name = core.backend.BACKEND_NAME
            day = {"x-ratelimit-limit-credits-day": "100", "x-ratelimit-remaining-credits-day": "0", "x-ratelimit-reset-credits-day": "7200"}
            cases = (
                (self.refusal(429, headers=day), ("Today's credits are used up", "They start again in")),
                (self.refusal(429, headers={"retry-after": "600"}), ("try again in",)),
                (self.refusal(429), ("turning requests away", "/model")),
                (self.refusal(403, "Insufficient scope for requested model"), ("not allowed to use this model", "/model")),
                (self.refusal(401), ("rejected your API key", "/key")),
                (self.refusal(400, "This model's maximum context length is 8192 tokens."), ("grown too long", "/new")),
                (self.refusal(404, "model not found"), ("/model", "eustace --support")),
                (self.refusal(503), (f"{name} is having trouble of its own", "Wait a minute")),
                (self.refusal(400, "The prompt was blocked"), ("turned this request down", "It said: The prompt was blocked.")),
                (self.refusal(422), ("turned this request down. Wording",)),
                (service.client.APITimeoutError("timed out"), ("took too long to answer",)),
                (service.client.APIConnectionError("no route"), ("could not reach", "online")),
                (ConnectionResetError("reset"), ("could not reach",)),
                (service.client.APIStatusError("stream error", body={"error": {"message": "overloaded"}}), ("broke off its reply: overloaded",)),
                (KeyError("oops"), ("inside Eustace itself", "eustace --support")),
            )
            for failure, parts in cases:
                said = agent.loop._explain_failure(failure)
                with self.subTest(said=said):
                    for part in parts:
                        self.assertIn(part, said)
                    for code in ("429", "401", "403", "400", "404", "503", "422", "HTTP", "API error", "KeyError"):
                        self.assertNotIn(code, said)

    def test_a_failed_request_shows_the_plain_words_and_keeps_the_services_own_for_whoever_helps(self):
        failure = self.refusal(503, "upstream connect error")
        with sandbox(client=ScriptedClient(failure, failure)):
            messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "go"}]
            agent.loop.run_agent_turn(messages)
            said = " ".join(output().split())
            self.assertIn(agent.loop.FAILED_HEADING, said)
            self.assertIn("Wait a minute, then send your request again", said)
            self.assertIn("API error 503", said)                       # the plain prompt has no Ctrl+O to keep it under
            self.assertNotIn("System Loop Error", said)
            self.assertIn("API error 503", messages[-1]["content"])    # and the model's note is as it was

    def test_in_the_view_the_technical_line_waits_under_ctrl_o(self):
        failure = self.refusal(503, "upstream connect error")
        looks = {}

        async def script(pilot, view):
            await until(pilot, view, lambda: view.mode == "input")
            await pilot.press(*"go", "enter")
            await until(pilot, view, lambda: agent.loop.FAILED_HEADING in view.plain_text() and view.mode == "input")
            await pilot.pause(0.1)
            looks["folded"] = "\n".join(str(e.render()) for e in view.transcript.query(tv._Entry) if e.display)
            await pilot.press("ctrl+o")
            await pilot.pause(0.1)
            looks["open"] = "\n".join(str(e.render()) for e in view.transcript.query(tv._Entry) if e.display)

        service_init = service.client._init_client
        service.client._init_client = lambda: None
        try:
            with sandbox(client=ScriptedClient(failure, failure), approval=RecordingApproval()):
                sitting(program.main._session, script)
        finally:
            service.client._init_client = service_init
        self.assertIn("having trouble of its own", " ".join(looks["folded"].split()))
        self.assertIn("The Up key brings your request back", looks["folded"])
        self.assertNotIn("API error 503", looks["folded"])
        self.assertIn("API error 503", looks["open"])


class ApprovalWordingTests(unittest.TestCase):
    def ask(self, context, rule, tool="write_file"):
        handler = security.paths.CLIApprovalHandler()
        handler.context, handler.current_tool = context, tool
        asked = {}

        def menu(question, options, allow_view=False, index=None, notes=None):
            asked.update(options=dict(options), notes=notes)
            return "yes"

        with mock.patch.object(ui.view, "SCREEN", NS()), mock.patch.object(ui.widgets, "_ask_menu", menu):
            handler._ask_menu(True, False, rule)
        return asked

    def test_the_choice_that_saves_a_rule_says_what_it_covers_and_shows_the_rule_beside_it(self):
        with sandbox() as (ws, _):
            home = os.path.expanduser("~")
            target = os.path.join(home, "Work", "Tracker.xlsx")
            rule = f"update_excel({home}/Work/**)"
            asked = self.ask({"kind": "write", "target": target, "command": None}, rule, "update_excel")
            self.assertEqual(asked["options"]["rule"], "Yes, and never ask again for changes like this in Work or the folders in it")
            self.assertIn(rule, asked["notes"]["rule"])
            # write_file saves whatever it is given, a script as much as a note: the choice says so
            asked = self.ask({"kind": "write", "target": os.path.join(home, "Work", "a.txt"), "command": None}, f"write_file({home}/Work/**)", "write_file")
            self.assertEqual(asked["options"]["rule"], "Yes, and never ask again before saving a file of any type in Work or the folders in it")
            # a rule for one file (its folder is too wide to open up) says that it is for this file
            asked = self.ask({"kind": "write", "target": os.path.join(home, "a.txt"), "command": None}, f"write_file({home}/a.txt)", "write_file")
            self.assertEqual(asked["options"]["rule"], "Yes, and never ask again for changes like this to this file")
            asked = self.ask({"kind": "read_outside", "target": os.path.join(home, "a.txt"), "command": None}, f"read({home}/a.txt)", "read_file")
            self.assertEqual(asked["options"]["rule"], "Yes, and never ask again before reading this file")
            self.assertIn("/permissions", asked["notes"]["rule"])
            self.assertNotIn("update_excel", " ".join(v for k, v in asked["options"].items()))
            self.assertEqual(asked["options"]["all"], "Yes, and don't ask again for this kind of change this session")
            asked = self.ask({"kind": "read_outside", "target": target, "command": None}, f"read({home}/Work/**)", "read_file")
            self.assertEqual(asked["options"]["rule"], "Yes, and never ask again before reading in Work or the folders in it")
            asked = self.ask({"kind": "shell", "target": None, "command": "Get-Date"}, "run_powershell(Get-Date)", "run_powershell")
            self.assertEqual(asked["options"]["rule"], "Yes, and never ask again for this exact command")
            self.assertIn("run_powershell(Get-Date)", asked["notes"]["rule"])

    def test_the_plain_prompt_and_a_question_without_its_context_keep_the_rule_itself(self):
        with sandbox():
            handler = security.paths.CLIApprovalHandler()
            handler.current_tool = "write_file"
            seen = {}

            def menu(question, options, allow_view=False, index=None, notes=None):
                seen.update(options=dict(options), notes=notes)
                return "yes"

            with mock.patch.object(ui.view, "SCREEN", NS()), mock.patch.object(ui.widgets, "_ask_menu", menu):
                handler._ask_menu(True, False, "write_file(C:/x/**)")
            self.assertEqual(seen["options"]["rule"], "Yes, and always allow write_file(C:/x/**)")
            self.assertIsNone(seen["notes"])

    def test_a_change_not_asked_about_again_says_so_without_the_tools_name(self):
        with sandbox():
            handler = security.paths.CLIApprovalHandler()
            handler.current_tool = "write_file"
            handler.approved_tools.add("write_file")
            with mock.patch.object(ui.view, "SCREEN", NS()):
                self.assertTrue(handler.request_approval("Create notes.txt"))
            self.assertIn("Not asked, because you said yes to this kind of change for this session: Create notes.txt", " ".join(output().split()))
            self.assertTrue(handler.request_approval("Create notes.txt"))
            self.assertIn("Auto-approved (write_file this session)", output())


class ShortcutTests(unittest.TestCase):
    """What decides when a shortcut is made. Writing and reading the file itself needs Windows (LinkFileTests)."""

    def world(self, home, installed=True):
        folder = os.path.join(home, "places")
        os.makedirs(os.path.join(folder, "desk"), exist_ok=True)
        os.makedirs(os.path.join(folder, "start"), exist_ok=True)
        links = {}

        def write(path, program, arguments, start, icon="", about=""):
            links[path] = {"program": program, "arguments": arguments, "folder": start}
            with open(path, "w") as f:
                f.write("link")

        def read(path):
            if path not in links:
                raise OSError("not a shortcut Eustace can read")
            return links[path]

        patches = [mock.patch.object(install.shortcut, "_known_folder", lambda csidl: os.path.join(folder, "desk" if csidl == 0x10 else "start")),
                   mock.patch.object(install.shortcut, "_write_link", write), mock.patch.object(install.shortcut, "_read_link", read),
                   mock.patch.object(install.startcmd, "_on_windows", lambda: True),
                   mock.patch.object(install.startcmd, "_is_installed", lambda: installed),
                   mock.patch.object(install.startcmd, "_documents_dir", lambda: home),
                   mock.patch.object(install.update, "_UPDATE_HOME", home),
                   mock.patch.dict(install.shortcut.NOTICE, {"text": ""})]
        return folder, links, patches

    def run_in(self, patches, work):
        for p in patches:
            p.start()
        try:
            return work()
        finally:
            for p in reversed(patches):
                p.stop()

    def test_the_first_start_makes_both_once_and_a_deleted_one_stays_deleted(self):
        with sandbox() as (_, home):
            folder, links, patches = self.world(home)
            desk, start = (os.path.join(folder, place, "Eustace.lnk") for place in ("desk", "start"))

            def work():
                install.shortcut._ensure_shortcuts()
                fix = os.path.join(folder, "start", "Fix Eustace.lnk")
                self.assertEqual(sorted(links), sorted([desk, start, fix]))   # the check goes beside the Start menu's Eustace
                self.assertEqual(links[fix]["arguments"], "-P -m eustace --fix --window")
                # it starts in a folder of its own inside Documents, made now; not in all of Documents
                work_in = os.path.join(home, "Eustace")
                self.assertTrue(os.path.isdir(work_in))
                self.assertEqual(links[desk], {"program": os.sys.executable, "arguments": "-P -m eustace --window", "folder": work_in})
                self.assertIn("on your desktop and in the Start menu", install.shortcut.NOTICE["text"])
                install.shortcut.NOTICE["text"] = ""
                os.remove(desk)
                del links[desk]
                install.shortcut._ensure_shortcuts()                   # the user deleted it: it is theirs to delete
                self.assertFalse(os.path.exists(desk))
                self.assertEqual(install.shortcut.NOTICE["text"], "")
                links[start]["program"] = os.path.join(home, "an older python.exe")
                links[start]["folder"] = home                          # made by a version that started in all of Documents
                install.shortcut._ensure_shortcuts()                   # one that is still there follows the install
                self.assertEqual(links[start]["program"], os.sys.executable)
                self.assertEqual(links[start]["folder"], home)         # and keeps the folder the person has been working in
            self.run_in(patches, work)

    def test_without_a_documents_folder_or_a_way_to_make_the_folder_the_start_falls_back(self):
        with sandbox() as (_, home):
            with mock.patch.object(install.startcmd, "_documents_dir", lambda: ""):
                self.assertEqual(install.shortcut._start_folder(), os.path.expanduser("~"))
            with mock.patch.object(install.startcmd, "_documents_dir", lambda: home), \
                    mock.patch.object(os, "makedirs", side_effect=PermissionError("read-only")):
                self.assertEqual(install.shortcut._start_folder(), home)

    def test_a_folder_of_source_code_makes_none(self):
        with sandbox() as (_, home):
            folder, links, patches = self.world(home, installed=False)
            self.run_in(patches, install.shortcut._ensure_shortcuts)
            self.assertEqual(links, {})
            self.assertFalse(os.path.exists(os.path.join(home, install.shortcut._SHORTCUT_MARK)))

    def test_a_shortcut_of_the_users_own_with_the_same_name_is_never_touched(self):
        with sandbox() as (_, home):
            folder, links, patches = self.world(home)
            desk, start = (os.path.join(folder, place, "Eustace.lnk") for place in ("desk", "start"))

            def work():
                put(os.path.dirname(desk), "Eustace.lnk", "the user's own")
                links[desk] = {"program": "C:\\other.exe", "arguments": "", "folder": ""}
                made, problems = install.shortcut._make_shortcuts()
                self.assertEqual(made, ["the Start menu"])
                self.assertIn("shortcut of your own", problems[0])
                self.assertEqual(links[desk]["program"], "C:\\other.exe")
                removed = install.shortcut._remove_shortcuts()
                self.assertEqual(removed, ["[ok] Removed the Eustace shortcut from the Start menu"])
                self.assertTrue(os.path.exists(desk))
                self.assertFalse(os.path.exists(start))
            self.run_in(patches, work)

    def test_the_two_flags_make_it_and_take_it_away_for_good(self):
        with sandbox() as (_, home):
            folder, links, patches = self.world(home)
            start = os.path.join(folder, "start", "Eustace.lnk")

            def work():
                with mock.patch("builtins.print") as said:
                    self.assertEqual(install.shortcut._remove_shortcut_command(), 0)
                    self.assertIn("no Eustace shortcut to remove", said.call_args[0][0])
                    install.shortcut._ensure_shortcuts()               # taken away before it was ever made: never made
                    self.assertEqual(links, {})
                    self.assertEqual(install.shortcut._shortcut_command(), 0)
                    self.assertIn("double click starts it", said.call_args[0][0])
                    self.assertTrue(os.path.exists(start))
                    self.assertEqual(install.shortcut._remove_shortcut_command(), 0)
                    self.assertFalse(os.path.exists(start))
            self.run_in(patches, work)

    def test_the_start_screen_says_it_once(self):
        with sandbox():
            install.shortcut.NOTICE["text"] = "New: Eustace is on your desktop now."
            try:
                ui.startscreen._print_start_screen()
                ui.startscreen._print_start_screen()
            finally:
                install.shortcut.NOTICE["text"] = ""
            self.assertEqual(output().count("New: Eustace is on your desktop now."), 1)

    def test_in_its_own_window_a_failed_start_waits_before_the_window_closes(self):
        waited = []
        for flags, ending, waits in ((["--window"], SystemExit(1), 1), (["--window"], SystemExit(0), 0), (["--window"], None, 0),
                                     (["--window"], RuntimeError("broke"), 1), ([], SystemExit(1), 0)):
            def run():
                if ending is not None:
                    raise ending
            del waited[:]
            with mock.patch.object(core.flags, "_ARGS", flags), mock.patch.object(program.main, "_main", run), \
                    mock.patch("builtins.input", lambda prompt="": waited.append(prompt)), mock.patch("traceback.print_exc"):
                try:
                    program.main.main()
                    code = None
                except SystemExit as e:
                    code = e.code
            with self.subTest(flags=flags, ending=ending):
                self.assertEqual(len(waited), waits)
                self.assertEqual(code, None if ending is None else 1 if isinstance(ending, RuntimeError) else ending.code)

    def test_the_icon_ships_and_the_flags_are_known(self):
        self.assertTrue(os.path.isfile(install.shortcut._icon_path()))
        with open(install.shortcut._icon_path(), "rb") as f:
            self.assertEqual(f.read(4), b"\x00\x00\x01\x00")           # an icon file
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pyproject.toml"), encoding="utf-8") as f:
            self.assertIn("fonts/eustace.ico", f.read())
        for flag in ("--shortcut", "--remove-shortcut", "--window"):
            self.assertIn(flag, core.flags._FLAGS)


@unittest.skipUnless(os.name == "nt", "a shortcut file is written and read by Windows itself")
class LinkFileTests(unittest.TestCase):
    def test_a_shortcut_written_is_read_back_as_written(self):
        folder = os.path.realpath(tempfile.mkdtemp(prefix="eustace-link-"))
        path = os.path.join(folder, "Eustace é.lnk")
        program = os.sys.executable
        install.shortcut._write_link(path, program, install.shortcut.SHORTCUT_ARGUMENTS, folder,
                                     install.shortcut._icon_path(), install.shortcut.SHORTCUT_ABOUT)
        self.assertGreater(os.path.getsize(path), 100)
        with open(path, "rb") as f:
            self.assertEqual(f.read(4), b"L\x00\x00\x00")              # a shell link's first bytes
        found = install.shortcut._read_link(path)
        self.assertEqual(os.path.normcase(found["program"]), os.path.normcase(program))
        self.assertEqual(found["arguments"], "-P -m eustace --window")
        self.assertEqual(os.path.normcase(found["folder"]), os.path.normcase(folder))
        self.assertTrue(install.shortcut._is_ours(path))
        install.shortcut._write_link(path, program, "something else", folder)   # written over, and no longer one of Eustace's
        self.assertFalse(install.shortcut._is_ours(path))
        self.assertFalse(install.shortcut._is_ours(os.path.join(folder, "missing.lnk")))
        self.assertFalse(install.shortcut._is_ours(__file__))

    def test_windows_names_the_desktop_and_the_start_menu(self):
        places = install.shortcut._shortcut_paths()
        self.assertEqual([where for where, _ in places], ["your desktop", "the Start menu"])
        for _, path in places:
            self.assertTrue(os.path.isdir(os.path.dirname(path)))
            self.assertTrue(path.endswith("Eustace.lnk"))

    def test_the_shortcut_starts_eustace(self):
        # what the shortcut runs, run here: this Python, these arguments, from another folder
        import subprocess
        done = subprocess.run([os.sys.executable, *install.shortcut.SHORTCUT_ARGUMENTS.split(), "--version"], capture_output=True,
                              text=True, cwd=tempfile.gettempdir(), env={**os.environ, "PYTHONPATH": os.path.dirname(os.path.dirname(os.path.abspath(__file__)))})
        self.assertIn(f"Eustace v{core.base.VERSION}", done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
