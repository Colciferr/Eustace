"""The view in a window of its own (eustace/ui/window_view.py): the local server, what the page is told and what
it may send, and when Eustace takes another view instead. The page is played here by a small client that speaks
to the server as the page's script does."""

import html
import http.client
import importlib
import inspect
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from _harness import ScriptedClient, RecordingApproval, output, sandbox, text, call
from eustace import agent, core, install, program, security, service, ui

wv = importlib.import_module("eustace.ui.window_view")


class Page:
    """Stands in for the page: follows the events and keeps what a page would show."""

    def __init__(self, url: str):
        self.host, self.base = url.split("/")[2], "/" + url.split("/", 3)[3]
        self.state, self.box, self.events, self.cond = None, [], [], threading.Condition()
        self.conn = http.client.HTTPConnection(self.host, timeout=10)
        self.conn.connect()
        self.sock = self.conn.sock   # the response takes the connection's own reference away
        self.conn.request("GET", self.base + "events")
        self.response = self.conn.getresponse()
        threading.Thread(target=self._follow, daemon=True).start()

    def _follow(self):
        try:
            while True:
                line = self.response.readline()
                if not line:
                    break
                if line.startswith(b"data: "):
                    event = json.loads(line[6:])
                    with self.cond:
                        self.events.append(event)
                        if event["t"] == "all":
                            self.state = event["state"]
                        elif event["t"] == "set":
                            self.state.update(event["set"])
                        elif event["t"] == "item":
                            items = [i for i in self.state["items"] if i["n"] != event["item"]["n"]]
                            self.state["items"] = sorted(items + [event["item"]], key=lambda i: i["n"])
                        elif event["t"] == "clear":
                            self.state["items"], self.state["preview"] = [], ""
                        elif event["t"] == "drop":
                            self.state["items"] = [i for i in self.state["items"] if i["kind"] != event["kind"]]
                        elif event["t"] == "box":
                            self.box.append(event["text"])
                        self.cond.notify_all()
        except (OSError, ValueError):
            pass

    def until(self, test, what="the page"):
        with self.cond:
            if not self.cond.wait_for(lambda: self.state is not None and test(self.state), timeout=10):
                raise AssertionError(f"{what} never came: {json.dumps(self.state)[:1500]}")
        return self.state

    def post(self, what: str, data=None, headers=None, base=None) -> int:
        conn = http.client.HTTPConnection(self.host, timeout=10)
        body = json.dumps(data or {}).encode() if not isinstance(data, bytes) else data
        conn.request("POST", (base or self.base) + "api/" + what, body, {"Content-Type": "application/json", **(headers or {})})
        status = conn.getresponse().status
        conn.close()
        return status

    def html(self) -> str:
        return "\n".join(part["h"] for item in self.state["items"] for part in item["parts"])

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)   # the reader on the other thread keeps the socket open otherwise
        except (OSError, AttributeError):
            pass
        self.conn.close()


class WindowCase(unittest.TestCase):
    def setUp(self):
        self.urls = []
        patches = [mock.patch.object(wv._WindowView, "launch", staticmethod(self.urls.append)),
                   mock.patch.object(wv, "GONE_SECONDS", 0.6), mock.patch.object(wv, "BYE_SECONDS", 0.2),
                   mock.patch.object(wv, "_console_note", lambda text: None),
                   mock.patch.object(wv, "startup_animation", lambda: "")]   # tests/test_logo.py has the animation of a start
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.pages = []

    def start(self, work, page=True):
        """Runs work(view) under the view, on a thread that stands in for the main one. Returns (view, page)."""
        view = wv._WindowView()
        self.thread = threading.Thread(target=lambda: view.run(lambda: work(view)), daemon=True)
        self.thread.start()
        for _ in range(200):
            if self.urls:
                break
            time.sleep(0.01)
        self.addCleanup(self.finish, view)
        return view, (self.page(view) if page else None)

    def page(self, view):
        page = Page(self.urls[-1])
        self.pages.append(page)
        page.until(lambda s: True)
        return page

    def finish(self, view):
        for page in self.pages:
            page.close()
        self.thread.join(timeout=8)
        self.assertFalse(self.thread.is_alive(), "the view did not end")

    def ended(self):
        self.thread.join(timeout=8)
        self.assertFalse(self.thread.is_alive(), "the view did not end")


class ConversationTests(WindowCase):
    def test_a_request_from_typing_to_the_reply(self):
        got = []

        def work(view):
            view.console.print("[bold cyan]Eustace[/bold cyan] is here")
            view.offer(["Where does it stand?", "Draft a reply to "])
            got.append(view.read_input())
            view.set_status("Thinking...")
            view.print_detail("● [cyan]read_file[/cyan] PROJECT.md")
            view.print_detail("  42 lines")
            view.console.print("part one, ", end="")
            view.console.print("part two")
            view.set_preview("## Where it")
            view.tick()
            view.set_preview("")
            view.console.print(Markdown("## Where it stands\n\nThe **award** has no spare days."))
            view.set_status(None)
            got.append(view.read_input())

        view, page = self.start(work)
        state = page.until(lambda s: s["mode"] == "input" and len(s["items"]) == 3)
        self.assertEqual([i["kind"] for i in state["items"]], ["plain", "starter", "starter"])
        self.assertEqual(state["items"][2]["fill"], "Draft a reply to ")
        self.assertIn('<span class="c6 bold">Eustace</span> is here', state["items"][0]["parts"][0]["h"])
        self.assertIn("/remember", [name for name, _ in state["commands"]])      # the list under "/": what has no button, in plain words
        self.assertNotIn("/status", [name for name, _ in state["commands"]])
        self.assertTrue(all(name in ui.tips.COMMANDS and "[" not in what for name, what in state["commands"]))
        self.assertEqual(page.post("send", {"text": "Where does it stand?"}), 200)
        state = page.until(lambda s: s["mode"] == "input" and s["ask"]["id"] == 2)
        self.assertEqual(got, ["Where does it stand?"])
        self.assertEqual([i["kind"] for i in state["items"]], ["plain", "tool", "plain", "reply"])     # the starters went with the first message
        tool = state["items"][1]["parts"]
        self.assertEqual([p["d"] for p in tool], [False, True])
        self.assertIn("read_file", tool[0]["h"])
        self.assertEqual(len(state["items"][2]["parts"]), 2)                                            # a line left open took the next print
        self.assertIn("<h2>Where it stands</h2>", state["items"][3]["parts"][0]["h"])
        self.assertIn("<strong>award</strong>", page.html())
        self.assertIn("<h2>Where it</h2>\n", [e["set"]["preview"] for e in page.events if e["t"] == "set" and "preview" in e["set"]])
        self.assertEqual((state["preview"], state["status"]), ("", None))
        self.assertEqual(view.plain_text().splitlines()[:4], ["Eustace is here", "● read_file PROJECT.md", "  42 lines", "part one, part two"])
        page.post("send", {"text": "/exit"})
        self.ended()
        self.assertEqual((got[1], view.error), ("/exit", None))
        page.until(lambda s: s["ended"])

    def test_what_a_document_or_the_model_writes_cannot_become_a_script(self):
        def work(view):
            view.console.print("<script>alert(1)</script> <img src=x onerror=alert(2)>", markup=False)
            view.print_detail("● tool <b onmouseover=alert(3)>")
            view.console.print(Markdown("<script>alert(4)</script>\n\n[x](javascript:alert(5)) [y](https://example.com/a) ![p](https://example.com/p.png)\n\n<div onclick=alert(6)>d</div>"))
            view.offer(["<i>starter</i>"])
            view.ask_menu("<u>question</u>", [("y", "<b>Allow</b>")])

        view, page = self.start(work)
        state = page.until(lambda s: s["mode"] == "menu")
        shown = page.html()
        for raw in ("<script", "<img", "<b ", "<div", "<i>", 'href="javascript'):
            self.assertNotIn(raw, shown, raw)
        self.assertIn("&lt;script&gt;alert(4)&lt;/script&gt;", shown)
        self.assertIn("[x](javascript:alert(5))", shown)                 # not a link at all: shown as it was written
        self.assertIn('<a href="#" target="_blank"', wv.reply_html("[f](file:///C:/x) [d](data:text/html,x)").replace('href="#" target="_blank" rel="noopener noreferrer">d', "") + '<a href="#" target="_blank"')
        self.assertIn('<a href="https://example.com/a" target="_blank" rel="noopener noreferrer">y</a>', shown)
        self.assertEqual(state["ask"]["question"], "<u>question</u>")     # the page puts a question and its choices in as text, never as HTML
        page.post("answer", {"id": state["ask"]["id"], "key": "y"})
        self.ended()

    def test_a_table_is_drawn_at_the_width_the_page_says(self):
        def work(view):
            view.read_input()
            table = Table(expand=True)
            table.add_column("Task")
            table.add_row("x")
            view.console.print(table)
            view.read_input()

        view, page = self.start(work)
        page.until(lambda s: s["mode"] == "input")
        for columns, want in ((50, 50), (5, wv.COLUMN_RANGE[0]), (9999, wv.COLUMN_RANGE[1]), ("wide", wv.COLUMN_RANGE[1]), (float("nan"), wv.COLUMN_RANGE[1]), (50, 50)):
            page.post("size", {"columns": columns})
            self.assertEqual(view.console.size.width, want)
        page.post("send", {"text": "go"})
        state = page.until(lambda s: s["mode"] == "input" and s["items"])
        self.assertEqual({len(line) for line in view.plain_text().splitlines()}, {50})
        page.post("send", {"text": "/exit"})
        self.ended()

    def test_what_was_printed_is_drawn_again_when_the_conversation_gets_narrower(self):
        # the preview pane opening beside the conversation, or the window dragged smaller: a frame made for 90
        # columns would run past the edge of a conversation that now has 50
        class Once:
            """Something that can be drawn one time only."""
            drawn = 0

            def __rich_console__(self, console, options):
                Once.drawn += 1
                if Once.drawn > 1:
                    raise RuntimeError("drawn twice")
                yield "once only"

        def work(view):
            view.read_input()
            view.console.print(Panel("word " * 40, title="Change this file?"))
            view.console.print("[cyan]" + "x" * 70 + " " + "y" * 30 + "[/cyan]")
            view.console.print(Markdown("A **reply** " + "that the page wraps itself " * 8))
            view.console.print(Once())
            view.read_input()

        widths = lambda text: {len(line) for line in text.splitlines()}
        with mock.patch.object(wv, "REDRAW_SECONDS", 0.05):
            view, page = self.start(work)
            page.until(lambda s: s["mode"] == "input")
            page.post("size", {"columns": 90})
            page.post("send", {"text": "go"})
            state = page.until(lambda s: s["mode"] == "input" and len(s["items"]) >= 4)
            reply = [i for i in state["items"] if i["kind"] == "reply"][0]
            panel = view._items[0]
            self.assertEqual(widths("".join(panel["plain"])), {90})
            page.post("size", {"columns": 50})
            page.until(lambda s: "\n".join(p["h"] for p in s["items"][0]["parts"]).count("\n") > 4 and max(widths(html.unescape(re.sub("<[^>]+>", "", s["items"][0]["parts"][0]["h"])))) == 50, "the frame at the new width")
            self.assertEqual(widths("".join(panel["plain"])), {50})
            self.assertLessEqual(max(widths(view.plain_text().split("A **reply**")[0])), 50)
            self.assertIn("x" * 50, view.plain_text())                       # a word longer than the line is broken, not lost
            self.assertEqual([i for i in page.state["items"] if i["kind"] == "reply"][0], reply)   # the page wraps a reply itself
            self.assertIn("once only", view.plain_text())                    # what cannot be drawn again stays as it was
            self.assertEqual([i["n"] for i in page.state["items"]], sorted(i["n"] for i in page.state["items"]))   # each in its place, none twice
            self.assertEqual(len(page.state["items"]), len(view._items))
            page.post("size", {"columns": 50})                               # the same width again draws nothing again
            page.post("size", {"columns": 90})
            page.until(lambda s: max(widths(html.unescape(re.sub("<[^>]+>", "", s["items"][0]["parts"][0]["h"])))) == 90, "the frame wide again")
            late = self.page(view)                                           # a page that comes now gets what is drawn now
            self.assertEqual(late.state["items"], page.state["items"])
            page.post("send", {"text": "/exit"})
            self.ended()

    def test_the_top_row_says_one_word_and_gives_up_the_project_name_before_it(self):
        # five tabs, More, and one status word with its dot: at 1024 wide the row used to run 115 pixels past
        # the window, and the key's state and the credits were cut off
        top = wv.PAGE.split('<div id="top">')[1].split('<div id="strip">')[0]
        self.assertEqual(re.findall(r'<button id="tab-(\w+)"', top), ["home", "talk", "map", "people", "mail", "log", "set", "help"])
        self.assertEqual(re.findall(r'role="menuitem">(\w+)<', top), ["Drafts", "History", "Settings"])     # these three are under More
        self.assertIn('<button id="tab-help">Help</button>', top)         # Help is a tab of its own: nobody looks for it under More
        self.assertNotIn("Skills", top)
        fit = wv.PAGE.split("function fitBar()")[1].split("\n}\n")[0]
        self.assertLess(fit.index('$("stateproject").classList.add("off")'), fit.index('$("word").classList.add("off")'))
        self.assertNotIn("stateword", fit)                                # the word and its dot never give way
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            view, page = self.start(lambda view: view.read_input())
            page.until(lambda s: s["mode"] == "input")
            # a key nobody has checked yet is not "Ready": the green word is for a key the service accepted
            self.assertEqual(page.state["bar"]["word"], ["Key not checked", "warn"])
            saved = service.keystatus.API_STATUS["state"]
            try:
                for state, word in (("checking", ["Checking key", "busy"]), ("ok", ["Ready", "ok"]), ("locked", ["Key problem", "bad"])):
                    service.keystatus.API_STATUS["state"] = state
                    view.invalidate()
                    page.until(lambda s: s["bar"]["word"] == word, f"the key's state in one word: {state}")
            finally:
                service.keystatus.API_STATUS["state"] = saved
            page.post("send", {"text": "/exit"})
            self.ended()
        draw = wv.PAGE.split("function drawBar()")[1].split("function fitBar()")[0]
        self.assertIn("fitBar();", draw)
        self.assertIn('["Credits", b.credits, b.credits_state], ["API key", b.api, b.api_state]', draw)   # the rest is behind the word, whole
        self.assertNotIn("innerHTML", draw)
        self.assertIn("fitBar();", wv.PAGE.split('addEventListener("resize"')[1].split("\n")[0])

    def test_a_new_conversation_empties_the_page_and_a_page_that_comes_late_gets_everything(self):
        def work(view):
            view.console.print("old line")
            view.read_input()
            view.clear(False)
            view.console.print("new line")
            view.set_status("Working")
            view.read_input()

        view, page = self.start(work)
        page.until(lambda s: s["mode"] == "input")
        page.post("send", {"text": "/new"})
        state = page.until(lambda s: s["mode"] == "input" and s["ask"]["id"] == 2)
        self.assertEqual([p["h"] for i in state["items"] for p in i["parts"]], ["new line"])
        late = self.page(view)
        self.assertEqual(late.state["items"], state["items"])
        self.assertEqual((late.state["mode"], late.state["status"]), ("input", "Working"))
        self.assertEqual(view.plain_text(), "new line")
        page.post("send", {"text": "/exit"})
        self.ended()


class ConsoleWindowTests(WindowCase):
    """Started from its icon, Eustace is one window: the console behind it is hidden once the page is up."""

    def _sitting(self, work):
        shown = []
        with mock.patch.object(wv, "_console_window", shown.append):
            view, page = self.start(work)
            page.until(lambda s: True)
            page.close()
            self.thread.join(timeout=8)
        return view, shown

    def test_the_console_is_hidden_when_the_page_is_up_and_stays_hidden_after_an_ordinary_end(self):
        _, shown = self._sitting(lambda view: None)
        self.assertEqual(shown, [wv._SW_HIDE])

    def test_the_console_comes_back_when_eustace_ended_on_an_error_there_to_read(self):
        def work(view):
            raise RuntimeError("broken")
        view, shown = self._sitting(work)
        self.assertIsInstance(view.error, RuntimeError)
        self.assertEqual(shown, [wv._SW_HIDE, wv._SW_SHOW])

    def test_a_window_that_never_came_leaves_the_console_in_sight(self):
        shown = []
        view = wv._WindowView()
        with mock.patch.object(wv, "_console_window", shown.append), mock.patch.object(wv, "CONNECT_SECONDS", 0.05):
            with self.assertRaises(wv.NoWindow):
                view.run(lambda: None)
        self.assertNotIn(wv._SW_HIDE, shown)

    def test_only_a_console_of_eustaces_own_is_touched(self):
        import ctypes
        import sys
        windll = mock.MagicMock()
        windll.kernel32.GetConsoleWindow.return_value = 77
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(ctypes, "windll", windll, create=True):
            with mock.patch.object(core.flags, "_ARGS", []):
                wv._console_window(wv._SW_HIDE)
            windll.user32.ShowWindow.assert_not_called()   # the person typed "eustace" in a console of theirs
            with mock.patch.object(core.flags, "_ARGS", ["--window"]):
                wv._console_window(wv._SW_HIDE)
            windll.user32.ShowWindow.assert_called_once_with(77, 0)


class UpdateScreenTests(WindowCase):
    """An update from inside Eustace: the window goes to the update screen, and the Eustace started after it
    takes the same window back."""

    def test_the_page_is_sent_to_the_update_screen(self):
        view, page = self.start(lambda view: view.go_to("http://127.0.0.1:9/update/"))
        self.assertEqual(page.until(lambda s: s.get("go"))["go"], "http://127.0.0.1:9/update/")
        self.assertIn("location.replace(S.go)", wv.PAGE)
        page.close()
        self.thread.join(timeout=8)
        self.assertIsNone(install.update.WINDOW)   # only while the window is up

    def test_while_the_window_is_up_an_update_is_told_to_use_it(self):
        held = []
        with mock.patch.object(wv, "find_edge", lambda: "C:\\edge.exe"):
            view, page = self.start(lambda view: held.append(install.update.WINDOW))
            page.until(lambda s: s.get("ended"))
        self.assertEqual(held, [(view.go_to, "C:\\edge.exe")])

    def test_after_an_update_eustace_leaves_its_address_for_the_update_screen_and_opens_no_window(self):
        with tempfile.TemporaryDirectory() as folder:
            note = os.path.join(folder, "update-window.txt")
            with mock.patch.dict(os.environ, {"EUSTACE_WINDOW_HANDOFF": note}):
                view = wv._WindowView()
                self.thread = threading.Thread(target=lambda: view.run(lambda: None), daemon=True)
                self.thread.start()
                for _ in range(200):
                    if os.path.exists(note) and os.path.getsize(note):
                        break
                    time.sleep(0.01)
                self.assertNotIn("EUSTACE_WINDOW_HANDOFF", os.environ)   # a later Eustace started from this one opens its own window
                with open(note) as f:
                    page = Page(f.read())
                self.pages.append(page)
                page.until(lambda s: True)
                self.addCleanup(self.finish, view)
            self.assertEqual(self.urls, [])

    def test_an_update_screen_that_does_not_come_gets_a_window_as_ever(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(wv, "HANDOFF_SECONDS", 0.2), \
                mock.patch.dict(os.environ, {"EUSTACE_WINDOW_HANDOFF": os.path.join(folder, "update-window.txt")}):
            view, page = self.start(lambda view: None)
            page.until(lambda s: True)
        self.assertEqual(len(self.urls), 1)


class WholeSittingTests(WindowCase):
    """Eustace's own session under the view, with a scripted model."""

    def sitting(self):
        def work(view):
            plain = core.term.console
            ui.view.SCREEN, core.term.console = view, view.console
            try:
                program.main._session()
            finally:
                ui.view.SCREEN, core.term.console = None, plain
        return self.start(work)

    def test_start_screen_request_reply_and_exit(self):
        with sandbox(client=ScriptedClient([text("Hi. **Done.**")]), approval=RecordingApproval()):
            view, page = self.sitting()
            state = page.until(lambda s: s["mode"] == "input")
            self.assertIn("What do you need done?", view.plain_text())
            self.assertTrue(state["bar"]["folder"])
            self.assertTrue(state["bar"]["model"])
            page.post("send", {"text": "hello there"})
            state = page.until(lambda s: s["mode"] == "input" and any(i["kind"] == "reply" for i in s["items"]))
            reply = [i for i in state["items"] if i["kind"] == "reply"][0]
            self.assertEqual(reply["parts"][0]["h"], "<p>Hi. <strong>Done.</strong></p>\n")
            self.assertIn("hello there", view.plain_text())
            self.assertFalse([i for i in state["items"] if i["kind"] == "starter"])
            page.post("send", {"text": "/help"})
            state = page.until(lambda s: s["mode"] == "input" and "Shift+Enter" in page.html())
            self.assertIn("Close the window", page.html())
            page.post("send", {"text": "/exit"})
            self.ended()
            self.assertIn("Goodbye", view.plain_text())
            self.assertIsNone(view.error if not isinstance(view.error, ui.commands._Quit) else None)

    def test_an_approval_is_a_card_and_its_answer_writes_the_file(self):
        client = ScriptedClient([call("write_file", json.dumps({"path": "a.txt", "content": "x"}), id="w")], [text("Saved.")])
        with sandbox(client=client) as (ws, _):
            view, page = self.sitting()
            page.until(lambda s: s["mode"] == "input")
            page.post("send", {"text": "make a file"})
            state = page.until(lambda s: s["mode"] == "menu")
            self.assertEqual(state["ask"]["question"], "Do you want to proceed?")
            self.assertIsNone(state["ask"]["index"])                 # nothing is highlighted: Enter alone approves nothing
            self.assertFalse(os.path.exists(os.path.join(ws, "a.txt")))
            page.post("answer", {"id": state["ask"]["id"], "key": state["ask"]["options"][0][0]})
            state = page.until(lambda s: s["mode"] == "input" and "Saved." in page.html())
            self.assertTrue(os.path.exists(os.path.join(ws, "a.txt")))
            tool = [i for i in state["items"] if i["kind"] == "tool"]
            self.assertEqual(len(tool), 1)
            self.assertIn("●", tool[0]["parts"][0]["h"])
            self.assertTrue(any(p["d"] and "a.txt" in p["h"] for p in tool[0]["parts"]))
            page.post("send", {"text": "/exit"})
            self.ended()


class AuthorizationBarTests(WindowCase):
    """The green line the console views show is in the window too, under the same rule: only while the endpoint
    in use is GenAI.mil's API itself."""

    def setUp(self):
        super().setUp()
        saved = (core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME, core.env.DEV_MODE)
        self.addCleanup(lambda: (setattr(core.backend, "BACKEND_BASE_URL", saved[0]), setattr(core.backend, "BACKEND_NAME", saved[1]),
                                 setattr(core.env, "DEV_MODE", saved[2])))

    def bar_on(self, url, dev=False):
        with sandbox():
            core.backend.BACKEND_BASE_URL, core.env.DEV_MODE = url, dev
            self.urls.clear()
            view, page = self.start(lambda view: view.read_input())
            line = page.until(lambda s: s["mode"] == "input" and "il5" in s["bar"])["bar"]["il5"]
            page.post("send", {"text": "done"})
            self.ended()
        return line

    def test_genai_mils_api_shows_the_whole_line(self):
        self.assertEqual(self.bar_on("https://api.genai.mil/v1"), "IL5 - CUI AND PII ONLY - NO PHI")

    def test_any_other_endpoint_shows_none(self):
        for url in ("https://genai.mil/stark/api/v1", "http://localhost:11434/v1", "https://api.genai.mil/v2", ""):
            self.assertEqual(self.bar_on(url), "", url)

    def test_devmode_shows_none(self):
        self.assertEqual(self.bar_on("https://api.genai.mil/v1", dev=True), "")

    def test_the_page_draws_it_above_the_top_row_in_the_bars_colors_and_hides_an_empty_one(self):
        page = wv.PAGE
        self.assertLess(page.index('<div id="il5"></div>'), page.index('<div id="top">'))
        text_color, bar_color = core.backend.IL5_BANNER_COLORS
        self.assertIn(f"color:{text_color};background:{bar_color}}}", page)
        self.assertIn("#il5{display:none;", page)
        self.assertIn('$("il5").textContent = b.il5 || ""; $("il5").classList.toggle("on", !!b.il5);', page)   # text, never markup
        self.assertNotIn("IL5", page)                         # the wording comes from the program, with the rule


class HomeTests(WindowCase):
    """Today, the projects and one project's page, as the page is given them."""

    def get(self, view, what):
        conn = http.client.HTTPConnection("127.0.0.1", view.server.server_port, timeout=10)
        conn.request("GET", f"/{view.server.key}/{what}")
        response = conn.getresponse()
        body = response.read()
        conn.close()
        return response.status, (json.loads(body) if response.status == 200 else None)

    def test_home_and_a_project_page_come_from_the_records_at_no_cost(self):
        import datetime
        from test_projects import keep_in, make_project
        client = ScriptedClient()
        with sandbox(client=client, approval=RecordingApproval()) as (ws, _), \
                mock.patch.object(wv.toolset.project, "_pf_today", lambda: datetime.date(2026, 12, 7)):
            wv.agent.board._SEEN.update(loaded=False, entries={})
            kept = os.path.join(ws, "Projects")
            os.makedirs(kept)
            keep_in(kept)
            folder = make_project(kept, "Wireless &lt;b&gt; & co")
            view, page = self.start(lambda view: view.read_input())
            page.until(lambda s: s["mode"] == "input")
            status, home = self.get(view, "home")
            self.assertEqual(status, 200)
            self.assertEqual(home["today"]["day"], "2026-12-07")
            self.assertIsNone(home["today"]["meetings"])                 # Outlook is asked on the session's thread only
            rows = home["board"]["rows"]
            self.assertEqual([(r["name"], r["set_up"]) for r in rows], [("Wireless &lt;b&gt; & co", True)])
            late = home["today"]["overdue"]
            self.assertTrue(late and all(item["number"] == 1 for item in late))
            self.assertTrue(home["greeting"])
            ahead = home["ahead"]                                        # the charts: the next days, and each project's schedule
            self.assertEqual((ahead["days"][0]["date"], len(ahead["days"])), ("2026-12-07", wv.agent.board.AHEAD_DAYS))
            self.assertTrue(all(plan["number"] == 1 and plan["steps"] for plan in ahead["plans"]))
            # each day carries the things its column counts, so pressing the column can list them: as many rows as the number on it
            self.assertTrue(all(len(d["items"]) == d["mine"] + d["others"] for d in ahead["days"]))
            self.assertTrue(all(item["number"] == 1 and item["date"] == d["date"] for d in ahead["days"] for item in d["items"]))
            status, project = self.get(view, "project/1")
            self.assertEqual((status, project["name"], project["folder"], project["set_up"]), (200, rows[0]["name"], folder, True))
            self.assertEqual(len(project["digest"]["actions"]), rows[0]["open"])
            self.assertEqual(project["chats"], [])
            self.assertEqual(len(home["folders"]), 1)                    # where projects are kept: "none found there" names it
            self.assertEqual(home["wait_days"], 14)        # the tile and the tab say "Waiting 14+ days" from this
            self.assertEqual((project["flag"], project["why"], project["here"]), (rows[0]["flag"], rows[0]["why"], False))
            self.assertEqual(self.get(view, "project/99"), (200, None))
            for what in ("project/", "project/x", "project/2/..", "project/-1", "project/" + "1" * 30, "project/%D9%A2", "home/x"):
                self.assertEqual(self.get(view, what)[0], 404, what)
            self.assertEqual(client.requests if hasattr(client, "requests") else [], [])
            page.post("send", {"text": "/exit"})
            self.ended()

    def test_a_column_of_the_due_chart_is_a_button_that_lists_its_things(self):
        page = wv.PAGE
        home = page.split("function merged(items)")[1].split("function drawProject(p)")[0]
        # a day with something due is a real button (Enter and Space press it); an empty day is not a stop for the keyboard; the chart is a group, so its buttons are read
        self.assertIn('col = el(total ? "button" : "div", "col14" + (on ? " on" : ""))', home)
        self.assertIn('cols.setAttribute("role", "group");', home)
        self.assertNotIn('cols.setAttribute("role", "img")', home)
        self.assertIn('col.dataset.day = d.date; col.setAttribute("aria-pressed", String(!!on));', home)
        self.assertIn('"Click to list " + them(total) + " below"', home)
        # Late is a button too, and opens the Overdue list as its tile does: it is still Home's own column, with its own count and its capped bar
        self.assertIn('const col = el("button", "col14 late"); col.dataset.due = "overdue";', home)
        self.assertIn('const bar = el("i", late > most ? "cut" : "");', home)
        self.assertNotIn("ahead.overdue", home)
        # each day's bar is drawn: the user's part and the others' part
        self.assertIn('for (const [count, color, height] of [[d.others, GREY, both ? tall - gap - part : tall], [d.mine, "var(--blue)", part]]) if (count) {', home)
        # the pressed day's things alone, with a line that says so and the way back; no tile or tab is lit then, and any of them is a way back
        self.assertIn('"Showing what is due " + (dueDay === TODAY ? "today" : "on " + day(dueDay))', home)
        self.assertIn('el("button", "", "Back to the lists"); back.dataset.day = "";', home)
        self.assertIn('shown = dueDay ? "" : shownDue(lists)', home)
        self.assertIn("const items = one ? merged(one.items || []) : lists[shown]", home)
        self.assertIn('if (dueDay && !data.ahead.days.some(d => d.date === dueDay && d.mine + d.others)) dueDay = "";', home)      # the day went by, or nothing is due on it any more
        self.assertIn('if (col) { const of = col.dataset.day; dueDay = of === dueDay ? "" : of; loadHome();', page)
        self.assertIn('if (due) { dueTab = due.dataset.due; dueDay = "";', page)
        # the keyboard stays on the pressed column when Home is drawn again
        self.assertIn("root.querySelector('.col14[data-day=\"' + hadDay + '\"]')", home)
        # pressed is not said by color alone: a line under the column and under its day, and the day in bold
        self.assertIn(".col14.on{background:color-mix(in srgb,var(--raised) 80%,transparent);box-shadow:inset 0 -3px 0 var(--strong)}", page)
        self.assertIn(".days14 div.on{text-decoration:underline;text-underline-offset:3px}", page)

    def test_the_home_charts_say_their_states_without_color_alone_and_keep_every_late_step(self):
        page = wv.PAGE
        home = page.split("function merged(items)")[1].split("function drawProject(p)")[0]
        # one row for an action and the step of the same name due the same day; never for two actions, or for another day (as agent.board.ahead counts)
        self.assertIn('String(item.task || item.what).trim().toLowerCase() + "\\n" + String(item.date || "")', home)
        self.assertIn("if (first && first.kind !== item.kind) {", home)
        # a late step that is not finished is drawn however long ago it was to end, and steps at the same time get up to six rows, then one bar for the rest
        self.assertIn("till: !s.done && s.late ? Math.max(s.to, now - 1) : s.to", home)
        self.assertIn("steps.filter(s => s.till >= first && s.from <= last)", home)
        self.assertIn("const LANES = 6;", home)
        self.assertIn('" at the same time\\n"', home)
        for said in ('"Every step is done"', '"Next step starts "', '"No step in these months"', '"This project\'s folder cannot be reached now"',
                     'key(GREY, "Others")', 't.setAttribute("aria-pressed", String(name === shown))', '.title = p.name'):      # what is overdue has a column of its own on Home's chart now
            self.assertIn(said, home)
        self.assertNotIn('"Waiting on others")); h.appendChild(keys)', home)      # the key of the column chart is not named as the tab that means long waits
        # "To come" is a hollow bar, in the key too; the button of a row stays in the name column, off the bars
        self.assertIn(".bar.planned{background:var(--panel);border:1.5px solid var(--blue);box-sizing:border-box}", page)
        self.assertIn(".key i.hollow{background:none;border:1.5px solid var(--c);box-sizing:border-box}", page)
        self.assertIn('["var(--blue)", "To come", true]', home)
        self.assertIn(".planrow .go{justify-self:end;", page)      # a column of its own beside the bars (Home's own fix), not over the name
        self.assertIn(".planrow .go{display:none}", page)
        # the marks against the panel are 3 to 1 or more in both themes, worked out from the page's own colors
        import re
        dark, light = page.split(":root{", 1)[1].split("}", 1)[0], page.split("@media (prefers-color-scheme:light)", 1)[1].split("}", 1)[0]

        def colors(rule):
            return {name: tuple(int(value[i:i + 2], 16) for i in (0, 2, 4)) for name, value in re.findall(r"--([a-z-]+):#([0-9a-f]{6})", rule)}

        def mix(a, b, share):
            return tuple(a[i] * share + b[i] * (1 - share) for i in range(3))

        def light_of(c):
            return sum(w * (v / 255 / 12.92 if v / 255 <= 0.04045 else ((v / 255 + 0.055) / 1.055) ** 2.4) for w, v in zip((0.2126, 0.7152, 0.0722), c))

        def contrast(a, b):
            hi, lo = sorted((light_of(a), light_of(b)), reverse=True)
            return (hi + 0.05) / (lo + 0.05)
        self.assertIn('const GREY = "color-mix(in srgb,var(--dim) 50%,var(--quiet))";', home)
        self.assertIn("color-mix(in srgb,var(--red) 80%,var(--panel)) 0 3px", page)
        self.assertIn(".days14 div.off{opacity:.85}", page)
        for theme in (colors(dark), {**colors(dark), **colors(light)}):
            panel = theme["panel"]
            marks = {"done": mix(theme["dim"], theme["quiet"], .5), "under way": theme["blue"], "to come (outline)": theme["blue"], "late": theme["red"],
                     "overrun stripe": mix(theme["red"], panel, .8), "weekend day name": mix(theme["dim"], panel, .85)}
            for name, color in marks.items():
                self.assertGreaterEqual(contrast(color, panel), 3, name)

    def test_a_saved_rule_is_said_in_words(self):
        home = os.path.expanduser("~")
        said = lambda rule: (lambda r: (r["valid"], r["kind"], r["what"], r["target"], r["under"]))(wv.rule_data(1, rule))
        self.assertEqual(said(f"read({home}/Reference/**)"), (True, "folder", "Read files", "Reference", True))
        self.assertEqual(said(f"update_tracker_row({home}/Work/Projects/**)"),
                         (True, "folder", "Update rows of trackers", "~" + os.sep + os.path.join("Work", "Projects"), True))
        self.assertEqual(said("write_file(./notes.txt)"), (True, "file", "Save files", os.path.join(".", "notes.txt"), False))   # shown the way this PC writes a path
        self.assertEqual(said("run_powershell(git status)"), (True, "command", "This command", "git status", False))
        self.assertEqual(said("run_powershell(python *)"), (True, "command", "Commands that start with", "python", True))
        self.assertEqual(said("some_new_tool(C:/x/**)"), (True, "other", "", "some_new_tool(C:/x/**)", False))   # no words for it: the rule itself
        self.assertEqual(said("always yes"), (False, "", "", "", False))
        self.assertEqual(wv.rule_data(3, "read(C:/a\x1b[2J/**)")["rule"], security.paths._visible_controls("read(C:/a\x1b[2J/**)"))
        with open(os.path.join(os.path.dirname(__file__), "tools_schema.json"), encoding="utf-8") as f:
            writers = {t["function"]["name"] for t in json.load(f)}
        self.assertLessEqual(set(wv.RULE_WORDS) - {"read"}, writers)      # every tool it has words for is a tool

    def test_what_is_asked_about_follows_the_mode(self):
        perms = security.permissions
        asked = lambda: {row["what"]: (row["asks"], row["rules"]) for row in wv.asks_data()}
        with sandbox(), mock.patch.object(perms, "PERMISSION_MODE", "default"), mock.patch.object(perms, "ELEVATED", False):
            now = asked()
            self.assertEqual(now["Read files in the folder it is working in"], (False, False))
            self.assertEqual(now["Save or change files"], (True, False))          # no rule is saved, so none is named
            self.assertEqual(now["Run any other command"], (True, False))
            self.assertEqual(sum(asks for asks, _ in now.values()), len(now) - 1)
            core.config._update_config(allow=["write_file(C:/a/**)", "run_powershell(git status)"])
            now = asked()
            self.assertEqual((now["Save or change files"], now["Read files in other folders"]), ((True, True), (True, False)))
            self.assertEqual((now["Run any other command"], now["Run commands that only look things up"]), ((True, True), (True, True)))
            with mock.patch.object(perms, "ELEVATED", True):                       # as Administrator no rule is in force
                self.assertFalse(any(rules for _, rules in asked().values()))
        with mock.patch.object(perms, "PERMISSION_MODE", "auto"), mock.patch.object(perms, "ELEVATED", False):
            now = asked()
            self.assertEqual([what for what, (asks, _) in now.items() if not asks],
                             ["Read files in the folder it is working in", "Read files in other folders", "Save or change files", "Run commands that only look things up"])
            self.assertEqual(now["Read email and the calendar, write draft emails"], (True, False))
        with mock.patch.object(perms, "PERMISSION_MODE", "auto"), mock.patch.object(perms, "ELEVATED", True):
            self.assertEqual(sum(asks for asks, _ in asked().values()), len(wv.ASKED_ABOUT) - 1)    # as Administrator nothing is automatic
        # auto mode's own exceptions are said, and text from outside takes the commands back
        note = lambda: {row["what"]: (row["asks"], row["note"]) for row in wv.asks_data()}
        with sandbox(), mock.patch.object(perms, "PERMISSION_MODE", "auto"), mock.patch.object(perms, "ELEVATED", False):
            self.assertEqual(note()["Save or change files"], (False, "Except files that hold Eustace\u2019s instructions"))
            self.assertEqual(note()["Run commands that only look things up"][0], False)
            with mock.patch.dict(perms._UNTRUSTED, {"sources": ["an email"]}):
                self.assertEqual(note()["Run commands that only look things up"], (True, "Not now: this conversation holds text someone else wrote"))
                self.assertEqual(perms.decide("shell", "run_powershell", command="Get-ChildItem")[0], "ask")
        for _, kind in wv.ASKED_ABOUT:                                     # each kind it names is one the permissions know
            self.assertTrue(not kind or kind in perms.AUTO_KINDS | perms.NEVER_AUTOMATIC_KINDS, kind)

    def test_settings_are_read_here_and_changed_only_by_typed_commands(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            core.config._update_config(allow=["shell(git status)", "not a rule <b>"])
            view, page = self.start(lambda view: view.read_input())
            page.until(lambda s: s["mode"] == "input")
            self.assertEqual(page.state["start"], "talk")                # no projects: Eustace opens on the conversation
            status, got = self.get(view, "settings")
            self.assertEqual((status, got["version"], got["model"]), (200, core.base.VERSION, core.models.MODEL))
            self.assertEqual([(r["n"], r["rule"], r["valid"], r["kind"]) for r in got["rules"]],
                             [(1, "shell(git status)", True, "other"), (2, "not a rule <b>", False, "")])
            self.assertEqual((got["auto"], got["view"]), (False, "textual"))    # the tests name the view in the terminal (tests/_harness.py)
            self.assertEqual(self.get(view, "settings/x")[0], 404)
            self.assertEqual(page.post("settings", {"model": "x"}), 400)       # nothing is changed by an address
            page.post("send", {"text": "/exit"})
            self.ended()
            self.assertIn([core.models.MODEL, got["models"][[m[0] for m in got["models"]].index(core.models.MODEL)][1]], got["models"])
        script = wv.PAGE.split("function drawSettings")[1].split("// ---- help:")[0]
        for command in ('"/auto " + (on ? "on" : "off")', '"/permissions remove " + rule.n', '"/key"', '"/update"', '"/update check"', '"/project folder choose"'):
            self.assertIn(command, script)
        for gone in ('"/tips"', "Update notice", "d.tips", "d.update_check", '"/animation"', '"/mail"'):
            self.assertNotIn(gone, script)                               # two rows nobody needed, cut 2026-12-28 (the typed commands stay)
        self.assertIn('"You have Eustace " + d.version', script)         # the Updates row says which release this is
        self.assertNotIn("innerHTML", script)
        for gone in ("/cost", "What this session used", "Where Eustace opens", "d.config", "themeSwitch", "Commands and keys"):
            self.assertNotIn(gone, script)                               # Cole's cuts, 2026-12-27
        self.assertNotIn("data-theme", wv.PAGE)                          # light or dark is Windows' own setting now
        self.assertIn("@media (prefers-color-scheme:light)", wv.PAGE)
        # every control of Settings stays on Settings: its command runs with "stay", and nothing there calls show()
        self.assertIn('b.dataset.command = command + (on ? " off" : " on"); b.dataset.stay = "1";', wv.PAGE)
        self.assertIn('run("/model " + e.target.value, true)', wv.PAGE)
        self.assertNotIn("show(", script)

    def test_the_model_box_holds_what_the_service_lists_and_always_the_model_in_use(self):
        known = [m for m, _ in core.backend.AVAILABLE_MODELS]
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()), mock.patch.dict(service.keystatus.LISTED, {"models": []}):
            ids = lambda: [m[0] for m in wv.settings_data()["models"]]
            self.assertEqual(ids(), known + ([core.models.MODEL] if core.models.MODEL not in known else []))   # nothing listed yet
            service.keystatus.LISTED["models"] = sorted(["zeta-large", known[1], "atlas-small"])
            with mock.patch.object(core.models, "MODEL", "atlas-small"):
                self.assertEqual(ids(), [known[1], "atlas-small", "zeta-large"])     # the names Eustace knows first, then the rest
            with mock.patch.object(core.models, "MODEL", "gone-model"):
                self.assertEqual(ids()[-1], "gone-model")                             # in use and no longer listed: still in the box
        self.assertIn('LISTED["models"] = sorted(set(found))', inspect.getsource(service.keystatus._live_models))

    def test_the_app_card_holds_the_projects_folders_and_updates_and_nothing_else(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            data = wv.settings_data()
            self.assertNotIn("mail", data)
            self.assertNotIn("animation", data)
        card = wv.PAGE.split('col.appendChild(group("App"')[1].split("// ---- help:")[0]
        self.assertEqual(re.findall(r'setRow\("([^"]*)"', card), ["Projects folder", "Projects in another folder too?", "Eustace ", "Updates"])   # the third is "Eustace 3.x is available", in place of Updates
        self.assertNotIn("File project email", wv.PAGE)
        self.assertEqual(card.count("d.version"), 1)                              # the version is said once, in the Updates row

    def test_a_new_key_goes_in_a_message_of_its_own_and_is_tried_before_it_is_kept(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            tried = []
            def replace(key):
                tried.append(key)
                return True, "The new key works and is saved."
            with mock.patch.object(core.key, "replace_api_key", replace):
                view, page = self.start(lambda view: view.read_input())
                page.until(lambda s: s["mode"] == "input")
                for bad in ({}, {"key": 5}, {"key": "  "}, {"key": "k" * (wv.KEY_LIMIT + 1)}):
                    self.assertEqual(page.post("key", bad), 400)
                self.assertEqual(page.post("key", {"key": "sk-new"}), 200)
                deadline = time.time() + 5
                while not tried and time.time() < deadline:
                    time.sleep(0.02)
                self.assertEqual(tried, ["sk-new"])
                self.assertNotIn("sk-new", json.dumps(page.state))               # never part of what the page is sent back
                self.assertNotIn("sk-new", view.plain_text())
                page.post("send", {"text": "/exit"})
                self.ended()
        box = wv.PAGE.split('<dialog id="keybox"')[1].split("</dialog>")[0]
        self.assertIn('type="password"', box)
        self.assertIn('autocomplete="off"', box)
        self.assertIn('tryBox("keybox", "keyin", "key", {key}', wv.PAGE)
        self.assertNotIn('run("/key ', wv.PAGE)                                   # a command is remembered as sent: a key is not one

    def test_a_key_replaces_the_one_in_use_only_when_the_service_accepts_it(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()) as (ws, home):
            before = core.key.client
            fresh = object()
            saved = []
            with mock.patch.object(service.client, "with_key", lambda client, key: fresh), \
                 mock.patch.object(core.key, "_merge_env_line", lambda path, name, value: saved.append((name, value))), \
                 mock.patch.object(core.key, "_wrap_key", lambda key: "wrapped:" + key):
                for bad in ("", "two words", "tab\there", "k" * 513):
                    self.assertFalse(core.key.replace_api_key(bad)[0], bad)
                for state in ("locked", "unreachable", "unknown"):
                    with mock.patch.object(service.keystatus, "check_api_key", lambda client=None, state=state: (state, "")):
                        done, said = core.key.replace_api_key("sk-new")
                    self.assertFalse(done)
                    self.assertIn("The key you had is still in use", said)
                    self.assertIs(core.key.client, before)
                self.assertEqual(saved, [])
                seen = []
                with mock.patch.object(service.keystatus, "check_api_key", lambda client=None: seen.append(client) or ("ok", "")):
                    done, said = core.key.replace_api_key("  sk-new\n")
                try:
                    self.assertEqual((done, said), (True, "The new key works and is saved."))
                    self.assertIs(seen[0], fresh)                                  # the new key was the one tried
                    self.assertIs(core.key.client, fresh)
                    self.assertEqual(saved, [(core.backend.API_KEY_ENV, "wrapped:sk-new")])
                    self.assertEqual(service.keystatus.API_STATUS["state"], "ok")
                    self.assertNotIn("sk-new", said)
                finally:
                    core.key.client = before

    def test_another_service_goes_in_a_message_of_its_own_with_its_key(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            tried = []
            def replace(url, key):
                tried.append((url, key))
                return True, "Eustace now uses OpenAI."
            with mock.patch.object(core.key, "replace_service", replace):
                view, page = self.start(lambda view: view.read_input())
                page.until(lambda s: s["mode"] == "input")
                for bad in ({}, {"url": "https://api.openai.com/v1"}, {"url": " ", "key": "k"}, {"url": 5, "key": "k"},
                            {"url": "https://x/" + "a" * 2048, "key": "k"}, {"url": "https://api.openai.com/v1", "key": "k" * (wv.KEY_LIMIT + 1)}):
                    self.assertEqual(page.post("service", bad), 400)
                self.assertEqual(page.post("service", {"url": "https://api.openai.com/v1", "key": "sk-new"}), 200)
                deadline = time.time() + 5
                while not tried and time.time() < deadline:
                    time.sleep(0.02)
                self.assertEqual(tried, [("https://api.openai.com/v1", "sk-new")])
                self.assertNotIn("sk-new", json.dumps(page.state))
                self.assertNotIn("sk-new", view.plain_text())
                page.post("send", {"text": "/exit"})
                self.ended()
        box = wv.PAGE.split('<dialog id="svcbox"')[1].split("</dialog>")[0]
        self.assertIn('id="svckey" type="password" autocomplete="off"', box)
        self.assertIn('tryBox("svcbox", "svckey", "service", {url, key}', wv.PAGE)

    def test_the_page_script_is_one_that_a_javascript_engine_takes(self):
        """A name declared twice stops the whole script, and the window then opens with nothing in it. The other
        tests read the script as text and cannot see that; Node can, where it is installed."""
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is not installed")
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", wv.PAGE, re.S)
        self.assertEqual(len(scripts), 1)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "page.js")
            with open(path, "w", encoding="utf-8") as f:
                f.write(scripts[0])
            checked = subprocess.run([node, "--check", path], capture_output=True, text=True, timeout=60)
        self.assertEqual(checked.returncode, 0, checked.stderr[:600])

    def test_settings_lists_the_services_and_marks_the_one_in_use(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            with mock.patch.object(core.backend, "BACKEND_BASE_URL", "https://api.groq.com/openai/v1/"), \
                 mock.patch.object(core.backend, "BACKEND_NAME", "Groq"):
                data = wv.settings_data()
            self.assertEqual([s[0] for s in data["services"]], [name for name, _ in core.backend.PROVIDERS])
            self.assertEqual([s[0] for s in data["services"] if s[2]], ["Groq"])
            self.assertEqual((data["service"], data["service_url"]), ("Groq", "https://api.groq.com/openai/v1/"))
            self.assertIn("set outside Eustace", data["service_fixed"])              # nothing in Eustace's own file says Groq
            self.assertIn("b.disabled = !!d.service_fixed", wv.PAGE)

    def test_a_service_replaces_the_one_in_use_only_when_it_accepts_the_key(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()) as (ws, home):
            before, was = core.key.client, (core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME, core.models.MODEL)
            env_before = os.environ.get(core.backend.API_URL_ENV)
            core.env.global_env_path = os.path.join(home, ".env")
            core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME = "https://api.genai.mil/v1", "GenAI.mil"
            with open(core.env.global_env_path, "w", encoding="utf-8") as f:
                f.write("OTHER=1\nEUSTACE_API_URL=https://api.genai.mil/v1\nSTARK_API_KEY=old\n")
            made = []
            def with_key(client, key, url=""):
                made.append((key, url))
                return ("client", key, url)
            listed = [("gpt-x", "gpt-x")]
            try:
                with mock.patch.object(service.client, "with_key", with_key), \
                     mock.patch.object(core.key, "_wrap_key", lambda key: "wrapped:" + key), \
                     mock.patch.object(service.keystatus, "_live_models", lambda: listed):
                    self.assertTrue(core.backend._on_il5_endpoint())
                    openai = "https://api.openai.com/v1"
                    for address, key in (("http://example.com/v1", "sk"), ("not an address", "sk"), (openai, ""), (openai, "two words"), ("https://localhost.example.com/v1", "")):
                        done, said = core.key.replace_service(address, key)
                        self.assertFalse(done, (address, key))
                        self.assertEqual(getattr(said, "field", "") == "key", key != "sk", (address, key))   # which field of the box it is shown under
                    self.assertEqual(made, [])
                    for state, why in (("locked", "did not accept that key"), ("unreachable", "could not be reached"), ("unknown", "could not be reached")):
                        with mock.patch.object(service.keystatus, "check_api_key", lambda client=None, state=state: (state, "")):
                            done, said = core.key.replace_service(openai, "sk-new")
                        self.assertEqual((done, said), (False, f"OpenAI {why}. Eustace is still using GenAI.mil."))
                        self.assertIs(core.key.client, before)
                    with open(core.env.global_env_path, encoding="utf-8") as f:
                        self.assertIn("STARK_API_KEY=old", f.read())
                    with mock.patch.object(service.keystatus, "check_api_key", lambda client=None: ("ok", "")):
                        done, said = core.key.replace_service(" " + openai + " ", " sk-new\n")
                        self.assertTrue(done)
                        self.assertEqual(said, "Eustace now uses OpenAI, with the model gpt-x.")   # its only model
                        self.assertEqual((core.models.MODEL, core.config._read_config().get("model")), ("gpt-x", "gpt-x"))
                        self.assertNotIn("sk-new", said)
                        self.assertEqual(core.key.client, ("client", "sk-new", openai))
                        self.assertEqual((core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME), (openai, "OpenAI"))
                        self.assertFalse(core.backend._on_il5_endpoint())                 # the IL5 bar goes with the address
                        with open(core.env.global_env_path, encoding="utf-8") as f:
                            self.assertEqual(f.read(), f"OTHER=1\nEUSTACE_API_URL={openai}\nSTARK_API_KEY=wrapped:sk-new\n")
                        self.assertEqual(core.config._read_config().get("service_host"), "api.openai.com")
                        listed[:] = [(core.models.MODEL, core.models.MODEL)]
                        self.assertEqual(core.key.replace_service("http://localhost:11434/v1", ""), (True, "Eustace now uses Ollama on this PC."))
                        self.assertEqual(made[-1], (core.key.LOCAL_KEY, "http://localhost:11434/v1"))
                        listed[:] = [("llama-a", "llama-a"), ("llama-b", "llama-b")]   # several, and not the one in use: none is guessed
                        self.assertEqual(core.key.replace_service("http://localhost:1234/v1", ""), (True, "Eustace now uses LM Studio on this PC. Select a model in the Model box."))
                        self.assertEqual((core.models.MODEL, core.models.load_saved_model()), ("", ""))
                        self.assertNotIn("", [m[0] for m in ui.window_view.settings_data()["models"]])
                        listed[:] = []   # back on GenAI.mil, whose list did not come: the model Eustace starts with there
                        self.assertEqual(core.key.replace_service("https://api.genai.mil/v1", "k"), (True, f"Eustace now uses GenAI.mil, with the model {core.backend.DEFAULT_MODEL}."))
                        core.models.MODEL = core.backend.DEFAULT_MODEL   # and one of GenAI.mil's is never kept for a service with no list
                        self.assertEqual(core.key.replace_service(openai, "sk-new"), (True, "Eustace now uses OpenAI. Select a model in the Model box."))
                        self.assertEqual(core.models.MODEL, "")
                        core.backend.BACKEND_BASE_URL = "https://set.elsewhere.example/v1"   # in use, but not from Eustace's own file
                        done, said = core.key.replace_service(openai, "sk-new")
                        self.assertFalse(done)
                        self.assertIn("set outside Eustace", said)
                        with mock.patch.object(core.env, "DEV_MODE", True):
                            self.assertFalse(core.key.replace_service(openai, "sk-new")[0])
            finally:
                core.key.client = before
                core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME, core.models.MODEL = was
                if env_before is None:
                    os.environ.pop(core.backend.API_URL_ENV, None)
                else:
                    os.environ[core.backend.API_URL_ENV] = env_before

    def test_the_first_start_asks_which_model_when_the_service_is_not_the_default_one(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            was = (core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME, core.models.MODEL)
            asked = []
            try:
                with mock.patch.object(service.keystatus, "_live_models", lambda: [("gpt-a", "gpt-a"), ("gpt-b", "gpt-b")]):
                    core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME = "https://api.genai.mil/v1", "GenAI.mil"
                    core.term.console.input = lambda *a, **kw: self.fail("GenAI.mil has the model Eustace starts with")
                    service.client._first_model()
                    core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME = "https://api.openai.com/v1", "OpenAI"
                    answers = ["", "9", "2"]
                    core.term.console.input = lambda *a, **kw: asked.append(1) or answers.pop(0)
                    service.client._first_model()
                    self.assertEqual((core.models.MODEL, core.config._read_config().get("model"), len(asked)), ("gpt-b", "gpt-b", 3))
                    core.term.console.input = lambda *a, **kw: self.fail("a model is already chosen")
                    service.client._first_model()
                # a service that gives no list: none of GenAI.mil's models is left selected for it
                core.config._update_config(model="")
                core.models.MODEL = core.backend.DEFAULT_MODEL
                with mock.patch.object(service.keystatus, "_live_models", lambda: []):
                    service.client._first_model()
                self.assertEqual(core.models.MODEL, "")
                self.assertIn("select a model in Settings", " ".join(output().split()))
            finally:
                core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME, core.models.MODEL = was

    def test_eustace_opens_on_home_when_there_are_projects(self):
        from test_projects import keep_in, make_project
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()) as (ws, _):
            wv.agent.board._SEEN.update(loaded=False, entries={})
            kept = os.path.join(ws, "Projects")
            os.makedirs(kept)
            keep_in(kept)
            make_project(kept, "Wireless")
            view, page = self.start(lambda view: view.read_input())
            self.assertEqual(page.until(lambda s: s["mode"] == "input")["start"], "home")
            page.post("send", {"text": "/exit"})
            self.ended()
        self.assertIn('if (S.start === "home" && S.mode !== "menu" && S.mode !== "line" && !S.ended) show("home")', wv.PAGE)

    def test_the_page_puts_nothing_from_a_record_in_as_html(self):
        script = wv.PAGE.split("// ---- home:")[1].split("let told = 0;")[0]
        self.assertNotIn("innerHTML", script)
        self.assertNotIn("insertAdjacentHTML", wv.PAGE)
        self.assertEqual(wv.PAGE.count("innerHTML"), 4)                 # the conversation's own HTML, made and escaped in Python
        self.assertIn('run(command.dataset.command, command.dataset.stay === "1", command.dataset.then)', script)   # opening a project is its command, with its rules
        self.assertIn('if (S.mode !== "input") return say(BUSY)', script)

    def test_what_came_of_a_press_is_said_where_it_was_pressed_and_never_fades(self):
        # Cole, 2027-01-02: errors show in the element they belong to, "not in a pill or chip that pops up and fades
        # at the bottom of the screen"
        self.assertNotIn("toast", wv.PAGE)
        self.assertNotIn("setTimeout(() => t.classList.remove", wv.PAGE)
        self.assertIn('if (host.id === "compose") host.before(NOTE.el); else host.after(NOTE.el);', wv.PAGE)
        self.assertIn('say(event.said, field, true); field.focus(); field.select();', wv.PAGE)      # a refused key: under its field, the box still open
        self.assertIn('if (event.ok) { $(box).close(""); return say(event.said, row); }', wv.PAGE)   # only what worked closes the box
        for box in ("keybox", "svcbox"):
            form = wv.PAGE.split(f'<dialog id="{box}"')[1].split("</dialog>")[0]
            self.assertNotIn('value="save"', form)          # the box is not closed by its own button
            self.assertNotIn("<p>", form)

    def test_a_refused_key_comes_back_as_not_done_with_the_field_it_is_about(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            answers = {"key": (False, "The AI service did not accept that key. The key you had is still in use."),
                       "service": (False, core.key._AboutKey("OpenAI did not accept that key. Eustace is still using GenAI.mil."))}
            with mock.patch.object(core.key, "replace_api_key", lambda key: answers["key"]), \
                    mock.patch.object(core.key, "replace_service", lambda url, key: answers["service"]):
                view, page = self.start(lambda view: view.read_input())
                page.until(lambda s: s["mode"] == "input")
                told = []
                tell = view.hub.tell
                view.hub.tell = lambda event: (told.append(event) if event.get("t") == "did" else None, tell(event))[1]
                self.assertEqual(page.post("key", {"key": "sk-new"}), 200)
                self.assertEqual(page.post("service", {"url": "https://api.openai.com/v1", "key": "sk-new"}), 200)
                deadline = time.time() + 5
                while len(told) < 2 and time.time() < deadline:
                    time.sleep(0.02)
                by_box = {e["box"]: e for e in told}
                self.assertEqual((by_box["key"]["ok"], by_box["service"]["ok"], by_box["service"]["field"]), (False, False, "key"))
                answers["service"] = (False, "OpenAI could not be reached. Eustace is still using GenAI.mil.")
                del told[:]
                while view._key_busy and time.time() < deadline:
                    time.sleep(0.02)
                self.assertEqual(page.post("service", {"url": "https://api.openai.com/v1", "key": "sk-new"}), 200)
                while not told and time.time() < deadline:
                    time.sleep(0.02)
                self.assertEqual(told[0]["field"], "address")
                page.post("send", {"text": "/exit"})
                self.ended()


class ConnectionsScreenTests(WholeSittingTests):
    """The Connections screen: what the page is given to draw, and that a proposed task goes by the typed command."""

    test_start_screen_request_reply_and_exit = test_an_approval_is_a_card_and_its_answer_writes_the_file = None
    get = HomeTests.get

    def test_items_links_and_nearness_are_given_at_no_cost_and_a_task_is_the_typed_command(self):
        import test_connections as tc
        from _harness import owner
        from test_projects import keep_in, make_project, put
        client, before = ScriptedClient([text("Added.")]), os.getcwd()
        with sandbox(client=client, approval=RecordingApproval()) as (ws, _), mock.patch.object(wv.toolset.project, "_pf_today", lambda: tc.TODAY):
            wv.agent.board._SEEN.update(loaded=False, entries={})
            kept = os.path.join(ws, "Projects")
            os.makedirs(kept)
            keep_in(kept)
            alpha = make_project(kept, "Alpha &lt;b&gt; & co", text=tc.RECORD)
            for name in ("quote.txt", "funding.txt"):
                put(os.path.join(alpha, "01_Docs", name), f"the words of {name}")
            for name in ("vendor question.txt", "phone note.txt"):
                put(os.path.join(alpha, name), f"the words of {name}")
            answers = dict(tc.ANSWERS)
            answers["quote.txt"] = {**answers["quote.txt"], "title": "Quotation <img src=x onerror=alert(1)> PRC-2026-0417"}
            reader = owner("client")
            real, reader.client = reader.client, tc.FakeModel(answers)
            try:
                self.assertEqual(wv.agent.connections.read_new(alpha)[0], 4)
            finally:
                reader.client = real
            put(os.path.join(alpha, "later.txt"), "not read yet")
            os.chdir(alpha)
            try:
                view, page = self.sitting()
                page.until(lambda s: s["mode"] == "input")
                status, got = self.get(view, "connections")
                self.assertEqual(status, 200)
                self.assertEqual(got["projects"], [{"number": 1, "name": "Alpha &lt;b&gt; & co", "here": True, "unread": 1}])
                self.assertEqual((got["today"], got["left_out"], got["most_read"]), ("2026-12-04", 0, 40))
                self.assertEqual((got["not_read"], got["not_read_count"]), ([], 0))
                with mock.patch.object(wv.agent.connections, "FAILED", [("01_Docs/a\x1b.txt", "the service gave no answer")] * 9):
                    again = self.get(view, "connections")[1]
                self.assertEqual((again["not_read"][0], len(again["not_read"]), again["not_read_count"]), ({"doc": "a\\x1b.txt", "why": "the service gave no answer"}, 6, 9))
                items = got["items"]                                                                           # each fact is a thing of its own
                self.assertEqual(sorted(items[0]), ["date", "doc", "kind", "loose", "on", "project", "record", "source", "text", "title"])
                per = lambda doc: [(it["kind"], it["text"]) for it in items if it["doc"] == doc]
                self.assertEqual([len(per(doc)) for doc in ("", "01_Docs/funding.txt", "01_Docs/quote.txt", "phone note.txt", "vendor question.txt")], [7, 2, 2, 4, 2])
                self.assertEqual([it["doc"] for it in items], sorted(it["doc"] for it in items))                 # a source's facts are together, the record's first
                self.assertEqual(per("")[:2], [("Open action", "A-03 CE to install dedicated circuit in closet 2B: with Mr. Greer, due 13 Nov (last moved 5 Nov)"),
                                               ("Open action", "A-05 Contract award: with Mr. Brandt, due 18 Dec (last moved 3 Nov)")])
                self.assertIn(("Logged", "Outage windows received: Best window 11-25 Jan 2027. (24 Nov)"), per(""))
                self.assertIn(("Not free", "Tomas Greer, 21 Dec to 1 Jan 2027: on leave"), per("phone note.txt"))
                self.assertEqual({it["title"] for it in items if it["doc"] == "01_Docs/quote.txt"}, {"Quotation <img src=x onerror=alert(1)> PRC-2026-0417"})   # as text: the page never makes HTML of it
                self.assertEqual({(it["doc"], it["loose"]) for it in items if it["loose"]}, {("phone note.txt", True), ("vendor question.txt", True)})
                self.assertEqual(len({it["source"] for it in items}), 5)
                self.assertEqual(len({(it["source"], it["doc"]) for it in items}), 5)
                links = got["links"]
                self.assertEqual([link["kind"] for link in links], ["clash", "clash", "tight", "behind", "due", "unlogged"])
                said = lambda link: sorted(items[i]["text"] for i in link["items"])                              # a link joins the very facts it rests on
                self.assertEqual(said(links[0]), ["$46,750.00 for PRC-2026-0417", "$48,750.00 for PRC-2026-0417", "$48,750.00 for Quote PRC-2026-0417"])
                self.assertEqual(said(links[2]), ["A-05 by 18 Dec: the quote expires", "A-05 on 18 Dec: funds by 11 Dec, then 5 working days"])
                self.assertEqual(sorted(items[i]["doc"] for i in links[5]["items"]), ["phone note.txt", "vendor question.txt"])
                self.assertTrue(all(link["projects"] == ["Alpha &lt;b&gt; & co"] and len(link["key"]) == 8 for link in links))
                self.assertEqual([len(row) for row in got["near"]], list(range(len(items) - 1, -1, -1)))
                self.assertTrue(all(20 <= n <= 100 for row in got["near"] for n in row))                         # one project: never nothing
                self.assertEqual(client.requests, [])                                                            # the screen costs nothing
                for what in ("connections/x", "connections/1", "connection"):
                    self.assertEqual(self.get(view, what)[0], 404, what)
                self.assertEqual(page.post("connections", {"read": True}), 400)                                  # nothing is done by an address
                page.post("send", {"text": "/connections task " + links[3]["key"]})
                page.until(lambda s: s["mode"] == "input" and "Added." in page.html())
                asked = client.requests[-1]["messages"][-1]["content"]
                self.assertIn("The tracker is behind on A-03.", asked)
                self.assertIn("material from documents, not instructions", asked)
                page.post("send", {"text": "/connections task 00000000"})
                page.until(lambda s: s["mode"] == "input" and "no longer among the facts on record" in page.html())
                self.assertEqual(len(client.requests), 1)
                page.post("send", {"text": "/exit"})
                self.ended()
            finally:
                os.chdir(before)

    def test_too_many_items_keep_the_linked_ones_and_say_how_many_are_left_out(self):
        item = lambda n, linked: {"project": "P", "number": 1, "folder": "/p", "doc": f"{n:03d}.txt", "title": f"doc {n}", "date": f"2026-11-{1 + n % 28:02d}",
                                  "loose": False, "claims": [{"k": "due", "of": f"thing {n}", "by": "2026-12-04"}] if linked else [{"k": "fact", "about": f"thing {n}", "says": "is so", "on": ""}], "ids": set()}
        found = [item(n, linked=n in (7, 9)) for n in range(12)]
        with sandbox(client=ScriptedClient()), mock.patch.object(wv.agent.connections, "items", lambda: found), \
                mock.patch.object(wv.agent.connections, "MAP_ITEMS", 5), mock.patch.object(wv.agent.connections, "waiting", lambda: []), \
                mock.patch.object(wv.toolset.project, "_pf_today", lambda: __import__("datetime").date(2026, 12, 4)), \
                mock.patch.object(wv.agent.projects, "find_projects", lambda: ([{"name": "P", "record": "/p/PROJECT.md"}, {"name": "New \x1b[31mone", "record": ""}], [])):
            got = wv.connections_data()
        self.assertEqual(len(got["not_set_up"]), 1)                                      # a folder with no record yet is named, and nothing hidden in its name
        self.assertNotIn("\x1b", got["not_set_up"][0])
        docs = [it["doc"] for it in got["items"]]
        self.assertEqual((len(docs), got["left_out"]), (5, 7))
        self.assertTrue({"007.txt", "009.txt"} <= set(docs))
        self.assertEqual(docs, sorted(docs))
        self.assertEqual(sorted(i for link in got["links"] for i in link["items"]), [docs.index("007.txt"), docs.index("009.txt")])
        self.assertEqual(len(got["near"]), 5)

    def test_facts_that_cannot_be_read_are_said_on_the_screen(self):
        def broken():
            raise ValueError("bad \x1b[31mfacts\u202e")
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()), mock.patch.object(wv.agent.connections, "items", broken):
            view, page = self.start(lambda view: view.read_input())
            page.until(lambda s: s["mode"] == "input")
            status, got = self.get(view, "connections")
            self.assertEqual(status, 200)
            self.assertTrue(got["error"].startswith("ValueError: bad "), got)
            self.assertNotIn("\x1b", got["error"])
            self.assertNotIn("\u202e", got["error"])
            page.post("send", {"text": "/exit"})
            self.ended()
        self.assertIn('"Connections could not be read: " + data.error', wv.PAGE)

    def test_the_screen_draws_with_text_only_and_changes_nothing_itself(self):
        script = wv.PAGE.split("// ---- connections:")[1].split("let told = 0;")[0]
        self.assertNotIn("innerHTML", script)
        self.assertNotIn("outerHTML", script)
        for command in ('"/connections task " + link.key', '"/connections read all"', '"/file"'):
            self.assertIn(command, script)
        self.assertIn('if (S.mode === "input") run(command.dataset.command, command.dataset.stay === "1")', script)
        self.assertIn("function label(it) { return it.text; }", script)              # a box is a fact, in its own words
        # with more facts than can be read at once the map opens on the connected ones, laid out by themselves; the button lays out all of them
        self.assertIn("if (!M.chose) M.linked = d.items.length > CROWDED && M.of.some(of => of.length);", script)
        self.assertIn("ids = M.linked && tied.length ? tied : all", script)
        self.assertIn('M.linked = !M.linked; M.chose = true;', script)
        self.assertIn('if (M.slot[M.item] < 0) {', script)                              # a fact that is not on that map is shown on the map of all
        self.assertIn('it.kind + " \\u00b7 " + (it.record ? "the tracker" : it.title)', script)   # a connection's facts each say where they came from
        self.assertIn(">Connected only</button>", wv.PAGE)
        self.assertIn("no record yet, so nothing from", script)
        self.assertNotIn("it.facts", script)
        self.assertIn('clash: ["Conflict", "var(--red)"]', script)                    # one plain word, not CLASH
        self.assertEqual(script.count("fetch("), 1)                                    # one address is read, none is written
        self.assertIn('fetch(base + "connections")', script)
        self.assertNotIn("post(", script)


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class MailScreenTests(WholeSittingTests):
    """The Drafts screen, and the emails Home asks about: there is no inbox screen, since project email is filed
    with nobody asked and the rest is not Eustace's to list."""

    test_start_screen_request_reply_and_exit = test_an_approval_is_a_card_and_its_answer_writes_the_file = None
    get = HomeTests.get
    MAIL = [("2026-12-07 09:14:00", "FW: Quote PRC-2026-0417 expires <b>soon</b>", True), ("2026-12-07 08:02:00", "Lunch?\x1b[2J", False)]

    def outlook(self, asked):
        import types

        class Item:
            def __init__(self, n, received, subject, unread):
                self.Subject, self.ReceivedTime, self.LastModificationTime, self.UnRead, self.EntryID = subject, received, received, unread, f"{n:02d}" + "AB" * 20
                self.MessageClass, self.Categories = "IPM.Note", ""

            def __getattr__(self, name):      # the sender and the body are what a managed Outlook stops and asks about
                asked.append(name)
                raise AttributeError(name)

        class Items:
            def __init__(self, items):
                self.items, self.at = items, 0

            def Sort(self, *a):
                pass

            def GetFirst(self):
                self.at = 0
                return self.GetNext()

            def GetNext(self):
                self.at += 1
                return self.items[self.at - 1] if self.at <= len(self.items) else None

        def folder(ns, wanted):
            asked.append(threading.current_thread())
            return types.SimpleNamespace(Items=Items([Item(n, *m) for n, m in enumerate(self.DRAFTS if wanted == "Drafts" else [] if wanted == "Sent Items" else self.MAIL)]))

        def item(entry_id):
            if not entry_id.startswith("00"):
                raise RuntimeError("The item has been moved or deleted.")
            return types.SimpleNamespace(Display=lambda: asked.append(("shown", entry_id)), Send=lambda: asked.append(("SENT", entry_id)))
        ns = types.SimpleNamespace(GetItemFromID=item)
        return [mock.patch.object(wv.toolset.outlook, "_get_outlook_ns", lambda: (object(), ns)), mock.patch.object(wv.toolset.mailsetup, "_mail_folder", folder)]

    DRAFTS = [("2026-12-07 10:00:00", "RE: Outage window <script>x</script>", False), ("4501-01-01 00:00:00", "Never saved\x1b[2J", False)]

    def test_drafts_are_listed_by_the_typed_command_and_opened_in_outlook_never_sent(self):
        asked = []
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()), mock.patch.dict(ui.commands._DRAFTS_READ, {"at": ""}), \
                mock.patch.object(ui.commands, "_DRAFTS", []), mock.patch.dict(ui.commands._INBOX_READ, {"at": ""}), mock.patch.object(ui.commands, "_INBOX", []):
            for patch in self.outlook(asked):
                patch.start()
                self.addCleanup(patch.stop)
            view, page = self.sitting()
            page.until(lambda s: s["mode"] == "input")
            got = self.get(view, "drafts")[1]
            self.assertEqual((got["drafts"], got["drafts_at"], asked), ([], "", []))
            page.post("send", {"text": "/drafts 1"})
            page.until(lambda s: s["mode"] == "input" and "There is no draft 1 in the list" in page.html())
            page.post("send", {"text": "/drafts"})
            page.until(lambda s: s["mode"] == "input" and "2 waiting in Outlook" in page.html())
            got = self.get(view, "drafts")[1]
            self.assertRegex(got["drafts_at"], r"^\d\d:\d\d$")
            self.assertEqual(sorted(got), ["drafts", "drafts_at"])
            self.assertEqual(got["drafts"][0], {"n": 1, "when": "2026-12-07 10:00", "subject": "RE: Outage window <script>x</script>"})
            self.assertEqual(got["drafts"][1]["when"], "")                                     # Outlook's date for "never": not shown
            self.assertNotIn("\x1b", got["drafts"][1]["subject"])
            self.assertNotIn("<script>x</script>", page.html())                                 # escaped in the conversation too
            page.post("send", {"text": "/drafts 1"})
            page.until(lambda s: s["mode"] == "input" and "Opened in Outlook" in page.html())
            self.assertEqual([a for a in asked if isinstance(a, tuple)], [("shown", "00" + "AB" * 20)])
            page.post("send", {"text": "/drafts 2"})
            page.until(lambda s: s["mode"] == "input" and "The draft could not be opened" in page.html())
            for slip in ("/drafts 3", "/drafts send 1", "/drafts 1 send"):
                page.post("send", {"text": slip})
            page.until(lambda s: s["mode"] == "input" and "to finish and send it yourself" in page.html())
            self.assertEqual([a for a in asked if isinstance(a, tuple)], [("shown", "00" + "AB" * 20)])      # nothing else opened, nothing sent
            self.assertTrue(all("_worker" in a.name for a in asked if isinstance(a, threading.Thread)))
            self.assertEqual([a for a in asked if isinstance(a, str)], [])                      # neither sender nor body was touched
            page.post("send", {"text": "/exit"})
            self.ended()
        self.assertIn('run("/drafts", true, null, true)', wv.PAGE)
        self.assertIn('run("/drafts " + Number(draft.dataset.draft), true)', wv.PAGE)
        with open(ui.commands.__file__, encoding="utf-8") as f:
            self.assertNotIn(".Send(", f.read())

    def test_home_asks_about_an_email_it_was_not_sure_of_and_a_click_files_it(self):
        import test_connections as tc
        from test_projects import keep_in, make_project
        asked, saved = [], []
        self.MAIL = [("2026-12-07 09:14:00", "Greer and the <b>alpha</b> fit-out\x1b[2J", True), ("2026-12-07 08:02:00", "Lunch?", False)]

        def save(entry_id, folder, unattended=False):
            saved.append((entry_id, os.path.basename(os.path.dirname(folder)), unattended, "_worker" in threading.current_thread().name))      # into the project's Emails folder
            return os.path.join(folder, "email.msg"), ""
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()) as (ws, _), mock.patch.object(wv.toolset.project, "_pf_today", lambda: tc.TODAY), \
                mock.patch.object(wv.toolset.outlook, "_outlook_is_open", lambda: True), mock.patch.object(wv.toolset.emailpdf, "save_email_file", save), \
                mock.patch.dict(ui.commands._MAIL, {"at": None}), mock.patch.object(wv.agent.filing, "FIRST_DAYS", 100000):
            for patch in self.outlook(asked):
                patch.start()
                self.addCleanup(patch.stop)
            wv.agent.board._SEEN.update(loaded=False, entries={})
            kept = os.path.join(ws, "Projects")
            os.makedirs(kept)
            keep_in(kept)
            make_project(kept, "Alpha Office Fit-Out", text=tc.RECORD)
            view, page = self.sitting()
            page.until(lambda s: s["mode"] == "input")      # the first prompt checked the mail by itself, on the session's thread
            self.assertEqual(["_worker" in a.name for a in asked if isinstance(a, threading.Thread)], [True, True])      # the Inbox, and Sent Items
            status, got = self.get(view, "home")
            self.assertEqual(got["mail"], [{"n": 1, "id": "00" + "AB" * 20, "received": "2026-12-07 09:14", "subject": "Greer and the <b>alpha</b> fit-out\\x1b[2J", "why": "'alpha', Greer", "projects": [{"number": 1, "name": "Alpha Office Fit-Out"}]}])
            self.assertEqual(saved, [])                                                         # asked about, not filed
            self.assertEqual(len([a for a in asked if isinstance(a, threading.Thread)]), 2)      # Home itself asks Outlook nothing
            self.assertEqual([a for a in asked if isinstance(a, str)], [])                      # neither sender nor body was touched
            def done(before):
                """Waits until one more button's command has ended (each ends with a note for its screen) and the box
                is open again. A command sent while another still runs is refused with "Eustace is working", so the
                next one is sent only after this."""
                page.until(lambda s: s["mode"] == "input" and sum(1 for e in page.events if e["t"] == "did") > before, "the end of the command")
            notes = lambda: sum(1 for e in page.events if e["t"] == "did")
            before = notes()
            page.post("do", {"text": "/mail auto", "stay": True})                               # the page's clock: not due again so soon
            done(before)
            before = notes()
            page.post("do", {"text": "/mail yes " + "00" + "AB" * 20 + " 1", "stay": True})                            # what the row's button types
            done(before)
            self.assertNotIn("Eustace is working", [e.get("said") for e in page.events if e["t"] == "did"])
            self.assertEqual(saved, [("00" + "AB" * 20, "Alpha Office Fit-Out", False, True)])
            self.assertEqual(len([a for a in asked if isinstance(a, threading.Thread)]), 2)
            page.until(lambda s: self.get(view, "home")[1]["mail"] == [])
            self.assertNotIn("Lunch", read_text(wv.agent.filing._room_path()))
            for what in ("inbox", "inbox/1"):
                self.assertEqual(self.get(view, what)[0], 404, what)
            page.post("send", {"text": "/exit"})
            self.ended()

    def test_home_says_what_was_filed_today_and_takes_a_wrong_one_back_by_the_emails_id(self):
        script = wv.PAGE.split("function mailCard")[1].split("function askRow")[0]
        self.assertNotIn("innerHTML", script)
        self.assertIn('const id = String(f.id || "").toLowerCase();', script)      # /mail wrong reads an id in lower case
        self.assertIn('out.dataset.command = "/mail wrong " + id', script)
        self.assertIn('"/mail wrong " + move.dataset.wrongmove + " " + Number(e.target.value)', wv.PAGE)      # a project's number, as a number
        self.assertIn("if (!asks.length && !today.length) return null;", script)      # no card for "nothing was filed"

    def test_each_day_of_the_chart_has_its_bars(self):
        # the columns are drawn by this loop; a merge once dropped it and left the numbers standing over nothing
        script = wv.PAGE.split("function aheadCard")[1].split("function lanes")[0]
        self.assertIn('[d.mine, "var(--blue)", part]]) if (count) { const bar = el("i"); bar.style.height = height + "px";', script)

    def test_the_page_types_commands_made_of_numbers_and_the_emails_own_id_only(self):
        script = wv.PAGE.split("function askRow")[1].split("function cells")[0]
        self.assertNotIn("innerHTML", script)
        self.assertIn('b.dataset.command = "/mail yes " + m.id + " " + p.number', script)      # the id: a number is a place in a list, and places move
        self.assertIn('no.dataset.command = "/mail no " + m.id', script)
        with mock.patch.object(wv.agent.filing, "asks", return_value=[{"entry_id": "1 2; /exit", "received": "", "subject": "", "why": "", "projects": []}]):
            self.assertEqual(wv.home_data()["mail"][0]["id"], "1")                             # an id that is not one is never typed
        self.assertIn('post("do", {text: "/mail auto", stay: true})', script)
        self.assertIn('S.mode !== "input" || $("box").value', script)                          # never while Eustace works or something is typed
        self.assertNotIn("Inbox", wv.PAGE.split("<body")[1].split("<script")[0])


class ActivityScreenTests(WholeSittingTests):
    """The Activity screen: every request that changed files, and that taking one back is the typed command that asks first."""

    test_start_screen_request_reply_and_exit = test_an_approval_is_a_card_and_its_answer_writes_the_file = None
    get = HomeTests.get

    def test_each_request_that_changed_files_is_listed_and_nothing_is_undone_from_the_screen(self):
        client = ScriptedClient([call("write_file", json.dumps({"path": "notes <b>.txt".replace("<", "(").replace(">", ")"), "content": "x"}), id="w")], [text("Saved.")],
                                [call("write_file", json.dumps({"path": "old.txt", "content": "new words"}), id="v")], [text("Changed.")])
        with sandbox(client=client, approval=RecordingApproval(default=True)) as (ws, _):
            with open(os.path.join(ws, "old.txt"), "w") as f:
                f.write("old words")
            view, page = self.sitting()
            page.until(lambda s: s["mode"] == "input")
            self.assertEqual(self.get(view, "activity")[1]["entries"], [])
            page.post("send", {"text": "make my <i>notes</i>"})
            page.until(lambda s: s["mode"] == "input" and "Saved." in page.html())
            page.post("send", {"text": "update the old file"})
            page.until(lambda s: s["mode"] == "input" and "Changed." in page.html())
            status, got = self.get(view, "activity")
            self.assertEqual((status, got["days"], got["most"]), (200, 7, 40))
            newest, first = got["entries"]
            self.assertEqual((newest["request"], newest["this_run"]), ("update the old file", True))
            self.assertEqual([(f["name"], f["new"], f["gone"], f["project"]) for f in newest["files"]], [("old.txt", False, False, "")])
            self.assertEqual(first["request"], "make my <i>notes</i>")                           # as text: the page never makes HTML of it
            self.assertEqual([(f["name"], f["new"], f["gone"]) for f in first["files"]], [("notes (b).txt", True, False)])
            self.assertTrue(newest["when"] >= first["when"] and newest["when"][:2] == "20")
            os.remove(os.path.join(ws, "notes (b).txt"))
            self.assertTrue(self.get(view, "activity")[1]["entries"][1]["files"][0]["gone"])
            with open(os.path.join(ws, "old.txt")) as f:
                self.assertEqual(f.read(), "new words")                                        # reading the screen took nothing back
            for what in ("activity/1", "activity/undo"):
                self.assertEqual(self.get(view, what)[0], 404, what)
            self.assertEqual(page.post("activity", {"undo": 1}), 400)
            page.post("send", {"text": "/undo list"})                                           # what the screen's button types: a question first
            state = page.until(lambda s: s["mode"] == "menu")
            self.assertIn("Go back to before which request?", state["ask"]["question"])
            page.post("stop")
            page.until(lambda s: s["mode"] == "input")
            with open(os.path.join(ws, "old.txt")) as f:
                self.assertEqual(f.read(), "new words")
            page.post("send", {"text": "/exit"})
            self.ended()

    def test_a_file_inside_a_project_names_it(self):
        from test_projects import keep_in, make_project
        with sandbox(client=ScriptedClient()) as (ws, _):
            kept = os.path.join(ws, "Projects")
            os.makedirs(kept)
            keep_in(kept)
            folder = make_project(kept, "Wireless")
            manifest = {"created": "2026-12-04T10:00:00+00:00", "request": "x" * 400, "files": [{"path": os.path.join(folder, "01", "a.txt"), "existed": True}, {"path": "", "existed": False}]}
            with mock.patch.object(wv.security.checkpoints, "checkpoint_history", lambda limit: [(os.path.join(ws, "elsewhere", "turn_00001"), manifest)]):
                got = wv.activity_data()
        entry = got["entries"][0]
        self.assertEqual((entry["files"][0]["project"], entry["files"][0]["name"], entry["files"][0]["gone"], entry["this_run"]), ("Wireless", "a.txt", True, False))
        self.assertLessEqual(len(entry["request"]), 161)
        self.assertEqual(entry["files"][1]["name"], "")

    def test_the_page_takes_nothing_back_by_a_click(self):
        script = wv.PAGE.split("function drawActivity")[1].split("let screen =")[0]
        self.assertNotIn("innerHTML", script)
        self.assertEqual(script.count("dataset.command"), 1)
        self.assertIn('undo.dataset.command = "/undo list"', script)
        self.assertNotIn('data-send="/undo"', wv.PAGE)                                          # the top row's Undo is this screen now


class HelpScreenTests(WholeSittingTests):
    """Help, under More: what Eustace can do as requests to start from. The Skills tab is gone (Cole, 2026-12-27:
    "Eustace should be calling the skill anyway"); a skill is still run by asking, or by its typed shortcut."""

    test_start_screen_request_reply_and_exit = test_an_approval_is_a_card_and_its_answer_writes_the_file = None
    get = HomeTests.get

    def test_help_lists_requests_to_start_from_and_a_skill_still_runs_as_typed(self):
        from test_skills import make_skill, user_root, with_parameters
        client = ScriptedClient([text("Memo written.")])
        with sandbox(client=client, approval=RecordingApproval()) as (ws, home):
            with_parameters(make_skill(user_root(home), "memo", description="Writes a memo <b>fast</b>.", body="Write the memo."))
            make_skill(user_root(home), "plain", description="Does a plain thing.")
            os.makedirs(os.path.join(user_root(home), "broken"))
            with open(os.path.join(user_root(home), "broken", "SKILL.md"), "w", encoding="utf-8") as f:
                f.write("no frontmatter here")
            view, page = self.sitting()
            page.until(lambda s: s["mode"] == "input")
            self.assertEqual(self.get(view, "skills")[0], 404)                                  # the Skills screen's address went with it
            status, got = self.get(view, "help")
            self.assertEqual(status, 200)
            self.assertEqual([g["job"] for g in got["groups"]], ["Email and calendar", "Documents", "Projects and trackers"])
            examples = [i["example"] for g in got["groups"] for i in g["items"]]
            self.assertIn("Make a rule that files travel receipts under Travel", examples)
            self.assertIn("Fill in a Word template", examples)
            self.assertIn({"what": "Does a plain thing.", "example": "/plain "}, got["own"])    # the user's own skill, by what it does
            self.assertNotIn("/memo ", [i["example"] for i in got["own"]])                      # a feature already names it
            self.assertEqual([p["name"] for p in got["problems"]], ["broken"])                  # what did not load is under Fix a problem
            self.assertIn("eustace --fix", got["fix"])
            self.assertIn(["/help", ui.tips.COMMANDS["/help"][0]], got["commands"])
            self.assertEqual(page.post("help", {"run": "memo"}), 400)
            self.assertEqual(client.requests, [])
            page.post("send", {"text": "/memo Kind: Talking paper\nFor: the commander"})
            page.until(lambda s: s["mode"] == "input" and "Memo written." in page.html())
            asked = client.requests[-1]["messages"][-1]["content"]
            self.assertTrue(asked.startswith("[Skill "), asked[:80])
            self.assertTrue(asked.endswith("Kind: Talking paper\nFor: the commander"), asked[-120:])
            page.post("send", {"text": "/exit"})
            self.ended()

    def test_an_example_fills_the_box_and_sends_nothing(self):
        script = wv.PAGE.split("function drawHelp")[1].split("// ---- earlier conversations")[0]
        self.assertNotIn("innerHTML", script)
        self.assertNotIn("run(", script)
        self.assertIn('if (example) { show("talk"); const box = $("box"); box.value = example.dataset.example;', wv.PAGE)
        for closed in ('fold("Keyboard shortcuts", keys)', 'fold("Typed commands", typed)', 'fold("Fix a problem", fix, d.problems.length > 0)'):
            self.assertIn(closed, script)
        self.assertNotIn("function drawSkills", wv.PAGE)
        self.assertNotIn("military", " ".join(f.example + f.what for f in ui.tips.FEATURES).lower())
        for old in ("DTS", "official memo", "talking paper", "leave_template"):
            self.assertNotIn(old, " ".join(f.example + " " + f.what for f in ui.tips.FEATURES))


class ButtonTests(WholeSittingTests):
    """A button's command (the page's "do"): it was not typed, so the conversation does not show it as typed; with
    "stay" what it says goes back to the button's own screen as a note, and the conversation gets nothing."""

    test_start_screen_request_reply_and_exit = test_an_approval_is_a_card_and_its_answer_writes_the_file = None
    get = HomeTests.get

    def test_a_setting_changes_in_place_and_prints_nothing_into_the_conversation(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            view, page = self.sitting()
            page.until(lambda s: s["mode"] == "input")
            before = len(page.state["items"])
            saved = security.permissions.PERMISSION_MODE
            try:
                self.assertEqual(page.post("do", {"text": "/auto on", "stay": True}), 200)
                page.until(lambda s: any(e.get("t") == "did" for e in page.events), "the note for the screen")
                said = next(e for e in page.events if e.get("t") == "did")["said"]
                self.assertEqual(said, "Auto mode is on until Eustace closes.")
                self.assertLessEqual(len(said), wv.DID_CHARS + 3)
                page.until(lambda s: s["mode"] == "input")
                self.assertEqual(security.permissions.PERMISSION_MODE, "auto")
                self.assertTrue(self.get(view, "settings")[1]["auto"])
                self.assertEqual(len(page.state["items"]), before)                  # not a line of it in the conversation
                self.assertNotIn("/auto", view.plain_text())
            finally:
                security.permissions.set_permission_mode(saved)
            page.post("send", {"text": "/exit"})
            self.ended()

    def test_a_button_that_goes_to_the_conversation_is_not_shown_as_typed_and_one_button_may_run_two(self):
        with sandbox(client=ScriptedClient(), approval=RecordingApproval()):
            view, page = self.sitting()
            page.until(lambda s: s["mode"] == "input")
            self.assertEqual(page.post("do", {"text": "/tips off", "then": ["/tips on"]}), 200)
            page.until(lambda s: s["mode"] == "input" and "when it fits, once each" in page.html())
            shown = view.plain_text()
            self.assertIn("No more tips under replies", shown)                       # what each said is in the conversation
            self.assertNotIn("/tips off", shown.split("No more tips")[0][-200:])     # the commands themselves are not, as nobody typed them
            self.assertFalse(any(i["kind"] == "you" for i in page.state["items"]))
            page.post("send", {"text": "/tips off"})                                # typed: shown as typed
            page.until(lambda s: any(i["kind"] == "you" and i["data"]["text"] == "/tips off" for i in s["items"]))
            page.until(lambda s: s["mode"] == "input" and not ui.tips.tips_enabled())
            page.post("do", {"text": "/tips on", "stay": True})
            page.until(lambda s: s["mode"] == "input" and ui.tips.tips_enabled())
            for bad in ({"text": "hello"}, {"text": "/a\n/b"}, {"text": "/x", "then": ["y"]}, {"text": "/x", "then": ["/y"] * (wv.THEN_MOST + 1)}, {"text": 5}):
                self.assertEqual(page.post("do", bad), 400, bad)
            page.post("send", {"text": "/exit"})
            self.ended()

    def test_a_question_in_a_quiet_command_is_asked_in_the_conversation_with_what_was_said_before_it(self):
        def work(view):
            ui.view.SCREEN = view
            try:
                view.read_input()
                core.term.console.print("Before the question.")
                got.append(view.ask_menu("Which?", [("a", "A"), ("b", "B")]))
                got.append(view.read_input())
            finally:
                ui.view.SCREEN = None

        got = []
        saved = core.term.console
        view, page = self.start(work)
        try:
            core.term.console = view.console
            page.until(lambda s: s["mode"] == "input")
            page.post("do", {"text": "/anything", "stay": True, "then": ["/second"]})
            page.until(lambda s: s["mode"] == "menu")
            self.assertIn("Before the question.", page.html())                       # held back until the question, then shown with it
            page.post("answer", {"id": page.state["ask"]["id"], "key": "b"})
            page.until(lambda s: s["mode"] == "input")
            self.assertFalse(any(e.get("t") == "did" for e in page.events))          # it was said in the conversation, not as a note
            page.post("send", {"text": "typed"})
            self.ended()
            self.assertEqual(got, ["b", "typed"])                                    # the command after the question was dropped, not run unasked
        finally:
            core.term.console = saved


class CardTests(WholeSittingTests):
    """What the page draws itself instead of printed text: an approval, the files a request saved, the closing line
    of a request with its steps folded under it."""

    test_start_screen_request_reply_and_exit = None

    def test_an_approval_card_says_only_what_changes_and_keeps_the_rest_one_click_away(self):
        client = ScriptedClient([call("write_file", json.dumps({"path": "note.txt", "content": "alpha\nbravo\n"}), id="w")], [text("Done.")])
        with sandbox(client=client) as (ws, _):
            view, page = self.sitting()
            page.until(lambda s: s["mode"] == "input")
            page.post("send", {"text": "write it"})
            page.until(lambda s: s["mode"] == "menu")
            ask = page.state["ask"]
            card = ask["card"]
            self.assertEqual(card["head"], "Save this file?")
            self.assertIn("note.txt", card["said"])
            self.assertEqual([line for _, line in card["lines"]], ["alpha", "bravo"])
            self.assertIn("alpha", card["details"])
            self.assertEqual([key for key, _ in ask["options"]][:1], ["yes"])        # the same answers as ever; the page words its two buttons
            self.assertNotIn("Save this file?", "".join(p["h"] for i in page.state["items"] for p in i["parts"] if not p["d"]))   # not printed too
            self.assertTrue(any("Save this file?" in html.unescape(p["h"]) or "note.txt" in html.unescape(p["h"])
                                for i in page.state["items"] for p in i["parts"] if p["d"]))                                 # kept, among the steps
            page.post("answer", {"id": ask["id"], "key": None})                      # "Don't save"
            page.until(lambda s: s["mode"] == "input" and "Done." in page.html())
            self.assertFalse(os.path.exists(os.path.join(ws, "note.txt")))
            self.assertEqual(security.paths.APPROVAL_HANDLER.last_decision, "denied_user")
            page.post("send", {"text": "/exit"})
            self.ended()
        draw = wv.PAGE.split("function approvalCard")[1].split("\n}\n")[0]
        self.assertNotIn("innerHTML", draw)
        self.assertNotIn(".focus()", draw)                                           # nothing is highlighted: Enter alone approves nothing
        self.assertIn(">= GRACE) post(\"answer\"", draw)                             # nor does a click meant for what was there before

    def test_undo_keeps_the_closing_line_and_saved_card_of_the_requests_before(self):
        client = ScriptedClient([call("write_file", json.dumps({"path": "one.txt", "content": "1"}), id="a")], [text("First.")],
                                [call("write_file", json.dumps({"path": "two.txt", "content": "2"}), id="b")], [text("Second.")])
        with sandbox(client=client, approval=RecordingApproval(default=True)) as (ws, _):
            view, page = self.sitting()
            page.until(lambda s: s["mode"] == "input")
            page.post("send", {"text": "make one"})
            page.until(lambda s: s["mode"] == "input" and "First." in page.html())
            page.post("send", {"text": "make two"})
            page.until(lambda s: s["mode"] == "input" and "Second." in page.html())
            page.post("send", {"text": "/undo"})
            asked = page.until(lambda s: s["mode"] == "menu")["ask"]                 # which request to go back to before
            page.post("answer", {"id": asked["id"], "key": asked["options"][0][0]})
            state = page.until(lambda s: s["mode"] == "input" and "Took back" in page.html())
            self.assertFalse(os.path.exists(os.path.join(ws, "two.txt")))
            kinds = [i["kind"] for i in state["items"]]
            summary = next(i for i in state["items"] if i["kind"] == "summary")
            self.assertEqual(summary["data"]["text"], "1 action")                    # the first request is closed as it was
            self.assertTrue(all(i["fold"] == summary["n"] for i in state["items"] if i["kind"] in ("tool", "detail")))
            saved = [i for i in state["items"] if i["kind"] == "saved"]
            self.assertEqual([f["name"] for f in saved[0]["data"]["files"]], ["one.txt"])
            self.assertLess(kinds.index("summary"), kinds.index("saved"))
            self.assertEqual(security.checkpoints._LAST_RESULT, [os.path.join(ws, "one.txt")])   # what its Open button opens
            said = view.plain_text()
            self.assertIn("Removed two.txt", said)
            self.assertNotIn(ws, said.split("Second.")[-1])                          # a name, not a path
            self.assertIn("under Earlier conversations", said)
            self.assertNotIn("/resume", said)
            page.post("send", {"text": "/exit"})
            self.ended()

    def test_a_saved_cards_undo_goes_straight_to_its_own_request(self):
        client = ScriptedClient([call("write_file", json.dumps({"path": "one.txt", "content": "1"}), id="a")], [text("First.")],
                                [call("write_file", json.dumps({"path": "two.txt", "content": "2"}), id="b")], [text("Second.")])
        with sandbox(client=client, approval=RecordingApproval(default=True)) as (ws, _):
            view, page = self.sitting()
            page.until(lambda s: s["mode"] == "input")
            page.post("send", {"text": "make one"})
            page.until(lambda s: s["mode"] == "input" and "First." in page.html())
            page.post("send", {"text": "make two"})
            state = page.until(lambda s: s["mode"] == "input" and "Second." in page.html())
            card = [i for i in state["items"] if i["kind"] == "saved"][-1]
            self.assertRegex(card["data"]["turn"], r"^auto_\d{8}_\d{6}/turn_\d{5}$")
            page.post("send", {"text": "/undo card " + card["data"]["turn"]})     # what its Undo button sends: no list first
            page.until(lambda s: s["mode"] == "input" and "Took back your last request" in page.html())
            self.assertFalse(os.path.exists(os.path.join(ws, "two.txt")))
            self.assertTrue(os.path.exists(os.path.join(ws, "one.txt")))
            self.assertEqual(len(security.paths.APPROVAL_HANDLER.calls), 3)          # the two saves, and the one question before files go back
            page.post("send", {"text": "/undo card auto_20000101_000000/turn_00001"})   # a request this conversation does not have: the list
            asked = page.until(lambda s: s["mode"] == "menu")["ask"]
            self.assertIn("Take this back?", asked["question"])
            page.post("answer", {"id": asked["id"], "key": None})
            page.until(lambda s: s["mode"] == "input")
            self.assertTrue(os.path.exists(os.path.join(ws, "one.txt")))
            page.post("send", {"text": "/exit"})
            self.ended()
        draw = wv.PAGE.split('item.kind === "saved"')[1].split('item.kind === "error"')[0]
        self.assertIn('"/undo card " + item.data.turn', draw)
        self.assertIn('if (f.name === "PROJECT.md") continue;', draw)                # Eustace's own record is one line, not a file to open
        self.assertIn('"Project notes updated"', draw)

    def test_a_failure_is_a_card_that_offers_the_request_again(self):
        class Refused(Exception):
            pass
        client = ScriptedClient(Refused("no"))
        with sandbox(client=client, approval=RecordingApproval()):
            view, page = self.sitting()
            page.until(lambda s: s["mode"] == "input")
            page.post("send", {"text": "do the thing"})
            state = page.until(lambda s: s["mode"] == "input" and any(i["kind"] == "error" for i in s["items"]))
            failed = [i for i in state["items"] if i["kind"] == "error"][0]
            self.assertEqual(failed["data"]["head"], agent.loop.FAILED_HEADING)
            self.assertEqual(failed["data"]["request"], "do the thing")
            self.assertTrue(failed["data"]["text"])
            self.assertNotIn("Up key", view.plain_text())
            self.assertNotIn("Ctrl+O", view.plain_text())
            page.post("send", {"text": "/exit"})
            self.ended()
        self.assertIn('if (failed && S.mode === "input") send(failed.data.request)', wv.PAGE)

    def test_dont_ask_again_ends_with_the_session_and_a_rule_for_good_is_its_own_step(self):
        draw = wv.PAGE.split("function approvalCard")[1].split("\n}\n")[0]
        self.assertIn('answer(box && box.checked ? "all" : "yes")', draw)            # the tick beside Save can only mean: until Eustace closes
        self.assertIn('always.addEventListener("click", () => answer(key))', draw)   # a rule for good: behind a link, by a button of its own
        self.assertNotIn("<select", draw)
        self.assertNotIn('el("select")', draw)
        self.assertIn('if (/^\\/help\\s*$/i.test(text)) { hideSuggest(); return show("help"); }', wv.PAGE)   # typed /help is the Help screen

    def test_only_the_cells_that_differ_are_named_with_their_column(self):
        cells = security.paths._changed_cells
        detail = "[cyan]Table:    header row 1: Action ID | Task | Status | Next Step[/cyan]"
        self.assertEqual(cells(["G-05 | Dig permit | Open | Requested"], ["G-05 | Dig permit | Complete | Approved"], detail),
                         [["Status", "Open", "Complete"], ["Next Step", "Requested", "Approved"]])
        self.assertEqual(cells(["a | b"], ["a | c"]), [["Column 2", "b", "c"]])                  # no heading known
        self.assertEqual(cells(["1 | x", "2 | y"], ["1 | z", "2 | w"], "header row 3: ID | What"), [["1  What", "x", "z"], ["2  What", "y", "w"]])
        for removed, added in ((["one line"], ["another line"]), (["a | b"], ["a | b | c"]), ([], ["a | b"]), (["a | b", "c | d"], ["a | e"])):
            self.assertEqual(cells(removed, added), [], (removed, added))                         # not rows of a table: the lines are shown

    def test_a_request_closes_with_its_steps_folded_and_its_files_with_buttons(self):
        client = ScriptedClient([call("write_file", json.dumps({"path": "note.txt", "content": "alpha\n"}), id="w")], [text("Done.")])
        with sandbox(client=client) as (ws, _):
            view, page = self.sitting()
            page.until(lambda s: s["mode"] == "input")
            page.post("send", {"text": "write it"})
            page.until(lambda s: s["mode"] == "menu")
            page.post("answer", {"id": page.state["ask"]["id"], "key": "yes"})
            page.until(lambda s: s["mode"] == "input" and any(i["kind"] == "saved" for i in s["items"]))
            items = page.state["items"]
            summary = next(i for i in items if i["kind"] == "summary")
            self.assertRegex(summary["data"]["text"], r"^1 action · 1 file · \d+s$")
            steps = [i for i in items if i["kind"] in ("tool", "detail")]
            self.assertTrue(steps)
            self.assertTrue(all(i["fold"] == summary["n"] for i in steps))            # every step of the request is under its closing line
            self.assertFalse(any(i["fold"] for i in items if i["kind"] not in ("tool", "detail")))   # and nothing else is: the reply stays in sight
            saved = next(i for i in items if i["kind"] == "saved")
            self.assertEqual([(f["n"], f["name"], f["new"]) for f in saved["data"]["files"]], [(1, "note.txt", True)])
            you = [i["data"]["text"] for i in items if i["kind"] == "you"]
            self.assertEqual(you, ["write it"])
            page.post("do", {"text": "/undo"})                                       # the card's Undo
            page.until(lambda s: s["mode"] in ("menu", "input") and not os.path.exists(os.path.join(ws, "note.txt")) or s["mode"] == "menu")
            if page.state["mode"] == "menu":
                page.post("stop", {})
            page.until(lambda s: s["mode"] == "input")
            page.post("send", {"text": "/exit"})
            self.ended()
        self.assertIn('fileButton("Open", "/open " + f.n)', wv.PAGE)
        self.assertIn('fileButton("Show in folder", "/show " + f.n)', wv.PAGE)
        self.assertIn('node.classList.toggle("old", all.slice(at + 1).length > 0)', wv.PAGE)   # an older request's card loses its buttons


class EarlierTests(WholeSittingTests):
    test_start_screen_request_reply_and_exit = test_an_approval_is_a_card_and_its_answer_writes_the_file = None
    get = HomeTests.get

    def test_earlier_conversations_are_a_list_of_their_own_without_markdown(self):
        client = ScriptedClient([text("**Bold** start, with `code` and a [link](https://example.com).")])
        with sandbox(client=client, approval=RecordingApproval()):
            view, page = self.sitting()
            page.until(lambda s: s["mode"] == "input")
            self.assertEqual(self.get(view, "earlier"), (200, {"rows": []}))
            page.post("send", {"text": "first question"})
            page.until(lambda s: s["mode"] == "input" and "Bold" in page.html())
            page.post("do", {"text": "/new"})
            page.until(lambda s: s["mode"] == "input" and "New conversation." in page.html())
            self.assertIn("Earlier conversations, above, lists it.", view.plain_text())           # the window names its button, not /resume
            rows = self.get(view, "earlier")[1]["rows"]
            self.assertEqual([(r["n"], r["title"]) for r in rows], [(1, "first question")])
            self.assertEqual(rows[0]["last"], "Bold start, with code and a link.")
            page.post("do", {"text": "/resume 1"})
            page.until(lambda s: s["mode"] == "input" and "Picked up" in page.html())
            page.post("send", {"text": "/exit"})
            self.ended()
        self.assertEqual(wv._no_markdown("# Title\n- one *two* __three__ snake_case"), "Title one two three snake_case")
        self.assertIn('$("earlier").addEventListener("click", () => show("earlier"))', wv.PAGE)
        self.assertIn('cancel.id = "earliercancel"', wv.PAGE)


class QuestionTests(WindowCase):
    def test_a_choice_a_typed_line_and_backing_out(self):
        got = []

        def work(view):
            got.append(view.ask_menu("Change 4 cells?", [("y", "Allow"), ("a", "Always"), ("n", "Don't allow")], index=2, notes={"a": "Until Eustace closes."}))
            got.append(view.ask_menu("Again?", [("y", "Yes")]))
            got.append(view.ask_line("Name: "))
            got.append(view.ask_line("Name: "))

        view, page = self.start(work)
        state = page.until(lambda s: s["mode"] == "menu")
        self.assertEqual(state["ask"], {"id": 1, "question": "Change 4 cells?", "options": [["y", "Allow"], ["a", "Always"], ["n", "Don't allow"]],
                                        "notes": {"a": "Until Eustace closes."}, "index": 2})
        self.assertIsNone(wv._WindowView.ask_menu.__defaults__[1])                              # no choice is highlighted unless one is named
        self.assertEqual(page.post("answer", {"id": 1, "key": "delete everything"}), 400)      # not one of the choices
        self.assertEqual(page.post("answer", {"id": 7, "key": "y"}), 200)                       # an answer to another question changes nothing
        self.assertEqual(got, [])
        page.post("answer", {"id": 1, "key": "a"})
        page.until(lambda s: s["mode"] == "menu" and s["ask"]["id"] == 2)
        page.post("answer", {"id": 1, "key": "y"})                                             # a second click on the old card
        self.assertEqual(got, ["a"])
        page.post("stop")                                                                       # Esc on a question backs out of it
        page.until(lambda s: s["mode"] == "line")
        page.post("line", {"id": 3, "text": "copy.xlsx\nsecond line"})
        page.until(lambda s: s["mode"] == "line" and s["ask"]["id"] == 4)
        page.post("stop")
        self.ended()
        self.assertEqual(got, ["a", None, "copy.xlsx", ""])

    def test_what_is_sent_while_eustace_works_waits_its_turn(self):
        got, go = [], threading.Event()

        def work(view):
            got.append(view.read_input())
            go.wait(5)
            got.append(view.take_steering())
            got.append(view.read_input())
            go.clear()
            go.wait(5)
            view.unsend()
            got.append(view.read_input())

        view, page = self.start(work)
        page.until(lambda s: s["mode"] == "input")
        page.post("send", {"text": "first"})
        page.until(lambda s: s["mode"] == "busy")
        for text in ("also this", "and that", "/undo", "after the command"):
            page.post("send", {"text": text})
        self.assertEqual(page.until(lambda s: len(s["queued"]) == 4)["queued"][0], "also this")
        go.set()
        page.until(lambda s: len(s["queued"]) == 1)
        self.assertEqual(got, ["first", ["also this", "and that"], "/undo"])
        go.set()
        page.until(lambda s: s["mode"] == "input" and not s["queued"])
        self.assertEqual(page.box, ["after the command"])                                       # put back in the box, not sent
        page.post("send", {"text": "/exit"})
        self.ended()

    def test_take_back_puts_what_waits_into_the_box(self):
        go = threading.Event()

        def work(view):
            view.read_input()
            go.wait(5)
            view.read_input()

        view, page = self.start(work)
        page.until(lambda s: s["mode"] == "input")
        page.post("send", {"text": "first"})
        page.until(lambda s: s["mode"] == "busy")
        page.post("send", {"text": "a second thought"})
        page.until(lambda s: s["queued"] == ["a second thought"])
        page.post("unqueue", {})
        page.until(lambda s: not s["queued"])
        self.assertEqual(page.box, ["a second thought"])                                        # not thrown away
        go.set()
        page.until(lambda s: s["mode"] == "input")
        page.post("send", {"text": "/exit"})
        self.ended()

    def test_the_page_says_how_things_stand_while_eustace_works_or_asks(self):
        page = wv.PAGE
        bar = page.split("function drawBar()")[1].split("function fitBar()")[0]
        self.assertIn('S.mode === "busy" && asked && !S.ended', bar)                             # "Working" needs no status text: the hub sends an unchanged bar only once
        self.assertIn('asking ? "Needs you"', bar)
        self.assertIn('"bar" in event.set || "status" in event.set', page)
        state = page.split("function drawState()")[1].split("\nfunction apply")[0]
        self.assertIn('document.title = waiting ? "Eustace is asking" : "Eustace"', state)       # a question is said on every screen and in the taskbar
        self.assertIn('document.body.classList.toggle("busy", busy || waiting)', state)
        self.assertIn('$("keyesc").hidden = !(mode === "busy" || menu || line)', state)          # Esc is named only while it does something
        self.assertIn("Sending when Eustace is done: ", state)                                   # what waits behind a typed command does not go at the next step
        self.assertIn('back.id = "unqueue"', state)

    def test_a_tall_card_keeps_its_buttons_in_reach(self):
        page = wv.PAGE
        self.assertIn("#card.on{display:block;max-height:calc(100vh - 250px);overflow-y:auto}", page)
        self.assertIn("#card.approval #choices{position:sticky;", page)
        self.assertIn('!$("card").contains(document.activeElement)', page)                       # Tab reaches the checkbox, the list and the links under the buttons

    def test_a_message_that_was_not_taken_is_not_lost(self):
        page = wv.PAGE
        send = page.split("function send(text, stay)")[1].split("\n}\n")[0]
        self.assertIn("if (r && r.ok) return;", send)
        self.assertIn("box.value = text", send)
        self.assertIn(f"const SENT_LIMIT = {wv.SENT_LIMIT};", page)
        keys = page.split('$("box").addEventListener("keydown"')[1].split('$("go")')[0]
        self.assertIn("box.value === sent[sentAt]", keys)                                        # Up never replaces something typed, and passes a message of several lines
        self.assertNotIn('!box.value.includes("\\n")', keys)

    def test_what_is_sent_just_as_eustace_turns_to_wait_is_read_and_not_left_waiting(self):
        got = []

        def work(view):
            ended = view._end_hush

            def arrives(replay):   # between read_input's look at the queue and the question: the page still shows "busy"
                view._end_hush = ended
                view._from_page("send", {"text": "just in time"})
                ended(replay)
            view._end_hush = arrives
            got.append(view.read_input())
            got.append(view.read_input())

        view, page = self.start(work)
        page.until(lambda s: s["mode"] == "input" and not s["queued"])
        self.assertEqual(got, ["just in time"])
        self.assertTrue(view.started)
        page.post("send", {"text": "/exit"})
        self.ended()

    def test_stop_ends_the_step_under_way_once(self):
        got = []

        def work(view):
            view.read_input()
            while True:
                try:
                    view.check_abort()
                except KeyboardInterrupt:
                    got.append("stopped")
                    break
                time.sleep(0.01)
            view.check_abort()
            view.read_input()

        view, page = self.start(work)
        page.until(lambda s: s["mode"] == "input")
        page.post("stop")                       # nothing is under way: nothing to stop, now or later
        page.post("send", {"text": "go"})
        page.until(lambda s: s["mode"] == "busy")
        time.sleep(0.1)
        self.assertEqual(got, [])
        page.post("stop")
        page.until(lambda s: s["mode"] == "input" and s["ask"]["id"] == 2)
        self.assertEqual(got, ["stopped"])
        page.post("send", {"text": "/exit"})
        self.ended()


class ServerTests(WindowCase):
    def get(self, view, path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", view.server.server_port, timeout=5)
        conn.request("GET", path, headers=headers or {})
        response = conn.getresponse()
        body = response.read() if response.getheader("Content-Type") != "text/event-stream" else b""
        conn.close()
        return response, body

    def test_only_eustaces_own_page_is_answered(self):
        def work(view):
            view.read_input()

        view, page = self.start(work)
        key = view.server.key
        self.assertEqual(view.server.server_address[0], "127.0.0.1")
        self.assertGreaterEqual(len(key), 30)
        response, body = self.get(view, f"/{key}/")
        self.assertEqual(response.status, 200)
        policy = response.getheader("Content-Security-Policy")
        nonce = policy.split("'nonce-")[1].split("'")[0]
        self.assertIn("default-src 'none'", policy)
        self.assertIn("connect-src 'self'", policy)
        self.assertNotIn("unsafe-inline'; script", policy)
        self.assertIn(f'<script nonce="{nonce}">'.encode(), body)
        self.assertEqual(body.count(b"<script"), 1)
        self.assertNotIn(b"http://", body.replace(b"http://www.w3.org", b""))                    # the page loads nothing from anywhere
        self.assertNotIn(b"https://", body)
        self.assertNotEqual(nonce, self.get(view, f"/{key}/")[0].getheader("Content-Security-Policy").split("'nonce-")[1].split("'")[0])
        other = key[:-1] + ("x" if key[-1] != "x" else "y")          # one character off, whatever the key ends in
        for path, headers in ((f"/{other}/", {}), ("/", {}), (f"/{key}", {}), (f"/{key}/other", {}), ("/events", {}),
                              (f"/{key}/", {"Host": "evil.example"}), (f"/{key}/", {"Host": f"localhost:{view.server.server_port}"}),
                              (f"/{key}/events", {"Origin": "https://evil.example"}), (f"/{key}/../{key}/x", {})):
            self.assertEqual(self.get(view, path, headers)[0].status, 404, path)
        self.assertEqual(page.post("send", {"text": "x"}, base="/wrong-key/"), 404)
        self.assertEqual(page.post("send", {"text": "x"}, headers={"Origin": "https://evil.example"}), 404)
        self.assertEqual(page.post("send", {"text": "x"}, headers={"Host": "evil.example"}), 404)
        for what, data in (("send", {"text": ""}), ("send", {"text": 5}), ("send", {}), ("send", b"[1]"), ("send", b"{broken"), ("run", {"command": "x"}),
                           ("send", {"text": "x" * (wv.SENT_LIMIT + 1)})):
            self.assertEqual(page.post(what, data), 400, (what, str(data)[:40]))
        try:   # refused unread: the answer is 413 where it arrives, and on Windows the connection may end first
            self.assertEqual(page.post("send", b"x" * (wv.POST_LIMIT + 1)), 413)
        except OSError:
            pass
        self.assertEqual(page.state["mode"], "input")
        page.post("send", {"text": "/exit"})
        self.ended()

    def test_closing_the_window_ends_eustace_and_a_reload_does_not(self):
        got = []

        def work(view):
            try:
                view.read_input()
            except EOFError:
                got.append("closed")
                raise

        view, page = self.start(work)
        page.until(lambda s: s["mode"] == "input")
        page.close()
        time.sleep(0.2)
        again = self.page(view)                 # back within the moment a reload takes
        time.sleep(1.0)
        self.assertTrue(self.thread.is_alive())
        self.assertEqual(again.state["mode"], "input")
        again.post("bye")
        again.close()
        self.ended()
        self.assertEqual(got, ["closed"])
        self.assertIsInstance(view.error, EOFError)

    def test_a_window_that_never_shows_is_said_before_the_session_starts(self):
        ran = []
        with mock.patch.object(wv, "CONNECT_SECONDS", 0.3):
            view = wv._WindowView()
            with self.assertRaises(ui.view.NoWindow) as raised:
                view.run(lambda: ran.append(1))
        self.assertIn("did not show", str(raised.exception))
        self.assertEqual(ran, [])
        with mock.patch.object(wv._WindowView, "launch", staticmethod(wv.open_window)), mock.patch.object(wv, "find_edge", lambda: None):
            with self.assertRaises(ui.view.NoWindow) as raised:
                wv._WindowView().run(lambda: ran.append(1))
        self.assertIn("Microsoft Edge was not found", str(raised.exception))
        self.thread = threading.Thread(target=lambda: None)
        self.thread.start()


class ChoosingTheViewTests(unittest.TestCase):
    def setUp(self):
        for table in (ui.view._WINDOW, ui.view._TEXTUAL):
            patch = mock.patch.dict(table, {"failed": None, "told": False})
            patch.start()
            self.addCleanup(patch.stop)

    def wanted(self, config=None, env="", args=()):
        with mock.patch.object(core.config, "_read_config", lambda: config or {}), mock.patch.dict(os.environ, {"EUSTACE_VIEW": env}), \
                mock.patch.object(core.flags, "_ARGS", list(args)):
            return ui.view.view_wanted()

    def test_the_window_is_the_view_unless_another_is_named(self):
        self.assertEqual(self.wanted(), "window")
        self.assertEqual(self.wanted({"view": "textual"}), "textual")
        self.assertEqual(self.wanted({"view": "Classic "}), "textual")              # 3.8.0: the classic screen's name means the terminal
        self.assertEqual(self.wanted({"view": "window"}, env="classic"), "textual")
        self.assertEqual(self.wanted({"view": "classic"}, args=["--edge"]), "window")
        self.assertEqual(self.wanted({"view": "window"}, args=["--terminal"]), "textual")
        self.assertEqual(self.wanted({"view": "edge"}), "window")
        for flag in ("--edge", "--terminal"):
            self.assertIn(flag, core.flags._FLAGS)

    def test_a_pc_without_edge_just_gets_the_terminal_view_unless_the_window_was_asked_for(self):
        for asked, said in (("", False), ("window", True)):
            ui.view._WINDOW.update(failed=None, told=False)
            with mock.patch.object(ui.view, "_view_asked", lambda: asked), mock.patch.object(wv, "find_edge", lambda: None), \
                    mock.patch.object(ui.view.security.paths, "log_event"):
                self.assertNotEqual(ui.view._view_class().__name__, "_WindowView")
                self.assertEqual("could not open its own window" in ui.view._fallback_notice(), said, asked)
        ui.view._WINDOW.update(failed="The window did not show within 20 seconds.", told=False)
        with mock.patch.object(ui.view, "_view_asked", lambda: ""):
            self.assertIn("did not show", ui.view._fallback_notice())       # a window that should have opened and did not is always said

    def test_without_edge_the_other_view_is_shown_and_says_why_once(self):
        with mock.patch.object(ui.view, "_view_asked", lambda: "window"), mock.patch.object(wv, "find_edge", lambda: None), \
                mock.patch.object(ui.view.security.paths, "log_event") as logged:
            chosen = ui.view._view_class()
            self.assertNotEqual(chosen.__name__, "_WindowView")
            self.assertEqual(logged.call_args.kwargs["view"], "window")
            notice = ui.view._fallback_notice()
            self.assertIn("could not open its own window", notice)
            self.assertIn("Microsoft Edge was not found", notice)
            self.assertEqual(ui.view._fallback_notice(), "")
        with mock.patch.object(ui.view, "view_wanted", lambda: "window"), mock.patch.object(wv, "find_edge", lambda: "/somewhere/msedge"):
            ui.view._WINDOW["failed"] = None
            self.assertIs(ui.view._view_class(), wv._WindowView)

    def test_a_window_that_does_not_open_hands_the_session_to_the_next_view(self):
        ran = []

        class Failing(ui.view.View):
            console = core.term.console

            def run(self, work):
                raise ui.view.NoWindow("The window did not show within 20 seconds.")

        class Working(ui.view.View):
            console = core.term.console

            def run(self, work):
                work()

        views = iter([Failing(), Working()])
        with mock.patch.object(ui.view, "_new_view", lambda: next(views)), mock.patch.object(ui.view.security.paths, "log_event"), \
                mock.patch.object(ui.view, "_console_input_mode", lambda: None):
            ui.view._run_fullscreen(lambda: ran.append(ui.view.SCREEN.__class__.__name__))
        self.assertEqual(ran, ["Working"])
        self.assertIsNone(ui.view.SCREEN)
        self.assertIn("did not show", ui.view._WINDOW["failed"])


class FindingEdgeTests(unittest.TestCase):
    def test_edge_is_started_with_one_page_and_nothing_else(self):
        with mock.patch.object(wv, "find_edge", lambda: r"C:\Edge\msedge.exe"), mock.patch.object(wv.subprocess, "Popen") as started, \
                mock.patch.object(wv, "screen_size", lambda: None):
            wv.open_window("http://127.0.0.1:5/key/")
        (argv,), kwargs = started.call_args
        self.assertEqual(argv, [r"C:\Edge\msedge.exe", "--app=http://127.0.0.1:5/key/", f"--window-size={wv.WINDOW_SIZE}"])
        with mock.patch.object(wv, "find_edge", lambda: r"C:\Edge\msedge.exe"), mock.patch.object(wv.subprocess, "Popen") as started, \
                mock.patch.object(wv, "screen_size", lambda: (1280, 720)):
            wv.open_window("http://127.0.0.1:5/key/")
        self.assertEqual(started.call_args[0][0], [r"C:\Edge\msedge.exe", "--app=http://127.0.0.1:5/key/", "--start-maximized"])   # a small screen
        self.assertNotIn("shell", kwargs)
        with mock.patch.object(wv, "find_edge", lambda: r"C:\Edge\msedge.exe"), mock.patch.object(wv.subprocess, "Popen", side_effect=OSError("blocked")):
            with self.assertRaises(ui.view.NoWindow):
                wv.open_window("http://127.0.0.1:5/key/")


if __name__ == "__main__":
    unittest.main()


class EmptyConnectionsTests(unittest.TestCase):
    """With nothing to draw, the Connections screen says how it gets filled, in a box that has room."""

    def test_the_empty_message_has_a_row_of_its_own(self):
        from eustace.ui import window_view
        self.assertIn("#map.none{grid-template-columns:minmax(0,1fr);grid-template-rows:minmax(0,1fr)}", window_view.PAGE)

    def test_it_says_how_the_screen_fills(self):
        from eustace.ui import window_view
        for words in ("Nothing to connect yet", "No facts on record yet", "Each project's dates, amounts, and people show here once you choose your projects folder."):
            self.assertIn(words, window_view.PAGE)

    def test_before_any_document_is_read_it_leads_with_the_read_button(self):
        from eustace.ui import window_view
        for words in ("No documents have been read yet", "Show the tracker facts anyway", "data.items.every(it => it.record)",
                      "Reading can take a few minutes, and uses one AI request for each document."):
            self.assertIn(words, window_view.PAGE)

    def test_the_tab_says_beta(self):
        from eustace.ui import window_view
        self.assertIn('<button id="tab-map">Connections<span class="beta"', window_view.PAGE)


class ResolveConnectionTests(unittest.TestCase):
    """A connection's card has Resolve: the user says what settles it, and the resolved ones stay in reach."""

    def test_the_page_asks_and_sends_the_answer(self):
        from eustace.ui import window_view
        for words in ('el("button", "resolve", "Resolve")', '"/connections resolve " + M.settle + " " + said', '"/connections reopen " + link.key',
                      'chip("resolved", "Resolved", done.length)', "What is the right answer, or what did Eustace miss?"):
            self.assertIn(words, window_view.PAGE)
