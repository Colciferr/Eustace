"""Typing while Eustace works (2.17.0): the full-screen view's box stays open, and what is sent from it joins the
request under way at its next step. Esc still stops at once, and nothing is ever sent by itself after a stop."""
import json
import threading
import time
import unittest

from _harness import ScriptedClient, RecordingApproval, sandbox, text, call
from rich.cells import cell_len
from eustace import agent, core, program, security, service, toolset, ui
from test_screen import fullscreen, bare_screen, wait_for, mode, ENTER, ESC, CTRL_D


class GatedClient(ScriptedClient):
    """Holds the reply to each request until the test lets it go, so keys can be typed "while Eustace works"."""

    def __init__(self, *rounds):
        super().__init__(*rounds)
        self.gates = [threading.Event() for _ in rounds]

    def _create(self, **kwargs):
        gate = self.gates[len(self.requests)]
        stream = super()._create(**kwargs)

        def held():
            gate.wait(10)
            yield from stream
        return held()


class Base(unittest.TestCase):
    def setUp(self):
        saved = (service.client._init_client, core.models.MODEL, agent.sessions.AUTOSAVE_NAME, security.checkpoints._TURN["id"], security.checkpoints._TURN.get("request", ""))
        service.client._init_client = lambda: None

        def restore():
            service.client._init_client, core.models.MODEL, agent.sessions.AUTOSAVE_NAME, security.checkpoints._TURN["id"], security.checkpoints._TURN["request"] = saved
            toolset.plan.set_tasks([])
        self.addCleanup(restore)


class SteeringTests(Base):
    def test_a_message_sent_while_eustace_works_joins_the_request_at_its_next_step(self):
        client = GatedClient([call("list_directory", "{}", id="c1")], [text("Done, and kept short.")])

        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("list my files" + ENTER)
            wait_for(lambda: len(client.requests) == 1)
            mode(screen, "busy")
            pipe.send_text("keep it short")
            wait_for(lambda: screen.input_buf.text == "keep it short")
            self.assertIn("send to Eustace now", "".join(t for _, t in screen._hint_text()))
            pipe.send_text(ENTER)
            wait_for(lambda: list(screen.queued) == ["keep it short"])
            self.assertIn("Sending at the next step: keep it short", "".join(t for _, t in screen._queued_text()))
            client.gates[0].set()                       # the tool call arrives and runs; the next step takes the message
            wait_for(lambda: len(client.requests) == 2)
            self.assertEqual(list(screen.queued), [])
            client.gates[1].set()
            wait_for(lambda: "Done, and kept short." in screen.transcript.plain_text())
            mode(screen, "input")
            pipe.send_text(CTRL_D)

        with sandbox(client=client, approval=RecordingApproval()):
            shown, _ = fullscreen(program.main._session, script)
        sent = client.requests[1]["messages"]
        self.assertEqual([m["role"] for m in sent[1:]], ["user", "assistant", "tool", "user"])
        self.assertEqual(sent[-1], {"role": "user", "content": agent.loop.STEERING_NOTE + "keep it short"})   # no mark on the wire
        self.assertEqual(agent.sessions._typed_request(sent[-1]), "keep it short")
        self.assertIn(" ▌ keep it short", shown)
        self.assertIn("while Eustace worked", shown)
        self.assertEqual(len(client.requests), 2)       # it started no request of its own

    def test_sent_during_the_final_answer_it_becomes_the_next_request(self):
        client = GatedClient([text("First answer.")], [text("Second answer.")])

        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("one" + ENTER)
            wait_for(lambda: len(client.requests) == 1)
            pipe.send_text("two" + ENTER)
            wait_for(lambda: list(screen.queued) == ["two"])
            client.gates[0].set()
            wait_for(lambda: len(client.requests) == 2)
            client.gates[1].set()
            wait_for(lambda: "Second answer." in screen.transcript.plain_text())
            mode(screen, "input")
            pipe.send_text(CTRL_D)

        with sandbox(client=client, approval=RecordingApproval()):
            fullscreen(program.main._session, script)
        self.assertEqual(client.requests[1]["messages"][-1], {"role": "user", "content": "two"})

    def test_esc_stops_at_once_and_puts_what_was_sent_back_in_the_box(self):
        client = GatedClient([text("never shown")])

        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("long one" + ENTER)
            wait_for(lambda: len(client.requests) == 1)
            pipe.send_text("also do this" + ENTER)
            wait_for(lambda: list(screen.queued) == ["also do this"])
            pipe.send_text("half typed")
            wait_for(lambda: screen.input_buf.text == "half typed")
            pipe.send_text(ESC)
            wait_for(lambda: "Stopped by user" in screen.transcript.plain_text())
            mode(screen, "input")
            wait_for(lambda: screen.input_buf.text == "also do this\nhalf typed")
            self.assertEqual(list(screen.queued), [])
            time.sleep(0.2)
            self.assertEqual(len(client.requests), 1)              # nothing was sent by itself
            client.gates[0].set()
            pipe.send_text(CTRL_D + CTRL_D)                        # Ctrl+D leaves only an empty box: clear it first
            screen.close()

        with sandbox(client=client, approval=RecordingApproval()):
            shown, _ = fullscreen(program.main._session, script)
        self.assertNotIn("never shown", shown)

    def test_a_command_sent_while_working_waits_for_the_request_to_end(self):
        client = GatedClient([call("list_directory", "{}", id="c1")], [text("Listed.")])

        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("list" + ENTER)
            wait_for(lambda: len(client.requests) == 1)
            pipe.send_text("/status" + ENTER)
            wait_for(lambda: list(screen.queued) == ["/status"])
            client.gates[0].set()
            wait_for(lambda: len(client.requests) == 2)
            self.assertEqual(list(screen.queued), ["/status"])     # the next step did not take it
            client.gates[1].set()
            wait_for(lambda: "Endpoint:" in screen.transcript.plain_text())
            mode(screen, "input")
            pipe.send_text(CTRL_D)

        with sandbox(client=client, approval=RecordingApproval()):
            shown, _ = fullscreen(program.main._session, script)
        self.assertLess(shown.index("Listed."), shown.index("Endpoint:"))
        self.assertNotIn("/status", json.dumps(client.requests[1]["messages"]))

    def test_an_approval_question_takes_the_keys_and_the_box_comes_back_with_its_text(self):
        client = GatedClient([call("write_file", json.dumps({"path": "a.txt", "content": "x"}), id="w")], [text("Saved.")])

        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("make a file" + ENTER)
            wait_for(lambda: len(client.requests) == 1)
            pipe.send_text("typed ahead")
            wait_for(lambda: screen.input_buf.text == "typed ahead")
            client.gates[0].set()
            mode(screen, "menu")
            pipe.send_text("1")
            wait_for(lambda: screen._request.get("index") == 0)
            self.assertEqual(screen.input_buf.text, "typed ahead")  # the digit chose; it was not typed into the box
            pipe.send_text(ENTER)
            wait_for(lambda: len(client.requests) == 2)
            client.gates[1].set()
            wait_for(lambda: "Saved." in screen.transcript.plain_text())
            mode(screen, "input")
            self.assertEqual(screen.input_buf.text, "typed ahead")
            self.assertEqual(list(screen.queued), [])
            pipe.send_text("\x03" + CTRL_D)

        with sandbox(client=client) as (ws, _):
            fullscreen(program.main._session, script)

    def test_the_key_row_says_the_box_works_and_arrows_scroll_only_while_it_is_empty(self):
        with sandbox(), bare_screen() as screen:
            self.assertEqual(screen.mode, "busy")
            hint = "".join(t for _, t in screen._hint_text())
            self.assertIn("Esc stop", hint)
            self.assertIn("Type to add to this request", hint)
            screen.input_buf.text = "something"
            self.assertIn("Enter send to Eustace now", "".join(t for _, t in screen._hint_text()))
            self.assertEqual(screen._queued_text(), [])
            screen.queued.extend(["one", "two " * 200, "three", "four"])
            rows = "".join(t for _, t in screen._queued_text()).split("\n")
            self.assertEqual(len(rows), 3)                          # never more than three rows above the box
            self.assertTrue(all(cell_len(row) <= screen.body_size()[0] for row in rows))
            self.assertEqual(screen.take_steering(), ["one", "two " * 200, "three", "four"])
            # With the box in focus Esc also begins every Alt+key. Stopping must not wait to see whether one
            # follows, so its binding is eager, and no key that begins with Esc is bound while Eustace works.
            screen.input_buf.text = ""
            stops = [b for b in screen.app.key_bindings.bindings if [str(getattr(k, "value", k)) for k in b.keys] == ["escape"] and b.filter()]
            self.assertTrue(stops and all(b.eager() for b in stops))
            self.assertFalse([b for b in screen.app.key_bindings.bindings
                              if len(b.keys) > 1 and str(getattr(b.keys[0], "value", b.keys[0])) == "escape" and b.filter()])

    def test_a_request_that_fails_keeps_what_the_user_added_in_its_record(self):
        def fails():
            raise RuntimeError("HTTP 500")
            yield

        client = GatedClient([call("list_directory", "{}", id="c1")], fails)

        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("list" + ENTER)
            wait_for(lambda: len(client.requests) == 1)
            pipe.send_text("and count them" + ENTER)
            wait_for(lambda: list(screen.queued) == ["and count them"])
            client.gates[0].set()
            wait_for(lambda: len(client.requests) == 2)                 # the step took the first message
            pipe.send_text("later" + ENTER)
            wait_for(lambda: list(screen.queued) == ["later"])
            client.gates[1].set()
            wait_for(lambda: agent.loop.FAILED_HEADING in screen.transcript.plain_text())
            mode(screen, "input")
            wait_for(lambda: screen.input_buf.text == "later")          # not sent by itself after a failure
            self.seen = [m for m in cli_state["messages"]]
            pipe.send_text("\x03" + CTRL_D)

        cli_state = {}
        real = ui.startscreen._submit

        def submit(state, user_input):
            cli_state["messages"] = state["messages"]
            return real(state, user_input)

        with sandbox(client=client, approval=RecordingApproval()):
            saved, ui.startscreen._submit = ui.startscreen._submit, submit
            try:
                fullscreen(program.main._session, script)
            finally:
                ui.startscreen._submit = saved
        note = self.seen[-1]["content"]
        self.assertIn("Response failed with an error", note)
        self.assertIn("The user added while it ran:\n- and count them", note)
        self.assertEqual(len(client.requests), 2)

    def test_stopping_a_command_also_puts_what_was_sent_back(self):
        class Stops(ScriptedClient):
            def _create(self, **kwargs):
                raise KeyboardInterrupt

        def session():
            ui.view.SCREEN.queued.append("sent during /compact")
            state = {"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "a"},
                                  {"role": "assistant", "content": "b"}]}
            try:
                ui.startscreen._submit(state, "/compact")
            except KeyboardInterrupt:
                agent.loop._unsend()
            self.text = ui.commands._read_user_input(state["messages"])

        def script(pipe, screen):
            mode(screen, "input")
            wait_for(lambda: screen.input_buf.text == "sent during /compact")
            pipe.send_text(" and edited" + ENTER)

        with sandbox(client=Stops()):
            fullscreen(session, script)
        self.assertEqual(self.text, "sent during /compact and edited")

    def test_the_classic_layout_has_no_box_to_take_from(self):
        messages = [{"role": "user", "content": "x"}]
        with sandbox():
            agent.loop._take_steering(messages)
        self.assertEqual(len(messages), 1)


if __name__ == "__main__":
    unittest.main()
