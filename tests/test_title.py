"""The window title: the terminal tab reads "★ Eustace" while Eustace runs and gets its old title back at exit."""
import unittest
from unittest import mock

from _harness import RecordingApproval, sandbox
import subprocess
from eustace import security, toolset, ui


class FakeWindow:
    def __init__(self, title="Windows PowerShell", readable=True, settable=True):
        self.title, self.readable, self.settable, self.sets = title, readable, settable, []

    def read(self):
        return self.title if self.readable else None

    def set(self, title):
        self.sets.append(title)
        if self.settable:
            self.title = title
        return self.settable


class WindowTitleTests(unittest.TestCase):
    def window(self, **kwargs):
        window = FakeWindow(**kwargs)
        ui.title._read_console_title, ui.title._set_console_title = window.read, window.set
        return window

    def test_the_title_is_the_unicode_star_and_the_name(self):
        # Windows Terminal draws tab titles in its own font: a glyph from Eustace Mono would not show there
        self.assertEqual(ui.title.WINDOW_TITLE, "★ Eustace")
        self.assertFalse(any(0xE000 <= ord(c) <= 0xF8FF for c in ui.title.WINDOW_TITLE))

    def test_it_sets_the_title_and_puts_the_old_one_back_once(self):
        with sandbox():
            window = self.window()
            self.assertTrue(ui.title._adopt_window_title())
            self.assertEqual(window.title, "★ Eustace")
            ui.title._restore_window_title()
            self.assertEqual(window.title, "Windows PowerShell")
            ui.title._restore_window_title()  # registered with atexit; a second call changes nothing
            self.assertEqual(len(window.sets), 2)

    def test_setting_it_again_keeps_the_first_title_to_restore(self):
        with sandbox():
            window = self.window()
            ui.title._adopt_window_title()
            window.title = "something a command set"
            self.assertTrue(ui.title._adopt_window_title())
            self.assertEqual(window.title, "★ Eustace")
            ui.title._restore_window_title()
            self.assertEqual(window.title, "Windows PowerShell")

    def test_nothing_is_remembered_without_a_console_or_when_windows_refuses(self):
        for kwargs in (dict(readable=False), dict(settable=False)):
            with sandbox():
                window = self.window(**kwargs)
                self.assertFalse(ui.title._adopt_window_title(), kwargs)
                ui.title._restore_window_title()
                self.assertEqual(window.sets, [] if not kwargs.get("readable", True) else ["★ Eustace"], kwargs)

    def test_a_shell_command_that_retitles_the_window_is_undone(self):
        with sandbox(approval=RecordingApproval(default=True)):
            window = self.window()
            ui.title._adopt_window_title()

            def command(*args, **kwargs):
                window.title = "Windows PowerShell"
                return mock.Mock(returncode=0, stdout="", stderr="")

            with mock.patch.object(security.paths, "_trusted_powershell", lambda: "powershell.exe"), \
                    mock.patch.object(subprocess, "run", command):
                self.assertTrue(toolset.textio.run_powershell("Write-Host hi").startswith("Exit code: 0"))
            self.assertEqual(window.title, "★ Eustace")
            self.assertEqual(len(window.sets), 2)  # once at the start, once after the command

    def test_a_shell_command_leaves_the_title_alone_when_eustace_never_set_it(self):
        with sandbox(approval=RecordingApproval(default=True)):
            window = self.window(readable=False)
            with mock.patch.object(security.paths, "_trusted_powershell", lambda: "powershell.exe"), \
                    mock.patch.object(subprocess, "run", lambda *a, **k: mock.Mock(returncode=0, stdout="", stderr="")):
                self.assertTrue(toolset.textio.run_powershell("Write-Host hi").startswith("Exit code: 0"))
            self.assertEqual(window.sets, [])


if __name__ == "__main__":
    unittest.main()
