"""The log: what libraries report goes to a file and never onto the screen (2.4.1)."""
import contextlib
import io
import logging
import os
import sys
import unittest
import warnings

from _harness import ScriptedClient, RecordingApproval, sandbox, text, call, output
from eustace import agent, core, program, security, service, toolset, ui
from test_screen import fullscreen, mode, wait_for, ENTER


@contextlib.contextmanager
def logging_set_up():
    """A sandbox with Eustace's logging switched on the way main() does it, and undone afterwards. Yields a
    function that returns the log's text, and the stand-in that catches anything written to the real stderr."""
    root = logging.getLogger()
    saved = (list(root.handlers), sys.stderr, warnings.showwarning, core.log._LOG_STATE["warnings"])
    with sandbox() as (ws, home):
        sys.stderr = console = io.StringIO()
        core.log._LOG_STATE["warnings"] = 0
        try:
            core.log._setup_logging()

            def log() -> str:
                try:
                    with open(os.path.join(home, core.log.LOG_NAME), encoding="utf-8") as f:
                        return f.read()
                except FileNotFoundError:
                    return ""
            yield log, console
        finally:
            logging.captureWarnings(False)
            root.handlers[:] = saved[0]
            sys.stderr, warnings.showwarning, core.log._LOG_STATE["warnings"] = saved[1:]


def broken_pdf(path: str) -> None:
    """A one-page PDF whose cross-reference table points at the wrong places, as scanners and print drivers
    often write them. pypdf reads it and reports what it had to work around."""
    from pypdf import PdfWriter
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    whole = io.BytesIO()
    writer.write(whole)
    data = whole.getvalue()
    at = data.rindex(b"startxref")
    with open(path, "wb") as f:
        f.write(data[:at] + b"startxref\n7\n%%EOF\n")


class LogTests(unittest.TestCase):
    def test_without_the_setup_python_writes_a_librarys_warning_to_the_console(self):
        # the fault as it was: nothing said where warnings go, so Python's last resort was stderr
        root = logging.getLogger()
        with sandbox():
            saved, sys.stderr = sys.stderr, io.StringIO()
            handlers, root.handlers[:] = list(root.handlers), []   # as in a fresh process
            try:
                logging.getLogger("pypdf._reader").warning("Invalid Root object in trailer")
                self.assertIn("Invalid Root object", sys.stderr.getvalue())
            finally:
                sys.stderr, root.handlers[:] = saved, handlers

    def test_what_a_library_logs_goes_to_the_file_and_not_the_console(self):
        with logging_set_up() as (log, console):
            logging.getLogger("pypdf._reader").warning("Invalid Root object in trailer")
            logging.getLogger("some.library").error("it broke")
            self.assertEqual(console.getvalue(), "")
            self.assertIn("WARNING pypdf._reader: Invalid Root object in trailer", log())
            self.assertIn("ERROR some.library: it broke", log())
            self.assertEqual(core.log._LOG_STATE["warnings"], 2)

    def test_warnings_go_to_the_file_too(self):
        with logging_set_up() as (log, console):
            filters = warnings.filters[:]
            warnings.simplefilter("always")
            try:
                warnings.warn("this call is deprecated", DeprecationWarning)
            finally:
                warnings.filters[:] = filters
            self.assertEqual(console.getvalue(), "")
            self.assertIn("this call is deprecated", log())

    def test_reading_a_pdf_that_makes_pypdf_complain_leaves_the_console_clean(self):
        with logging_set_up() as (log, console):
            broken_pdf("scan.pdf")
            shown = toolset.files._read_pdf("scan.pdf")
            self.assertIn("PDF Pages: 1", shown)
            self.assertIn("pypdf", log(), "the file did not make pypdf report anything, so this test proves nothing")
            self.assertEqual(console.getvalue(), "")
            self.assertGreaterEqual(core.log._LOG_STATE["warnings"], 1)

    def test_setting_up_twice_writes_each_record_once(self):
        with logging_set_up() as (log, console):
            core.log._setup_logging()
            logging.getLogger("x").warning("only once")
            self.assertEqual(log().count("only once"), 1)

    def test_a_record_is_one_line_and_a_huge_one_is_cut(self):
        with logging_set_up() as (log, console):
            logging.getLogger("pypdf._cmap").warning("font dictionary {'/Widths': [%s]}\nsecond line", ", ".join(["556"] * 2000))
            lines = log().splitlines()
            self.assertEqual(len(lines), 1)
            self.assertLess(len(lines[0]), core.log.LOG_LINE_MAX + 20)
            self.assertTrue(lines[0].endswith("[cut]"))

    def test_a_log_that_cannot_be_written_stays_silent(self):
        with logging_set_up() as (log, console):
            os.mkdir(os.path.join(core.env.EUSTACE_HOME, core.log.LOG_NAME))   # a folder where the file should be
            logging.getLogger("x").warning("nowhere to go")
            self.assertEqual(console.getvalue(), "")

    def test_an_overgrown_log_keeps_its_newer_half(self):
        with logging_set_up() as (log, console):
            path = os.path.join(core.env.EUSTACE_HOME, core.log.LOG_NAME)
            with open(path, "w", encoding="utf-8") as f:
                for i in range(40000):
                    f.write(f"line {i:06d} of an old run of Eustace\n")
            self.assertGreater(os.path.getsize(path), core.log.LOG_MAX_BYTES)
            core.log._setup_logging()
            lines = log().splitlines()
            self.assertLessEqual(os.path.getsize(path), core.log.LOG_MAX_BYTES // 2 + 100)
            self.assertEqual(lines[-1], "line 039999 of an old run of Eustace")
            self.assertRegex(lines[0], r"^line \d{6} of an old run of Eustace$")   # starts on a whole line

    def test_status_names_the_log_and_counts_the_warnings(self):
        with logging_set_up() as (log, console):
            logging.getLogger("x").warning("one")
            ui.commands._cmd_status({"messages": []}, "")
            shown = " ".join(output().split())
            self.assertIn(core.log.LOG_NAME, shown)
            self.assertIn("1 warning(s)", shown)


class StderrStreamTests(unittest.TestCase):
    def test_whole_lines_are_logged_and_a_part_line_waits_for_its_end(self):
        with logging_set_up() as (log, console):
            stream = core.log._LogStream()
            self.assertEqual(stream.write("Traceback (most recent"), 22)
            self.assertEqual(log(), "")
            stream.write(" call last):\n  File x\n\n")
            self.assertEqual([line.split("stderr: ")[1] for line in log().splitlines()],
                             ["Traceback (most recent call last):", "File x"])
            stream.write("no newline at the end")
            stream.flush()
            self.assertIn("stderr: no newline at the end", log())
            self.assertFalse(stream.isatty())
            print("printed", file=stream)   # the way a library writes to it
            self.assertIn("stderr: printed", log())

    def test_the_view_takes_stderr_for_as_long_as_it_is_up_and_gives_it_back(self):
        seen = {}

        def session():
            seen["during"] = sys.stderr
            print("a library wrote this to stderr", file=sys.stderr)
            sys.stderr.write("and this without a newline")
            logging.getLogger("pypdf._reader").warning("Ignoring wrong pointing object 63 0 (offset 0)")
            core.term.console.print("done")

        with logging_set_up() as (log, console):
            shown, screen = fullscreen(session, lambda pipe, screen: None)
            self.assertIs(sys.stderr, console, "the console's stderr is back once the view has closed")
            self.assertIsInstance(seen["during"], core.log._LogStream)
            self.assertEqual(console.getvalue(), "")
            for line in ("stderr: a library wrote this to stderr", "stderr: and this without a newline",
                         "pypdf._reader: Ignoring wrong pointing object"):
                self.assertIn(line, log())
            self.assertNotIn("library wrote", shown)

    def test_stderr_comes_back_when_the_session_fails(self):
        def session():
            raise RuntimeError("the session broke")

        with logging_set_up() as (log, console):
            with self.assertRaises(RuntimeError):
                fullscreen(session, lambda pipe, screen: None)
            self.assertIs(sys.stderr, console)

    def test_a_pdf_read_as_a_tool_in_the_view_draws_nothing_outside_it(self):
        def script(pipe, screen):
            mode(screen, "input")
            pipe.send_text("what does scan.pdf say" + ENTER)
            wait_for(lambda: "One blank page." in screen.transcript.plain_text())
            mode(screen, "input")
            pipe.send_text("/exit" + ENTER)

        client = ScriptedClient([call("read_file", '{"path": "scan.pdf"}', id="c1")], [text("One blank page.")])
        with logging_set_up() as (log, console):
            core.key.client, security.paths.APPROVAL_HANDLER = client, RecordingApproval(default=True)
            saved = service.client._init_client, security.checkpoints._TURN["id"], security.checkpoints._TURN.get("request", ""), agent.sessions.AUTOSAVE_NAME
            service.client._init_client = lambda: None
            try:
                broken_pdf("scan.pdf")
                shown, screen = fullscreen(program.main._session, script)
            finally:
                service.client._init_client, security.checkpoints._TURN["id"], security.checkpoints._TURN["request"], agent.sessions.AUTOSAVE_NAME = saved
                toolset.plan.set_tasks([])
            self.assertEqual(console.getvalue(), "")
            self.assertIn("pypdf", log())
            self.assertNotIn("startxref", shown)


if __name__ == "__main__":
    unittest.main()
