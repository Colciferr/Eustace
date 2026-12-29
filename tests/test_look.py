"""2.5.0: one row for what Eustace is doing, the user's messages marked, the top row, and the arrow-key lists for /resume and /model."""
import io
import json
import os
import re
import time
import unittest
from unittest import mock

from rich.console import Console

from _harness import ScriptedClient, RecordingApproval, sandbox, text, call, output, program_source
from rich import box
from rich.cells import cell_len
from eustace import agent, core, program, security, service, toolset, ui
from test_screen import fullscreen, bare_screen, shown_text, menu_text, mode, wait_for, ENTER, DOWN, ESC, CTRL_D
from test_ui import keys

UP = "\x1b[A"


def rows(screen, details):
    return screen.plain_text() if details else shown_text(screen)


def drawn(parts) -> str:
    return "".join(t for _, t, *_ in parts)


class SessionCase(unittest.TestCase):
    def setUp(self):
        self.saved = (service.client._init_client, core.models.MODEL, agent.sessions.AUTOSAVE_NAME, security.checkpoints._TURN["id"], security.checkpoints._TURN.get("request", ""),
                      security.checkpoints._TURN["actions"], security.checkpoints._TURN["tokens"])
        service.client._init_client = lambda: None

    def tearDown(self):
        (service.client._init_client, core.models.MODEL, agent.sessions.AUTOSAVE_NAME, security.checkpoints._TURN["id"], security.checkpoints._TURN["request"],
         security.checkpoints._TURN["actions"], security.checkpoints._TURN["tokens"]) = self.saved
        toolset.plan.set_tasks([])
        security.checkpoints._ACTIVITY.update(using=[], changed=[])


class StepTests(SessionCase):
    def run_turn(self, client, files=("a.txt", "b.txt"), check=None):
        statuses = []

        def script(pipe, screen):
            real = screen.set_status
            screen.set_status = lambda value: (statuses.append(value), real(value))[1]
            mode(screen, "input")
            pipe.send_text("what do they say" + ENTER)
            wait_for(lambda: "Done reading." in screen.plain_text())
            mode(screen, "input")
            if check:
                check(screen)
            pipe.send_text(CTRL_D)

        with sandbox(client=client, approval=RecordingApproval(default=True)):
            for name in files:
                with open(name, "w", encoding="utf-8") as f:
                    f.write(f"contents of {name}\n")
            shown, screen = fullscreen(program.main._session, script)
        return screen, statuses

    def test_actions_show_on_one_row_while_they_run_and_fold_into_one_line(self):
        client = ScriptedClient([call("read_file", '{"path": "a.txt"}', id="1", index=0),
                                 call("read_file", '{"path": "b.txt"}', id="2", index=1)],
                                [call("read_file", '{"path": "a.txt"}', id="3")], [text("Done reading.")])
        screen, statuses = self.run_turn(client)
        quiet, full = rows(screen, False), rows(screen, True)
        self.assertEqual(quiet.count("● Reading file"), 3)  # each action keeps its one line; what it did is under Ctrl+O, or a click on it
        self.assertEqual(full.count("● Reading file"), 3)
        self.assertGreater(len(full), len(quiet))
        named = [s for s in statuses if s and "action" in s]
        self.assertEqual(named, ["Reading file (a.txt) · action 1", "Reading file (b.txt) · action 2", "Reading file (a.txt) · action 3"])
        self.assertRegex(quiet, r"\n  ▸ 3 actions · 2 files · \d+s\n")   # a.txt read twice is one file
        self.assertLess(quiet.index("Done reading."), quiet.index("▸ 3 actions"))
        self.assertIsNone(statuses[-1])                     # nothing is left running on the status row

    def test_a_reply_without_tools_gets_no_count(self):
        screen, statuses = self.run_turn(ScriptedClient([text("Done reading.")]))
        self.assertNotIn("▸", rows(screen, True))
        self.assertNotIn("action", " ".join(s for s in statuses if s))

    def test_a_task_list_is_not_counted_and_the_row_names_the_plans_step_instead(self):
        tasks = json.dumps({"tasks": [{"text": "Read both", "status": "in_progress"}]})
        client = ScriptedClient([call("update_tasks", tasks, id="t", index=0), call("read_file", '{"path": "a.txt"}', id="1", index=1)],
                                [text("Done reading.")])
        screen, statuses = self.run_turn(client)
        self.assertRegex(rows(screen, False), r"▸ 1 action · 1 file · \d+s")
        # with a checklist the row says where in it Eustace is, the same words the wait for the model uses
        self.assertEqual([s for s in statuses if s and "Reading" in s], ["Reading file (a.txt) · step 1 of 1"])
        self.assertIn("Thinking... step 1 of 1", statuses)

    def test_the_count_starts_again_with_each_request(self):
        client = ScriptedClient([call("read_file", '{"path": "a.txt"}', id="1")], [text("First.")],
                                [call("read_file", '{"path": "b.txt"}', id="2")], [text("Done reading.")])

        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("one" + ENTER)
            wait_for(lambda: "First." in screen.plain_text())
            mode(screen, "input")
            pipe.send_text("two" + ENTER)
            wait_for(lambda: "Done reading." in screen.plain_text())
            mode(screen, "input")
            pipe.send_text(CTRL_D)

        with sandbox(client=client, approval=RecordingApproval(default=True)):
            for name in ("a.txt", "b.txt"):
                open(name, "w").close()
            shown, screen = fullscreen(program.main._session, script)
        self.assertEqual(rows(screen, False).count("▸ 1 action · 1 file"), 2)

    def test_the_classic_layout_still_prints_each_step(self):
        client = ScriptedClient([call("read_file", '{"path": "a.txt"}', id="1")], [text("Done reading.")])
        with sandbox(client=client, approval=RecordingApproval(default=True)):
            open("a.txt", "w").close()
            agent.loop.run_agent_turn([{"role": "system", "content": "s"}, {"role": "user", "content": "read it"}])
            self.assertIn("● Reading file", output())
            self.assertNotIn("▸", output())

    def test_the_closing_line_counts_and_times_in_plain_words(self):
        security.checkpoints._ACTIVITY.update(using=[], changed=[])
        self.assertEqual(agent.loop._turn_summary(1, 0.4), "▸ 1 action · 0s")
        self.assertEqual(agent.loop._turn_summary(2, 59.4), "▸ 2 actions · 59s")
        self.assertEqual(agent.loop._turn_summary(12, 185.2), "▸ 12 actions · 3m 05s")
        security.checkpoints._ACTIVITY.update(using=["a.docx", "A.DOCX" if os.path.normcase("A") == "a" else "a.docx", "b.pdf"],
                             changed=[("b.pdf", True), ("c.txt", False)])
        self.assertEqual(agent.loop._turn_summary(4, 7), "▸ 4 actions · 3 files · 7s")

    def test_the_mark_keeps_moving_while_a_tool_runs(self):
        seen = {}

        def moved(screen, frames):
            """Waits for the mark to have moved this many times. Returns (how many times it had, how long it took):
            a busy test machine may take its time, so the wait is for the frames, not for a set time."""
            began = time.monotonic()
            while screen.frame < frames and time.monotonic() - began < 15:
                time.sleep(0.02)
            return screen.frame, time.monotonic() - began

        def session():
            screen = ui.view.SCREEN
            screen.set_status("Reading file (big.pdf) · action 1")   # nothing calls tick() while a tool runs
            seen["first"] = moved(screen, 3)
            screen.set_status("Reading file (other.pdf) · action 2")
            seen["second"] = moved(screen, 1)
            screen.set_status(None)

        with sandbox():
            fullscreen(session, lambda pipe, screen: None)
        for (frames, took), least in ((seen["first"], 3), (seen["second"], 1)):
            self.assertGreaterEqual(frames, least)
            self.assertLessEqual(frames, took / ui.star.STAR_FRAME_SECONDS + 2)      # one clock, at the star's pace, however often it is set

class SpeakerTests(SessionCase):
    @staticmethod
    def printed(renderable, width=60) -> str:
        sink = io.StringIO()
        Console(file=sink, width=width, **ui.theme.SCREEN_CONSOLE).print(renderable)
        return sink.getvalue()

    def test_every_line_of_the_users_message_carries_the_bar(self):
        with sandbox():
            out = self.printed(ui.commands._UserMessage("first line\nsecond line\n\nfourth after a gap"))
            plain = re.sub(r"\x1b\[[0-9;]*m", "", out).splitlines()
            self.assertEqual(len(plain), 4)
            for line in plain:
                self.assertTrue(line.startswith(" ▌ "), repr(line))
                self.assertEqual(cell_len(line), 59)   # the shade runs the whole width, short line or long
            self.assertEqual(plain[0].rstrip(), " ▌ first line")

    def test_a_long_message_wraps_inside_the_width_and_keeps_the_bar(self):
        with sandbox():
            out = self.printed(ui.commands._UserMessage("word " * 40), width=50)
            plain = re.sub(r"\x1b\[[0-9;]*m", "", out).splitlines()
            self.assertGreater(len(plain), 3)
            for line in plain:
                self.assertTrue(line.startswith(" ▌ "))
                self.assertLessEqual(cell_len(line), 50)
            self.assertEqual(" ".join(plain).count("word"), 40)   # and none of it is cut off at the edge

    def test_the_message_is_shaded_like_the_panels(self):
        with sandbox():
            panel = ";".join(str(int(ui.theme.THEME["panel"][i:i + 2], 16)) for i in (1, 3, 5))
            self.assertIn(f"48;2;{panel}", self.printed(ui.commands._UserMessage("hello")))

    def test_a_turn_is_a_timed_rule_the_marked_message_and_an_unlabelled_reply(self):
        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("what is on today" + ENTER)
            wait_for(lambda: "Two meetings." in screen.plain_text())
            mode(screen, "input")
            pipe.send_text(CTRL_D)

        with sandbox(client=ScriptedClient([text("Two meetings.")]), approval=RecordingApproval()):
            shown, screen = fullscreen(program.main._session, script)
        quiet = rows(screen, False)
        turn = quiet[quiet.index("What do you need done?"):]
        self.assertRegex(turn, r"\n─{20,} +\d\d?:\d\d [AP]M ?\n ▌ what is on today *\n\n  Two meetings\.")
        self.assertNotRegex(turn, r"(?m)^\s*You\s*$")
        self.assertNotRegex(turn, r"(?m)^\s*Eustace\s*$")
        self.assertNotIn(core.models.short_model_label(core.models.MODEL), quiet)        # the model's name is a detail
        self.assertIn(core.models.short_model_label(core.models.MODEL), rows(screen, True))

    def test_a_bare_question_has_no_label_in_the_view_and_keeps_it_in_the_classic_layout(self):
        ask = json.dumps({"question": "Which report?", "options": ["Weekly", "Monthly"]})

        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("summarize the report" + ENTER)
            mode(screen, "menu")
            pipe.send_text(DOWN + ENTER)
            wait_for(lambda: "On it." in screen.plain_text())
            mode(screen, "input")
            pipe.send_text(CTRL_D)

        with sandbox(client=ScriptedClient([call("ask_user", ask, id="q")], [text("On it.")]), approval=RecordingApproval()):
            shown, screen = fullscreen(program.main._session, script)
        self.assertNotRegex(shown, r"(?m)^\s*Eustace\s*$")
        with sandbox():
            toolset.web._ROUND["named"] = False
            with mock.patch.object(ui.widgets, "_ui_enabled", lambda: False), mock.patch("builtins.input", lambda *a: "1"):
                toolset.web.ask_user("Which report?", ["Weekly", "Monthly"])
            self.assertRegex(output(), r"(?m)^\s*Eustace\s*$")


class TopRowTests(SessionCase):
    @staticmethod
    def bar(screen, columns=140):
        class Size: rows = 36
        Size.columns = columns
        screen._size = lambda: Size
        return drawn(screen._bar_text())

    def test_the_last_request_is_not_in_the_top_row(self):
        with sandbox(), bare_screen() as screen:
            security.checkpoints._TURN["request"] = "I am back. I have to get x rays at 1300"
            bar = self.bar(screen)
            self.assertNotIn("x rays", bar)
            self.assertNotIn("New task", bar)
            self.assertTrue(bar.startswith(" Eustace  "))

    def test_it_names_the_folder_the_model_the_size_and_the_keys_state(self):
        with sandbox() as (ws, home), bare_screen() as screen:
            service.keystatus.API_STATUS.update(state="ok")
            security.checkpoints._TURN["tokens"] = 12345
            with mock.patch.object(ui.commands, "_short_folder", lambda: "~\\Projects\\Vultron"):
                bar = self.bar(screen)
            order = ["~\\Projects\\Vultron", core.models.short_model_label(core.models.MODEL), "~12.3k / 100k tokens", "● API key OK"]
            self.assertEqual(sorted(order, key=bar.index), order)
            self.assertEqual(cell_len(bar), 140)                 # it fills the row and ends at its edge
            self.assertTrue(bar.endswith("● API key OK "))
            security.checkpoints._TURN["tokens"] = 0
            self.assertNotIn("tokens", self.bar(screen))            # no size is better than "~0 tokens"

    def test_a_narrow_window_gives_up_the_size_then_the_model_then_the_folder(self):
        with sandbox(), bare_screen() as screen:
            service.keystatus.API_STATUS.update(state="ok")
            security.checkpoints._TURN["tokens"] = 12345
            security.permissions.PERMISSION_MODE = "auto"
            model = core.models.short_model_label(core.models.MODEL)
            with mock.patch.object(ui.commands, "_short_folder", lambda: "~\\Projects\\Vultron"):
                kept = []
                for columns in range(140, 12, -1):
                    bar = self.bar(screen, columns)
                    self.assertLessEqual(cell_len(bar), columns)
                    kept.append(tuple(part in bar for part in ("tokens", model, "Vultron", ">> AUTO", "API key OK")))
            self.assertEqual(kept[0], (True, True, True, True, True))
            # once a part is gone it stays gone, and they go in this order
            firsts = [next((i for i, row in enumerate(kept) if not row[n]), len(kept)) for n in range(5)]
            self.assertEqual(firsts, sorted(firsts))
            self.assertLess(firsts[0], firsts[1])
            self.assertLess(firsts[1], firsts[2])
            self.assertLess(firsts[2], firsts[3])
            for n in range(5):
                self.assertTrue(all(not row[n] for row in kept[firsts[n]:]))
            self.assertIn((False, False, False, False, True), kept)   # the key's state is the last thing left

    def test_the_folder_starts_at_the_users_own_folder_and_loses_its_middle_when_long(self):
        sep = os.sep
        home = sep.join(["", "Users", "1082194645A"])
        cases = {
            home: "~",
            sep.join([home, "Documents"]): f"~{sep}Documents",
            sep.join([home, "Local Documents", "1. Operational", "1. Ongoing Projects", "Vultron"]): f"~{sep}…{sep}1. Ongoing Projects{sep}Vultron",
            sep.join(["", "Users", "1082194645A-other", "x"]): sep.join(["", "Users", "1082194645A-other", "x"]),   # only looks like it
            sep.join(["", "srv", "share", "a" * 20, "b" * 20, "Reports"]): f"{sep}…{sep}{'b' * 20}{sep}Reports",
        }
        for cwd, expected in cases.items():
            with mock.patch.object(os, "getcwd", lambda cwd=cwd: cwd), mock.patch.object(os.path, "expanduser", lambda _: home):
                shown = ui.commands._short_folder()
            self.assertEqual(shown, expected, cwd)
            self.assertLessEqual(cell_len(shown), ui.commands.FOLDER_ROOM)
            self.assertNotIn("1082194645A" + sep, shown + sep if expected.startswith("~") else "")
        with mock.patch.object(os, "getcwd", lambda: sep.join([home, "x" * 80])), mock.patch.object(os.path, "expanduser", lambda _: home):
            shown = ui.commands._short_folder()
            self.assertEqual(cell_len(shown), ui.commands.FOLDER_ROOM)       # one name longer than the row: its end is kept
            self.assertTrue(shown.startswith("…") and shown.endswith("xxx"))

    def test_the_size_follows_the_conversation(self):
        def script(pipe, screen):
            mode(screen, "input")
            seen["at_start"] = security.checkpoints._TURN["tokens"]              # the instructions Eustace starts with
            self.assertIn(f"~{ui.commands._short_count(seen['at_start'])} / 100k tokens", self.bar(screen))
            pipe.send_text("tell me a long story" + ENTER)
            wait_for(lambda: "The end." in screen.plain_text())
            mode(screen, "input")
            seen["after_reply"] = security.checkpoints._TURN["tokens"]
            self.assertIn(f"~{ui.commands._short_count(seen['after_reply'])} / 100k tokens", self.bar(screen))
            pipe.send_text("/clear" + ENTER)
            wait_for(lambda: "New conversation" in screen.plain_text())
            mode(screen, "input")
            seen["after_clear"] = security.checkpoints._TURN["tokens"]
            pipe.send_text(CTRL_D)

        seen = {}
        story = "Once upon a time. " * 400 + "The end."
        with sandbox(client=ScriptedClient([text(story)]), approval=RecordingApproval()):
            fullscreen(program.main._session, script)
        self.assertGreater(seen["at_start"], 0)
        self.assertGreaterEqual(seen["after_reply"], seen["at_start"] + len(story) // 4)
        self.assertEqual(seen["after_clear"], seen["at_start"])

class MenuWindowTests(unittest.TestCase):
    def test_a_short_list_is_shown_whole(self):
        self.assertEqual(ui.widgets._menu_window(0, None), (0, 0))
        self.assertEqual(ui.widgets._menu_window(ui.widgets.MENU_ROWS, 3), (0, ui.widgets.MENU_ROWS))

    def test_a_long_list_shows_the_stretch_around_the_highlight(self):
        rows_ = ui.widgets.MENU_ROWS
        self.assertEqual(ui.widgets._menu_window(40, None), (0, rows_))
        self.assertEqual(ui.widgets._menu_window(40, 0), (0, rows_))
        self.assertEqual(ui.widgets._menu_window(40, 20), (20 - rows_ // 2, 20 - rows_ // 2 + rows_))
        self.assertEqual(ui.widgets._menu_window(40, 39), (40 - rows_, 40))
        for current in range(40):
            first, last = ui.widgets._menu_window(40, current)
            self.assertTrue(first <= current < last)
            self.assertEqual(last - first, rows_)

    def test_a_long_menu_scrolls_and_can_start_on_a_choice(self):
        options = [(f"k{i}", f"choice {i}") for i in range(1, 15)]   # more than nine: used to fail on the key "10"
        with sandbox(), keys(ENTER):
            self.assertEqual(ui.widgets._ask_menu("Which?", options, index=11), "k12")
        with sandbox(), keys(DOWN * 12, ENTER):
            self.assertEqual(ui.widgets._ask_menu("Which?", options, index=0), "k13")
        with sandbox(), keys(ENTER, ESC):   # with nothing highlighted, Enter still cannot choose
            self.assertIsNone(ui.widgets._ask_menu("Which?", options))


class PickerTests(SessionCase):
    def saved_sessions(self):
        """Three saved conversations, oldest first, and this run's own autosave as the newest."""
        for n, (name, first) in enumerate([("vultron", "Brief me on the Vultron emails"), ("msl", "Draft the MSL-100 removal note"),
                                           ("leave", "When is everyone on leave in January")]):
            agent.sessions.save_session([{"role": "system", "content": "s"}, {"role": "user", "content": first},
                              {"role": "assistant", "content": f"reply about {name}"}], name=name, quiet=True)
            path = os.path.join(agent.sessions.SESSIONS_DIR, name + ".json")
            os.utime(path, (1_700_000_000 + n * 60, 1_700_000_000 + n * 60))
        agent.sessions.save_session([{"role": "system", "content": "s"}, {"role": "user", "content": "the conversation in this window"}], quiet=True)

    def run_commands(self, script, client=None):
        state = {}

        def session():
            core.term.console.print("ready")
            messages = [{"role": "system", "content": "s"}]
            box = {"messages": messages}
            state["box"] = box
            while True:
                typed_text = ui.commands._read_user_input(box["messages"])
                if typed_text.strip() == "/quit":
                    return
                name, _, arg = typed_text.strip().partition(" ")
                ui.tips.COMMANDS[name][1](box, arg.strip())

        with sandbox(client=client or ScriptedClient(), approval=RecordingApproval()):
            self.saved_sessions()
            shown, screen = fullscreen(session, script)
            return shown, screen, state["box"], core.models.MODEL, core.models.load_saved_model()

    def test_resume_lists_the_saved_conversations_and_enter_takes_the_newest_earlier_one(self):
        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("/resume" + ENTER)
            mode(screen, "menu")
            seen["question"] = screen._request["question"]
            seen["labels"] = [label for _, label in screen._request["options"]]
            seen["start"] = screen._request["index"]
            pipe.send_text(ENTER)
            wait_for(lambda: "Picked up" in screen.plain_text())
            mode(screen, "input")
            pipe.send_text("/quit" + ENTER)

        seen = {}
        shown, screen, box, *_ = self.run_commands(script)
        self.assertEqual(seen["question"], "Resume which conversation?")
        self.assertEqual(len(seen["labels"]), 3)                                 # the conversation already open is not offered
        self.assertTrue(seen["labels"][0].startswith("When is everyone on leave in January  ·  1 request · "))
        self.assertTrue(seen["labels"][2].startswith("Brief me on the Vultron emails"))
        self.assertEqual(seen["start"], 0)
        self.assertIn("reply about leave", json.dumps(box["messages"]))

    def test_the_arrows_choose_another_and_sessions_opens_the_same_list(self):
        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("/sessions" + ENTER)
            mode(screen, "menu")
            pipe.send_text(DOWN)
            wait_for(lambda: screen._request.get("index") == 1)
            pipe.send_text(DOWN + UP + DOWN)
            wait_for(lambda: screen._request.get("index") == 2)
            pipe.send_text(ENTER)
            wait_for(lambda: "Picked up" in screen.plain_text())
            mode(screen, "input")
            pipe.send_text("/quit" + ENTER)

        shown, screen, box, *_ = self.run_commands(script)
        self.assertIn("reply about vultron", json.dumps(box["messages"]))

    def test_resuming_empties_the_screen_and_draws_the_earlier_conversation_again(self):
        def script(pipe, screen):
            mode(screen, "input")
            seen["start"] = screen.plain_text()
            pipe.send_text("/resume" + ENTER)
            mode(screen, "menu")
            seen["menu"] = menu_text(screen)
            pipe.send_text(DOWN)
            wait_for(lambda: screen._request.get("index") == 1)
            seen["menu_moved"] = menu_text(screen)
            pipe.send_text(ENTER)
            wait_for(lambda: "Picked up" in screen.plain_text())
            mode(screen, "input")
            seen["resumed"], seen["started"] = screen.plain_text(), screen.started
            pipe.send_text("/new" + ENTER)
            wait_for(lambda: "New conversation" in screen.plain_text())
            mode(screen, "input")
            seen["new"], seen["started_after_new"] = screen.plain_text(), screen.started
            pipe.send_text("/quit" + ENTER)

        seen = {}
        self.run_commands(script)
        self.assertIn("ready", seen["start"])
        # under the list: where the highlighted conversation left off, in the same number of rows for each
        self.assertIn("Eustace said: reply about leave", seen["menu"])
        self.assertIn("Eustace said: reply about msl", seen["menu_moved"])
        self.assertNotIn("reply about leave", seen["menu_moved"])
        self.assertEqual(seen["menu"].count("\n"), seen["menu_moved"].count("\n"))
        # the earlier conversation is on screen, and nothing from before it is
        self.assertNotIn("ready", seen["resumed"])
        self.assertNotIn("/resume", seen["resumed"].split("Picked up")[0])
        self.assertIn(" ▌ Draft the MSL-100 removal note", seen["resumed"])
        self.assertIn("\n  reply about msl", seen["resumed"])
        self.assertLess(seen["resumed"].index("reply about msl"), seen["resumed"].index("Picked up"))
        self.assertTrue(seen["started"])
        # a new conversation starts on the start screen, with none of the one before it
        self.assertNotIn("reply about msl", seen["new"])
        self.assertNotIn("Picked up", seen["new"])
        self.assertIn("What do you need done?", seen["new"])
        self.assertIn("/resume goes back to", seen["new"])              # ... which says how to get back
        self.assertFalse(seen["started_after_new"])

    def test_a_new_conversation_starts_on_an_empty_screen(self):
        from test_screen import bare_screen
        with sandbox(approval=RecordingApproval()), bare_screen() as screen:
            saved = ui.view.SCREEN, core.term.console
            ui.view.SCREEN, core.term.console = screen, screen.console
            try:
                for n in range(200):
                    core.term.console.print(f"line {n}")
                screen.started = True
                screen.set_preview("half a reply")
                core.term.console.print("a question without its newline? ", end="")
                ui.commands._cmd_new({"messages": [{"role": "system", "content": "s"}]}, "")
                shown = screen.plain_text()
            finally:
                ui.view.SCREEN, core.term.console = saved
        self.assertEqual((screen.started, screen.preview), (False, ""))
        self.assertNotIn("line 199", shown)
        self.assertNotIn("a question without", shown)
        self.assertLess(len(shown.splitlines()), 40)

    def test_escape_resumes_nothing(self):
        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("/resume" + ENTER)
            mode(screen, "menu")
            pipe.send_text(ESC)
            wait_for(lambda: "Nothing resumed." in screen.plain_text())
            mode(screen, "input")
            pipe.send_text("/quit" + ENTER)

        shown, screen, box, *_ = self.run_commands(script)
        self.assertEqual(box["messages"], [{"role": "system", "content": "s"}])
        self.assertNotIn("Picked up", shown)

    def test_a_typed_name_still_resumes_without_the_list(self):
        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("/resume msl" + ENTER)
            wait_for(lambda: "Picked up" in screen.plain_text())
            self.assertNotEqual(screen.mode, "menu")
            mode(screen, "input")
            pipe.send_text("/quit" + ENTER)

        shown, screen, box, *_ = self.run_commands(script)
        self.assertIn("reply about msl", json.dumps(box["messages"]))

    def test_with_nothing_saved_resume_says_so(self):
        with sandbox(), keys(), mock.patch.object(ui.widgets, "_ask_menu", side_effect=AssertionError("no list to show")):
            box = {"messages": [{"role": "system", "content": "s"}]}
            ui.commands._cmd_resume(box, "")
            self.assertIn("No saved conversations yet", output())

    def test_without_the_input_box_the_typed_forms_are_unchanged(self):
        with sandbox():   # the harness has no console: the plain prompt
            self.saved_sessions()
            box = {"messages": [{"role": "system", "content": "s"}]}
            with mock.patch.object(ui.widgets, "_ask_menu", side_effect=AssertionError("no arrow keys here")):
                ui.commands._cmd_sessions(box, "")
                self.assertIn("Saved conversations", output())
                ui.commands._cmd_resume(box, "")   # as before: the newest one from an earlier run
            self.assertIn("reply about leave", json.dumps(box["messages"]))

    def models(self):
        return [m for m, _ in core.backend.AVAILABLE_MODELS]

    def test_model_lists_the_models_starting_on_the_one_in_use(self):
        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("/model" + ENTER)
            mode(screen, "menu")
            seen["labels"] = [label for _, label in screen._request["options"]]
            seen["start"] = screen._request["index"]
            pipe.send_text(DOWN + ENTER)
            wait_for(lambda: "Switched model to" in screen.plain_text())
            mode(screen, "input")
            pipe.send_text("/quit" + ENTER)

        seen = {}
        with mock.patch.object(service.keystatus, "_live_models", lambda: []):
            models = self.models()
            before = core.models.MODEL
            shown, screen, box, model, saved_model = self.run_commands(script)
        at = models.index(before)
        self.assertEqual(seen["start"], at)
        self.assertIn("(active)", seen["labels"][at])
        self.assertEqual(sum("(active)" in label for label in seen["labels"]), 1)
        self.assertEqual(model, models[(at + 1) % len(models)])
        self.assertEqual(saved_model, model)
        self.assertNotIn("Select AI Model", shown)   # the table belongs to the plain prompt

    def test_escape_keeps_the_model_and_a_typed_name_skips_the_list(self):
        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("/model" + ENTER)
            mode(screen, "menu")
            pipe.send_text(ESC)
            wait_for(lambda: "Still using" in screen.plain_text())
            mode(screen, "input")
            seen["after_escape"] = core.models.MODEL
            pipe.send_text(f"/model {target}" + ENTER)
            wait_for(lambda: "Switched model to" in screen.plain_text())
            self.assertNotEqual(screen.mode, "menu")
            mode(screen, "input")
            pipe.send_text("/quit" + ENTER)

        seen = {}
        with mock.patch.object(service.keystatus, "_live_models", lambda: []):
            before = core.models.MODEL
            target = next(m for m in self.models() if m != before and m.endswith("-withtools"))
            shown, screen, box, model, _ = self.run_commands(script)
        self.assertEqual(seen["after_escape"], before)
        self.assertEqual(model, target)


class ClassicPanelTests(unittest.TestCase):
    def test_the_classic_layouts_panels_are_square_in_a_font_without_rounded_corners(self):
        # (what the console prints cannot be compared here: the harness on Windows captures it in a code page
        # without box characters)
        with sandbox():
            ui.status._refresh_star()
            self.assertIs(ui.status._panel_box(), box.ROUNDED)   # the star font, and any hosted terminal: as before
            ui.status._console_lacks_star_font = lambda: True
            ui.status._refresh_star()
            self.assertIs(ui.status._panel_box(), box.SQUARE)
            self.assertTrue(set("┌┐└┘") <= set(str(ui.status._panel_box())))

    def test_no_panel_asks_for_rounded_corners_outright(self):
        self.assertNotIn("box=box.ROUNDED", program_source())


class PersonaTests(unittest.TestCase):
    def test_the_persona_rules_out_filler_openers_and_em_dashes_and_uses_neither(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "system_prompt.md"), encoding="utf-8") as f:
            persona = f.read()
        self.assertIn("em dash", persona)
        self.assertIn("Smart play", persona)        # named as what not to open with
        self.assertNotIn("—", persona)              # it does not model what it rules out

    def test_a_dash_the_model_writes_reaches_the_screen_unchanged(self):
        # "earned-go" on the work PC looked like a lost dash. Nothing here loses it: in a one-cell font an em
        # dash is drawn one cell wide, which reads as a hyphen. The persona now asks for no em dashes.
        with sandbox(), bare_screen() as screen:
            screen.console.print(agent.calls._render_markdown(security.paths._sanitize_for_display("Well earned—go enjoy lunch")))
            self.assertIn("earned—go", screen.plain_text())


if __name__ == "__main__":
    unittest.main()
