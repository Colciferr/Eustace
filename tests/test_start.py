"""Starting Eustace without eustace.exe: "python -m eustace", the check of what typing "eustace" does in a new
PowerShell window, and the three ways of making it start this install (PATH, eustace.cmd, a profile function)."""
import contextlib
import io
import json
import ntpath
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from _harness import TempFolder, cli, everywhere, owner
from eustace import agent, core, install, ui

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OURS = f"Eustace v{core.base.VERSION}"
PYTHON = os.path.join(os.sep, "envs", "eustace", "Scripts", "python.exe")


class _Registry:
    """Stands in for winreg: the two PATH values, and a count of writes."""

    REG_SZ, REG_EXPAND_SZ, REG_DWORD = 1, 2, 4
    HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE = "HKCU", "HKLM"
    KEY_QUERY_VALUE, KEY_SET_VALUE = 1, 2

    def __init__(self, user=None, machine="C:\\Windows", kind=2, read_error=None):
        self.values = {"HKCU": (user, kind), "HKLM": (machine, 2)}
        self.writes, self.read_error = [], read_error

    def OpenKey(self, root, sub, reserved=0, access=0):
        registry = self

        class Key:
            def __enter__(self):
                return root

            def __exit__(self, *exc):
                return False
        if registry.read_error and access == registry.KEY_QUERY_VALUE:
            raise registry.read_error
        return Key()

    def QueryValueEx(self, root, name):
        value, kind = self.values[root]
        if value is None:
            raise FileNotFoundError(name)
        return value, kind

    def SetValueEx(self, root, name, reserved, kind, value):
        self.writes.append((root, name, kind, value))
        self.values[root] = (value, kind)

    @staticmethod
    def ExpandEnvironmentStrings(text):
        return text.replace("%HOME%", "C:\\Users\\me")


@contextlib.contextmanager
def _registry(**kwargs):
    reg = _Registry(**kwargs)
    # Windows' own rules for paths (drive letters, case, backslashes), whatever system the tests run on
    with everywhere("winreg", reg), mock.patch.object(install.startcmd, "_announce_environment") as told, \
            mock.patch.object(os, "path", ntpath):
        reg.told = told
        yield reg


class UserPathTests(unittest.TestCase):
    A, B, NEW = "C:\\Tools\\a", "C:\\Tools\\b", "C:\\Users\\me\\.eustace\\bin"

    def test_end_adds_after_everything_and_keeps_the_rest_as_it_was(self):
        with _registry(user=f"{self.A};{self.B}") as reg:
            self.assertTrue(install.startcmd._user_path_set(self.NEW, "end"))
            self.assertEqual(reg.writes, [("HKCU", "Path", 2, f"{self.A};{self.B};{self.NEW}")])
            reg.told.assert_called_once()

    def test_front_goes_before_everything_and_moves_an_entry_already_there(self):
        with _registry(user=f"{self.A};{self.NEW};{self.B}") as reg:
            self.assertTrue(install.startcmd._user_path_set(self.NEW, "front"))
            self.assertEqual(reg.values["HKCU"][0], f"{self.NEW};{self.A};{self.B}")

    def test_nothing_is_written_when_nothing_would_change(self):
        for where, user in (("end", f"{self.A};{self.NEW}"), ("end", f"{self.NEW};{self.A}"),
                            ("front", f"{self.NEW};{self.A}"), ("gone", self.A), ("gone", None)):
            with _registry(user=user) as reg:
                self.assertFalse(install.startcmd._user_path_set(self.NEW, where), (where, user))
                self.assertEqual(reg.writes, [])
                reg.told.assert_not_called()

    def test_gone_removes_every_spelling_of_the_folder_and_nothing_else(self):
        with _registry(user=f"{self.A};%HOME%\\.eustace\\bin;{self.B};\"{self.NEW}\\\"") as reg:
            self.assertTrue(install.startcmd._user_path_set(self.NEW, "gone"))
            self.assertEqual(reg.values["HKCU"][0], f"{self.A};{self.B}")

    def test_an_entry_spelled_with_a_variable_counts_as_already_there(self):
        with _registry(user="%HOME%\\.eustace\\bin") as reg:
            self.assertFalse(install.startcmd._user_path_set(self.NEW, "end"))
            self.assertEqual(reg.writes, [])

    def test_the_stored_type_is_kept_and_a_path_never_set_is_created(self):
        with _registry(user=self.A, kind=_Registry.REG_SZ) as reg:
            install.startcmd._user_path_set(self.NEW, "end")
            self.assertEqual(reg.writes[0][2], _Registry.REG_SZ)
        with _registry(user=None) as reg:
            self.assertTrue(install.startcmd._user_path_set(self.NEW, "front"))
            self.assertEqual(reg.writes, [("HKCU", "Path", _Registry.REG_EXPAND_SZ, self.NEW)])

    def test_a_path_that_cannot_be_read_is_never_written(self):
        # the dangerous mistake: taking "could not read it" for "it is empty" and replacing the whole PATH
        for problem in (PermissionError("denied"), OSError("broken")):
            with _registry(user=self.A, read_error=problem) as reg:
                with self.assertRaises(OSError):
                    install.startcmd._user_path_set(self.NEW, "front")
                self.assertEqual(reg.writes, [])
        with _registry(user=self.A, kind=_Registry.REG_DWORD) as reg:
            with self.assertRaises(OSError):
                install.startcmd._user_path_set(self.NEW, "end")
            self.assertEqual(reg.writes, [])

    def test_a_folder_that_would_split_the_path_or_is_relative_is_refused(self):
        with _registry(user=self.A) as reg:
            for folder in ("C:\\a;b", "bin", ""):
                with self.assertRaises(OSError):
                    install.startcmd._user_path_set(folder, "end")
            self.assertEqual(reg.writes, [])

    def test_a_new_window_gets_the_machine_path_then_the_users(self):
        with _registry(user="%HOME%\\bin;", machine="C:\\Windows;C:\\Windows\\System32;"):
            self.assertEqual(install.startcmd._new_window_path(), "C:\\Windows;C:\\Windows\\System32;C:\\Users\\me\\bin")
        with _registry(user=None, machine="C:\\Windows"):
            self.assertEqual(install.startcmd._new_window_path(), "C:\\Windows")


class ProbeTests(unittest.TestCase):
    def _probe(self, stdout=b"", stderr=b"", error=None, code=0):
        def run(argv, **kwargs):
            self.seen = (argv, kwargs)
            if error:
                raise error
            return NS(stdout=stdout, stderr=stderr, returncode=code)
        with mock.patch.object(subprocess, "run", run), \
                mock.patch.object(install.startcmd, "_new_window_path", lambda: "C:\\fresh"), \
                mock.patch.object(install.update, "_quiet_cwd", tempfile.gettempdir):
            return install.startcmd._probe_start("powershell.exe")

    def test_the_installed_command_answering_with_this_version_works(self):
        out = (f"EUSTACE-PROBE kind=Application\r\nEUSTACE-PROBE source=C:\\bin\\eustace.exe\r\n"
               f"EUSTACE-PROBE out={OURS}\r\nEUSTACE-PROBE exit=0\r\n").encode()
        found = self._probe(out)
        self.assertEqual((found["works"], found["kind"], found["source"]), (True, "Application", "C:\\bin\\eustace.exe"))

    def test_the_new_process_gets_the_path_a_new_window_would_and_loads_the_profile(self):
        self._probe(b"EUSTACE-PROBE kind=none\n")
        argv, kwargs = self.seen
        self.assertEqual(kwargs["env"]["PATH"], "C:\\fresh")
        self.assertNotIn("-NoProfile", argv)
        self.assertNotIn("-EncodedCommand", argv)   # security tools flag encoded commands
        self.assertEqual(argv[-2:], ["-Command", install.startcmd._START_PROBE])
        self.assertNotIn('"', install.startcmd._START_PROBE)      # one argument, no quoting to go wrong
        self.assertNotIn("\n", install.startcmd._START_PROBE)
        self.assertIn("$_.Exception.Message", install.startcmd._START_PROBE)  # the error alone, without "At line:1 char:310"
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)

    def test_another_version_or_any_other_output_does_not_work(self):
        for said in ("Eustace v1.2.0", "No module named 'openai'", OURS + " extra", ""):
            out = f"EUSTACE-PROBE kind=Function\nEUSTACE-PROBE out={said}\n".encode()
            self.assertFalse(self._probe(out)["works"], said)

    def test_a_blocked_program_is_reported_with_powershells_own_words(self):
        out = (b"EUSTACE-PROBE kind=Application\nEUSTACE-PROBE source=C:\\bin\\eustace.exe\n"
               b"EUSTACE-PROBE error=Program 'eustace.exe' failed to run: This program is blocked by group policy.\n"
               b"EUSTACE-PROBE exit=\n")
        found = self._probe(out)
        self.assertFalse(found["works"])
        self.assertIn("blocked by group policy", found["error"])

    def test_where_in_the_checks_own_text_an_error_happened_is_left_out(self):
        # as Windows PowerShell 5.1 and 7 really reported a program that Windows refused to start
        for said, want in (
                ("Program 'eustace.exe' failed to run: Access is deniedAt line:1 char:310 + ... ile=' + $c.ScriptBlock.File }; "
                 "try { & eustace --version 2>&1 | ForEa ... + ~~~~~~~~~~", "Program 'eustace.exe' failed to run: Access is denied"),
                ("Program 'eustace.exe' failed to run: Access is denied At C:\\Users\\me\\x.ps1:6 char:19 + try {",
                 "Program 'eustace.exe' failed to run: Access is denied"),
                ("An error occurred trying to start process 'C:\\bin\\eustace.exe' with working directory 'C:\\At home'. Access is denied.",
                 "An error occurred trying to start process 'C:\\bin\\eustace.exe' with working directory 'C:\\At home'. Access is denied.")):
            out = ("EUSTACE-PROBE kind=Application\nEUSTACE-PROBE error=" + said + "\n").encode()
            self.assertEqual(self._probe(out)["error"], want)

    def test_a_function_comes_with_its_file_and_its_text(self):
        out = (b"EUSTACE-PROBE kind=Function\nEUSTACE-PROBE source= python C:\\old\\cli.py @args \n"
               b"EUSTACE-PROBE file=C:\\Users\\me\\Documents\\WindowsPowerShell\\profile.ps1\n"
               b"EUSTACE-PROBE out=ModuleNotFoundError: No module named 'openai'\nEUSTACE-PROBE exit=1\n")
        found = self._probe(out)
        self.assertEqual(found["file"], "C:\\Users\\me\\Documents\\WindowsPowerShell\\profile.ps1")
        self.assertEqual(found["source"], "python C:\\old\\cli.py @args")
        self.assertEqual(found["out"], ["ModuleNotFoundError: No module named 'openai'"])

    def test_lines_that_are_not_the_probes_own_are_ignored(self):
        # a profile can print anything, including something that looks like a version
        out = f"Welcome back!\n{OURS}\nEUSTACE-PROBE kind=none\n".encode()
        found = self._probe(out)
        self.assertEqual((found["kind"], found["works"]), ("none", False))

    def test_a_check_that_could_not_run_says_so_and_is_no_kind_at_all(self):
        for kwargs in ({"error": OSError("blocked")}, {"error": subprocess.TimeoutExpired("powershell", 180)},
                       {"stderr": b"Windows PowerShell is disabled", "code": 1}, {}):
            found = self._probe(**kwargs)
            self.assertEqual((found["kind"], found["works"]), ("", False))
            self.assertTrue(found["error"])

    def test_output_in_the_consoles_code_page_does_not_break_the_reading(self):
        out = b"EUSTACE-PROBE kind=Application\nEUSTACE-PROBE source=C:\\Users\\Ren\x82\\eustace.exe\nEUSTACE-PROBE out=" + OURS.encode() + b"\n"
        self.assertTrue(self._probe(out)["works"])


class RunsThisVersionTests(unittest.TestCase):
    def test_only_this_versions_own_answer_counts(self):
        cases = ((OURS.encode() + b"\r\n", True), (b"Eustace v0.0.1\n", False), (b"", False),
                 (b"warning\n" + OURS.encode(), True), (OURS.encode() + b"0", False))
        for stdout, want in cases:
            with mock.patch.object(subprocess, "run", lambda argv, **k: NS(stdout=stdout, returncode=0)), \
                    mock.patch.object(install.update, "_quiet_cwd", tempfile.gettempdir):
                self.assertEqual(install.startcmd._runs_this_version(["x"]), want, stdout)

    def test_a_program_that_cannot_be_started_does_not_count(self):
        for problem in (PermissionError(13, "Access is denied"), OSError(1260, "blocked by group policy"),
                        FileNotFoundError("gone"), subprocess.TimeoutExpired("x", 1)):
            def run(argv, **k):
                raise problem
            with mock.patch.object(subprocess, "run", run), mock.patch.object(install.update, "_quiet_cwd", tempfile.gettempdir):
                self.assertFalse(install.startcmd._runs_this_version(["x"]))

    def test_version_is_what_is_asked(self):
        seen = []
        with mock.patch.object(subprocess, "run", lambda argv, **k: seen.append(argv) or NS(stdout=b"", returncode=0)), \
                mock.patch.object(install.update, "_quiet_cwd", tempfile.gettempdir):
            install.startcmd._runs_this_version(["cmd.exe", "/d", "/c", "x.cmd"])
        self.assertEqual(seen, [["cmd.exe", "/d", "/c", "x.cmd", "--version"]])


class ProfileBlockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TempFolder()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "WindowsPowerShell", "Microsoft.PowerShell_profile.ps1")
        patcher = mock.patch.object(sys, "executable", PYTHON)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _write(self, data: bytes):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "wb") as f:
            f.write(data)

    def _bytes(self) -> bytes:
        with open(self.path, "rb") as f:
            return f.read()

    def test_a_new_profile_holds_the_function_and_nothing_else(self):
        install.startcmd._write_start_block(self.path)
        text = self._bytes().decode("ascii")
        lines = text.splitlines()
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith(install.startcmd._START_BLOCK_BEGIN))
        self.assertEqual(lines[1], f"function eustace {{ & '{PYTHON}' -P -m eustace @args }}")
        self.assertEqual(lines[2], install.startcmd._START_BLOCK_END)
        self.assertTrue(install.startcmd._has_start_block(self.path))

    def test_it_goes_after_what_is_there_and_what_is_there_is_untouched(self):
        mine = b"Set-Alias ll Get-ChildItem\r\nfunction eustace { python C:\\old\\cli.py @args }"
        self._write(mine)
        install.startcmd._write_start_block(self.path)
        data = self._bytes()
        self.assertTrue(data.startswith(mine + b"\r\n" + install.startcmd._START_BLOCK_BEGIN.encode()))
        self.assertGreater(data.index(b"-m eustace"), data.index(b"C:\\old\\cli.py"))  # defined later, so it wins

    def test_writing_again_replaces_the_block_instead_of_adding_a_second(self):
        self._write(b"$x = 1\r\n")
        install.startcmd._write_start_block(self.path)
        with mock.patch.object(sys, "executable", os.path.join(os.sep, "moved", "python.exe")):
            install.startcmd._write_start_block(self.path)
        text = self._bytes().decode("ascii")
        self.assertEqual(text.count(install.startcmd._START_BLOCK_BEGIN), 1)
        self.assertIn("moved", text)
        self.assertNotIn("envs", text)
        self.assertTrue(text.startswith("$x = 1\r\n"))

    def test_removing_restores_the_profile_byte_for_byte(self):
        for mine in (b"$x = 1\r\n", b"$x = 1\n# note\n", b"\xef\xbb\xbf$name = 'Ren\xc3\xa9'\r\n",
                     "$name = 'René'\r\n".encode("utf-16")):
            self._write(mine)
            install.startcmd._write_start_block(self.path)
            self.assertNotEqual(self._bytes(), mine)
            self.assertTrue(install.startcmd._remove_start_block(self.path))
            self.assertEqual(self._bytes(), mine)
            self.assertFalse(install.startcmd._remove_start_block(self.path))  # nothing of ours left

    def test_a_profile_that_was_only_ours_is_deleted(self):
        install.startcmd._write_start_block(self.path)
        self.assertTrue(install.startcmd._remove_start_block(self.path))
        self.assertFalse(os.path.exists(self.path))
        self.assertFalse(install.startcmd._remove_start_block(self.path))  # and no error for a profile that is not there

    def test_a_marked_file_keeps_its_encoding(self):
        self._write("$name = 'René'\r\n".encode("utf-16"))
        install.startcmd._write_start_block(self.path)
        self.assertIn("-m eustace", self._bytes().decode("utf-16"))
        self._write(b"\xef\xbb\xbf$x = 1\r\n")
        install.startcmd._write_start_block(self.path)
        self.assertTrue(self._bytes().startswith(b"\xef\xbb\xbf$x = 1\r\n"))

    def test_a_python_path_outside_ascii_is_written_so_both_powershells_read_it(self):
        with mock.patch.object(sys, "executable", os.path.join(os.sep, "Users", "René", "python.exe")):
            self._write(b"$x = 1\r\n")
            install.startcmd._write_start_block(self.path)
        data = self._bytes()
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        self.assertIn("René", data.decode("utf-8-sig"))

    def test_a_quote_in_the_python_path_cannot_end_the_string(self):
        with mock.patch.object(sys, "executable", os.path.join(os.sep, "Users", "O'Brien", "python.exe")):
            self.assertIn("O''Brien", install.startcmd._start_block())

    def test_a_begin_line_without_its_end_line_cuts_nothing(self):
        text = f"$a = 1\n{install.startcmd._START_BLOCK_BEGIN} half\nfunction keep-me {{ }}\n"
        self.assertEqual(install.startcmd._without_start_block(text), text)
        whole = f"$a = 1\n{install.startcmd._START_BLOCK_BEGIN}\nfunction eustace {{ }}\n{install.startcmd._START_BLOCK_END}\n$b = 2\n"
        self.assertEqual(install.startcmd._without_start_block(whole), "$a = 1\n$b = 2\n")
        self.assertEqual(install.startcmd._without_start_block(whole + whole), "$a = 1\n$b = 2\n$a = 1\n$b = 2\n")

    def test_an_unreadable_profile_has_no_block_and_is_not_removed_from(self):
        os.makedirs(self.path)  # a folder where the file should be
        self.assertFalse(install.startcmd._has_start_block(self.path))
        self.assertFalse(install.startcmd._remove_start_block(self.path))


class ShimTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TempFolder()
        self.addCleanup(self.tmp.cleanup)
        for patcher in (mock.patch.object(install.update, "_UPDATE_HOME", self.tmp.name),
                        mock.patch.object(sys, "executable", PYTHON)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_shim_runs_the_module_with_this_python_and_passes_every_argument(self):
        path = install.startcmd._write_shim()
        self.assertEqual(path, os.path.join(self.tmp.name, "bin", "eustace.cmd"))
        with open(path, "rb") as f:
            self.assertEqual(f.read(), b'@echo off\r\n"' + PYTHON.encode() + b'" -P -m eustace %*\r\n')

    def test_a_percent_sign_in_the_path_is_doubled(self):
        with mock.patch.object(sys, "executable", os.path.join(os.sep, "100%", "python.exe")):
            with open(install.startcmd._write_shim(), "rb") as f:
                self.assertIn(b"100%%", f.read())

    def test_no_shim_when_its_folder_cannot_be_made_or_the_path_cannot_be_spelled(self):
        with open(os.path.join(self.tmp.name, "bin"), "w") as f:
            f.write("a file where the folder should be")
        self.assertIsNone(install.startcmd._write_shim())
        os.remove(os.path.join(self.tmp.name, "bin"))
        if os.name != "nt":  # there the code page decides; here it is ASCII
            with mock.patch.object(sys, "executable", os.path.join(os.sep, "René", "python.exe")):
                self.assertIsNone(install.startcmd._write_shim())
                self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "bin", "eustace.cmd")))

    def test_removing_takes_the_file_the_folder_and_the_path_entry(self):
        install.startcmd._write_shim()
        with mock.patch.object(install.startcmd, "_user_path_set", return_value=True) as path_set:
            self.assertTrue(install.startcmd._remove_shim())
        path_set.assert_called_once_with(os.path.join(self.tmp.name, "bin"), "gone")
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "bin")))
        with mock.patch.object(install.startcmd, "_user_path_set", return_value=False):
            self.assertFalse(install.startcmd._remove_shim())  # nothing was there

    def test_left_for_later_the_file_stays_and_its_path_entry_goes(self):
        # an uninstall started through eustace.cmd: cmd.exe is still reading that file
        shim, later = install.startcmd._write_shim(), []
        with mock.patch.object(install.startcmd, "_user_path_set", return_value=True) as path_set:
            self.assertTrue(install.startcmd._remove_shim(later))
        self.assertEqual(later, [shim])
        self.assertTrue(os.path.isfile(shim))
        path_set.assert_called_once_with(os.path.join(self.tmp.name, "bin"), "gone")
        later = []
        os.remove(shim)
        with mock.patch.object(install.startcmd, "_user_path_set", return_value=False):
            self.assertFalse(install.startcmd._remove_shim(later))
        self.assertEqual(later, [])  # no file, nothing to leave for later

    def test_a_folder_holding_something_else_is_kept(self):
        install.startcmd._write_shim()
        other = os.path.join(self.tmp.name, "bin", "mine.txt")
        with open(other, "w") as f:
            f.write("x")
        with mock.patch.object(install.startcmd, "_user_path_set", return_value=False):
            install.startcmd._remove_shim()
        self.assertTrue(os.path.exists(other))


class _PC:
    """A model of the parts of a PC that decide what typing "eustace" does: the account's PATH, which programs
    are allowed to run, whether PowerShell loads the profile, and what the profile defines. eustace.exe is a
    tripwire: nothing may start it, whether the PC would let it run (exe_runs) or not, so both must end the same. PowerShell's own
    order is followed: an alias, then a function (the one defined last), then the PATH (folder by folder, and
    .exe before .cmd inside a folder)."""

    def __init__(self, home, exe_on_path=True, exe_runs=True, cmd_runs=True, profile_loads=True, profile=None,
                 alias=None, powershell_runs=True, shells=("Windows PowerShell",), path_error=None, stale_exe=None):
        self.home = home
        self.exe = os.path.join(home, "local-bin", "eustace.exe")
        self.shim_dir = os.path.join(home, ".eustace", "bin")
        self.path = [os.path.dirname(self.exe)] if exe_on_path else []
        if stale_exe:
            self.path.insert(0, os.path.dirname(stale_exe))
        self.stale_exe = stale_exe
        self.exe_runs, self.cmd_runs, self.profile_loads = exe_runs, cmd_runs, profile_loads
        self.alias, self.powershell_runs, self.path_error = alias, powershell_runs, path_error
        self.shells = [(name, name + ".exe", os.path.join(home, "Documents", name, "Microsoft.PowerShell_profile.ps1"))
                       for name in shells]
        if profile is not None:
            for _, _, path in self.shells:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", newline="") as f:
                    f.write(profile)
        self.probes = 0
        self.launched = []   # every start of an .exe that pip made; it has to stay empty
        self.path_seen = [list(self.path)]   # every state the PATH went through

    # --- what the code under test is given in place of the real machine ---
    def path_set(self, folder, where):
        if self.path_error:
            raise self.path_error
        before = list(self.path)
        others = [p for p in self.path if p != folder]
        self.path = (others if where == "gone" else [folder] + others if where == "front"
                     else self.path if folder in self.path else self.path + [folder])
        self.path_seen.append(list(self.path))
        return self.path != before

    def runs(self, argv):
        if argv[-1].endswith("eustace.cmd"):
            return self.cmd_runs and os.path.isfile(argv[-1])
        self.launched.append(argv)
        raise AssertionError(f"started {argv}: a starter program is never started, not even to see whether it runs")

    def probe(self, shell):
        self.probes += 1
        found = {"kind": "", "source": "", "file": "", "out": [], "error": "", "exit": "", "launcher": False, "works": False}
        if not self.powershell_runs:
            found["error"] = "OSError: PowerShell is blocked"
            return found
        profile = next(path for _, exe, path in self.shells if exe == shell)
        text = ""
        if self.profile_loads and os.path.isfile(profile):
            text = install.startcmd._read_profile(profile)[0]
        functions = [line for line in text.splitlines() if line.startswith("function eustace")]
        if self.alias:
            found.update(kind="Alias", source=self.alias, out=["not Eustace"])
        elif functions:
            body = functions[-1].split("{", 1)[1].rsplit("}", 1)[0].strip()
            ours = body == f"& '{PYTHON}' -P -m eustace @args"
            found.update(kind="Function", source=body, file=profile,
                         out=[OURS] if ours else ["Traceback (most recent call last):", '  File "cli.py", line 36',
                                                  "ModuleNotFoundError: No module named 'openai'", ""])
        else:
            for folder in self.path:
                if folder == os.path.dirname(self.exe):
                    found.update(kind="Application", source=self.exe, launcher=True)   # named, not started
                    break
                if self.stale_exe and folder == os.path.dirname(self.stale_exe):
                    found.update(kind="Application", source=self.stale_exe, launcher=True)
                    break
                shim = os.path.join(folder, "eustace.cmd")
                if os.path.isfile(shim):
                    found.update(kind="Application", source=shim)
                    if self.cmd_runs:
                        found["out"] = [OURS]
                    else:
                        found["error"] = "This program is blocked by group policy."
                    break
            else:
                found["kind"] = "none"
        found["works"] = OURS in found["out"]
        return found

    def types_eustace(self) -> bool:
        """Does typing eustace in a new window of the first PowerShell start this install now?"""
        return self.probe(self.shells[0][1])["works"]


class FixStartTests(unittest.TestCase):
    """The whole decision, on a model PC. Each test is a PC in some state; the end state is what counts."""

    @contextlib.contextmanager
    def _pc(self, **kwargs):
        with TempFolder() as home, contextlib.ExitStack() as stack:
            pc = _PC(home, **kwargs)
            settings = os.path.join(home, ".eustace")
            for name, value in (("_UPDATE_HOME", settings), ("_start_shells", lambda: list(pc.shells)),
                                ("_probe_start", pc.probe), ("_runs_this_version", pc.runs),
                                ("_user_path_set", pc.path_set), ("_exe_candidates", lambda: [pc.exe]),
                                ("_new_window_path", lambda: ";".join(pc.path))):
                stack.enter_context(mock.patch.object(owner(name), name, value))
            stack.enter_context(mock.patch.object(sys, "executable", PYTHON))
            pc.settings = settings

            def record():
                with open(os.path.join(settings, "start.json"), encoding="utf-8") as f:
                    return json.load(f)
            pc.record = record
            pc.profile = pc.shells[0][2] if pc.shells else ""
            yield pc

    def _text(self, path):
        with open(path, newline="") as f:
            return f.read()

    def test_an_exe_that_would_run_is_not_started_and_the_cmd_file_is_set_up_all_the_same(self):
        with self._pc() as pc:
            result = install.startcmd._fix_start()
            self.assertEqual((result["works"], result["changed"], result["kind"]), (True, True, "cmd"))
            self.assertEqual(pc.path, [pc.shim_dir, os.path.dirname(pc.exe)])
            self.assertFalse(os.path.exists(pc.profile))
            self.assertIn("Eustace does not use it", result["notes"][0])
            self.assertEqual(pc.launched, [])
            self.assertEqual(pc.record(), {"python": PYTHON, "version": core.base.VERSION, "kind": "cmd", "profiles": []})
            again = install.startcmd._fix_start()
            self.assertEqual((again["works"], again["changed"], again["kind"]), (True, False, "cmd"))
            self.assertEqual(pc.probes, 3)  # before, after, and one look the second time
            self.assertIn("Nothing needed changing", again["notes"][-1])
            self.assertNotIn("From now on", "\n".join(again["notes"]))

    def test_an_exe_that_is_not_on_the_path_is_left_off_it(self):
        with self._pc(exe_on_path=False) as pc:
            pc.path = ["C:\\other"]
            result = install.startcmd._fix_start()
            self.assertEqual((result["works"], result["changed"], result["kind"]), (True, True, "cmd"))
            self.assertEqual(pc.path, [pc.shim_dir, "C:\\other"])
            self.assertFalse(os.path.exists(pc.profile))
            self.assertIn("open a new PowerShell window and type  eustace", result["notes"][-1])
            self.assertEqual(pc.launched, [])

    def test_what_is_set_up_does_not_depend_on_whether_this_pc_would_run_the_exe(self):
        ends = []
        for exe_runs in (True, False):
            with self._pc(exe_runs=exe_runs) as pc:
                result = install.startcmd._fix_start()
                ends.append((result["works"], result["changed"], result["kind"], [n.replace(pc.home, "~") for n in result["notes"]]))
        self.assertEqual(ends[0], ends[1])

    def test_a_blocked_exe_is_passed_over_for_the_cmd_file_at_the_front_of_the_path(self):
        for on_path in (True, False):
            with self._pc(exe_runs=False, exe_on_path=on_path) as pc:
                result = install.startcmd._fix_start()
                self.assertEqual((result["works"], result["changed"], result["kind"]), (True, True, "cmd"), on_path)
                self.assertEqual(pc.path[0], pc.shim_dir)
                self.assertTrue(os.path.isfile(os.path.join(pc.shim_dir, "eustace.cmd")))
                self.assertFalse(os.path.exists(pc.profile))  # the profile is the last resort, not used here
                self.assertTrue(pc.types_eustace())
                if not on_path:  # a program that will not run is no reason to put its folder on the PATH
                    self.assertNotIn(os.path.dirname(pc.exe), pc.path)
                if on_path:
                    self.assertIn("Eustace does not use it", result["notes"][0])
                self.assertEqual(pc.launched, [])

    def test_when_cmd_files_are_blocked_too_a_profile_function_is_used_and_the_cmd_file_is_taken_back(self):
        with self._pc(exe_runs=False, cmd_runs=False) as pc:
            result = install.startcmd._fix_start()
            self.assertEqual((result["works"], result["changed"], result["kind"]), (True, True, "function"))
            self.assertFalse(os.path.exists(pc.shim_dir))
            # a .cmd file that fails its own test never reaches the PATH, not even for a moment
            self.assertFalse(any(pc.shim_dir in path for path in pc.path_seen))
            self.assertIn(f"& '{PYTHON}' -P -m eustace @args", self._text(pc.profile))
            self.assertEqual(pc.record()["profiles"], [pc.profile])
            self.assertTrue(pc.types_eustace())

    def test_a_cmd_file_that_runs_when_tested_but_not_from_powershell_is_taken_back_too(self):
        with self._pc(exe_runs=False) as pc:
            real = pc.probe

            def probe(shell):  # the direct test passes; PowerShell still will not start it
                found = real(shell)
                if found["source"].endswith("eustace.cmd"):
                    found.update(out=[], works=False, error="blocked by group policy")
                return found
            with mock.patch.object(install.startcmd, "_probe_start", probe):
                result = install.startcmd._fix_start()
            self.assertEqual(result["kind"], "function")
            self.assertFalse(os.path.exists(pc.shim_dir))
            self.assertNotIn(pc.shim_dir, pc.path)

    def test_when_nothing_works_nothing_is_left_behind_and_the_user_is_given_the_line_that_always_works(self):
        with self._pc(exe_runs=False, cmd_runs=False, profile_loads=False) as pc:
            path_before = list(pc.path)
            result = install.startcmd._fix_start()
            self.assertEqual((result["works"], result["changed"], result["kind"]), (False, False, "none"))
            self.assertEqual(pc.path, path_before)
            self.assertFalse(os.path.exists(pc.shim_dir))
            self.assertFalse(os.path.exists(pc.profile))
            self.assertEqual(pc.record()["profiles"], [])
            self.assertIn(f"& '{PYTHON}' -P -m eustace", result["notes"][-1])
            self.assertTrue(result["notes"][-1].startswith("[!!]"))
            log = self._text(os.path.join(pc.settings, "start.log"))
            self.assertIn("Eustace does not use it", log)
            self.assertIn(PYTHON, log)

    OLD = "function eustace { python C:\\old\\cli.py @args }\r\n"

    def test_a_function_of_the_users_own_is_named_and_never_overridden_without_a_yes(self):
        for ask in (None, lambda question: False):
            with self._pc(profile="$x = 1\r\n" + self.OLD) as pc:
                result = install.startcmd._fix_start(ask=ask)
                self.assertEqual((result["works"], result["changed"]), (False, False))
                self.assertEqual(self._text(pc.profile), "$x = 1\r\n" + self.OLD)
                said = "\n".join(result["notes"])
                self.assertIn(pc.profile, said)                       # where it is
                self.assertIn("python C:\\old\\cli.py @args", said)    # what it is
                self.assertIn("No module named 'openai'", said)        # what it does
                self.assertNotIn("Traceback", said)                    # the error, not the lines leading to it
                self.assertFalse(os.path.exists(pc.shim_dir))          # the PATH was never the problem
                if ask is None:
                    self.assertIn("--fix-start", said)

    def test_with_a_yes_ours_goes_after_theirs_and_theirs_is_kept(self):
        asked = []
        with self._pc(profile="$x = 1\r\n" + self.OLD) as pc:
            result = install.startcmd._fix_start(ask=lambda question: asked.append(question) or True)
            self.assertEqual((result["works"], result["changed"], result["kind"]), (True, True, "function"))
            text = self._text(pc.profile)
            self.assertTrue(text.startswith("$x = 1\r\n" + self.OLD))
            self.assertEqual(len(asked), 1)
            self.assertIn("python C:\\old\\cli.py @args", asked[0])
            self.assertIn(pc.profile, asked[0])
            self.assertTrue(pc.types_eustace())

    def test_our_own_function_pointing_at_a_python_that_moved_is_rewritten_without_asking(self):
        stale = (f"{install.startcmd._START_BLOCK_BEGIN} x\r\nfunction eustace {{ & 'C:\\gone\\python.exe' -P -m eustace @args }}\r\n"
                 f"{install.startcmd._START_BLOCK_END}\r\n")
        with self._pc(profile="$x = 1\r\n" + stale) as pc:
            result = install.startcmd._fix_start(ask=None)
            self.assertEqual((result["works"], result["kind"]), (True, "function"))
            text = self._text(pc.profile)
            self.assertNotIn("gone", text)
            self.assertEqual(text.count("function eustace"), 1)

    def test_an_alias_is_reported_and_nothing_is_changed(self):
        with self._pc(alias="C:\\old\\run.ps1") as pc, mock.patch.object(install.startcmd, "_write_start_block") as write:
            result = install.startcmd._fix_start(ask=lambda question: True)
            write.assert_not_called()  # a function never wins over an alias, so there is nothing to try
            self.assertIn("remove the alias", "\n".join(result["notes"]))
            self.assertEqual((result["works"], result["changed"]), (False, False))
            self.assertFalse(os.path.exists(pc.profile))
            self.assertFalse(os.path.exists(pc.shim_dir))
            self.assertIn("alias", "\n".join(result["notes"]))

    def test_when_powershell_cannot_be_asked_nothing_is_changed(self):
        with self._pc(powershell_runs=False, exe_on_path=False) as pc, mock.patch.object(install.startcmd, "_write_start_block") as write:
            result = install.startcmd._fix_start(ask=lambda question: True)
            write.assert_not_called()  # nothing is written that cannot be checked afterwards
            self.assertEqual(pc.path_seen, [[]])
            self.assertEqual((result["works"], result["changed"]), (False, False))
            self.assertEqual(pc.path, [])
            self.assertFalse(os.path.exists(pc.profile))
            self.assertIn("could not check", result["notes"][0])

    def test_a_path_that_cannot_be_changed_falls_through_to_the_profile(self):
        with self._pc(exe_runs=False, path_error=PermissionError("denied")) as pc, self.assertLogs("eustace", "WARNING"):
            result = install.startcmd._fix_start()
            self.assertEqual((result["works"], result["kind"]), (True, "function"))
            self.assertFalse(os.path.exists(os.path.join(pc.shim_dir, "eustace.cmd")))
        with self._pc(exe_on_path=False, path_error=PermissionError("denied")) as pc, self.assertLogs("eustace", "WARNING"):
            result = install.startcmd._fix_start()
            self.assertEqual((result["works"], result["kind"]), (True, "function"))

    def test_an_older_copy_earlier_on_the_path_loses_to_the_cmd_file(self):
        with TempFolder() as old:
            with self._pc(stale_exe=os.path.join(old, "eustace.exe")) as pc:
                result = install.startcmd._fix_start()
                self.assertIn("eustace.exe, a starter program", result["notes"][0])
                self.assertEqual((result["works"], result["kind"]), (True, "cmd"))
                self.assertEqual(pc.path[0], pc.shim_dir)

    def test_each_powershell_is_looked_at_and_the_first_decides_whether_it_works(self):
        with self._pc(shells=("Windows PowerShell", "PowerShell 7"), exe_runs=False, cmd_runs=False) as pc:
            result = install.startcmd._fix_start()
            self.assertTrue(result["works"])
            self.assertEqual(sorted(pc.record()["profiles"]), sorted(p for _, _, p in pc.shells))
        with self._pc(shells=("Windows PowerShell", "PowerShell 7")) as pc:
            os.makedirs(os.path.dirname(pc.shells[1][2]), exist_ok=True)
            with open(pc.shells[1][2], "w", newline="") as f:
                f.write(self.OLD)
            result = install.startcmd._fix_start(ask=None)
            self.assertEqual((result["works"], result["changed"]), (True, True))
            self.assertIn("PowerShell 7 is not set up", "\n".join(result["notes"]))
        with self._pc(shells=("Windows PowerShell", "PowerShell 7")) as pc:
            os.makedirs(os.path.dirname(pc.profile), exist_ok=True)
            with open(pc.profile, "w", newline="") as f:
                f.write(self.OLD)
            result = install.startcmd._fix_start(ask=None)  # the PowerShell every PC has is the one that does not work
            self.assertEqual((result["works"], result["kind"]), (False, "none"))

    def test_no_powershell_at_all_is_said_plainly(self):
        with self._pc(shells=()) as pc:
            result = install.startcmd._fix_start()
            self.assertFalse(result["works"])
            self.assertIn("No PowerShell was found", "\n".join(result["notes"]))

    def test_running_it_twice_changes_nothing_the_second_time(self):
        for kwargs in ({"exe_runs": False}, {"exe_runs": False, "cmd_runs": False}, {"exe_on_path": False}):
            with self._pc(**kwargs) as pc:
                first = install.startcmd._fix_start()
                path, profile = list(pc.path), os.path.exists(pc.profile) and self._text(pc.profile)
                second = install.startcmd._fix_start()
                self.assertEqual((second["works"], second["changed"], second["kind"]), (True, False, first["kind"]))
                self.assertEqual(pc.path, path)
                self.assertEqual(os.path.exists(pc.profile) and self._text(pc.profile), profile)
                self.assertEqual(pc.record()["profiles"], [pc.profile] if profile else [])

    def test_uninstall_takes_every_way_away_again(self):
        mine = "$x = 1\r\n"
        for kwargs in ({"exe_runs": False}, {"exe_runs": False, "cmd_runs": False, "profile": mine}):
            with self._pc(**kwargs) as pc:
                install.startcmd._fix_start()
                self.assertTrue(pc.types_eustace())
                removed = install.startcmd._remove_start_command()
                self.assertEqual(len(removed), 1)
                self.assertFalse(os.path.exists(pc.shim_dir))
                self.assertNotIn(pc.shim_dir, pc.path)
                self.assertFalse(os.path.exists(os.path.join(pc.settings, "start.json")))
                if "profile" in kwargs:
                    self.assertEqual(self._text(pc.profile), mine)
                self.assertFalse(pc.types_eustace())
                self.assertEqual(install.startcmd._remove_start_command(), [])  # and nothing to remove a second time

    def test_uninstall_finds_the_profile_lines_without_the_record_of_them(self):
        with self._pc(exe_runs=False, cmd_runs=False, profile="$x = 1\r\n") as pc:
            install.startcmd._fix_start()
            os.remove(os.path.join(pc.settings, "start.json"))
            self.assertEqual(len(install.startcmd._remove_start_command()), 1)
            self.assertEqual(self._text(pc.profile), "$x = 1\r\n")


class FirstStartTests(unittest.TestCase):
    """main() runs the check once per install, however Eustace was started."""

    @contextlib.contextmanager
    def _start(self, by_exe=False, installed=True, windows=True, record=None, result=None, error=None, enter=""):
        with TempFolder() as home, contextlib.ExitStack() as stack:
            if record is not None:
                with open(os.path.join(home, "start.json"), "w", encoding="utf-8") as f:
                    json.dump(record, f)
            calls, waits = [], []

            def fix(ask=None):
                calls.append(ask)
                if error:
                    raise error
                return result or {"works": True, "changed": False, "kind": "cmd", "notes": ["[ok] fine"]}

            def fake_input(prompt=""):
                waits.append(prompt)
                if isinstance(enter, Exception):
                    raise enter
                return enter
            for name, value in (("_UPDATE_HOME", home), ("_STARTED_BY_EXE", by_exe), ("_is_installed", lambda: installed),
                                ("_on_windows", lambda: windows), ("_fix_start", fix)):
                stack.enter_context(mock.patch.object(owner(name), name, value))
            stack.enter_context(mock.patch.object(sys, "executable", PYTHON))
            stack.enter_context(mock.patch("builtins.input", fake_input))
            out = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            yield NS(home=home, calls=calls, waits=waits, out=out)

    def test_the_real_check_is_what_the_harness_switched_off(self):
        self.assertEqual(install.startcmd._check_start_command.__name__, "_check_start_command")

    def test_a_source_folder_or_another_system_checks_nothing(self):
        for kwargs in ({"installed": False}, {"windows": False}):
            with self._start(**kwargs) as s:
                install.startcmd._check_start_command()
                self.assertEqual((s.calls, s.waits, s.out.getvalue()), ([], [], ""), kwargs)

    def test_a_start_through_the_exe_is_checked_like_any_other_so_the_typed_word_stops_resting_on_it(self):
        with self._start(by_exe=True) as s:
            install.startcmd._check_start_command()
            self.assertEqual(len(s.calls), 1)
        # an install from before 3.10.0 whose typed word was left on eustace.exe is moved off it at its next start
        with self._start(by_exe=True, record={"python": PYTHON, "kind": "exe", "checked": "2026-12-01"}) as s:
            install.startcmd._check_start_command()
            self.assertEqual(len(s.calls), 1)

    def test_a_python_already_checked_is_not_checked_again_and_another_python_is(self):
        with self._start(record={"python": PYTHON, "kind": "none", "version": core.base.VERSION}) as s:
            install.startcmd._check_start_command()
            self.assertEqual(s.calls, [])
        with self._start(record={"python": PYTHON + ".old", "kind": "cmd"}) as s:
            install.startcmd._check_start_command()
            self.assertEqual(len(s.calls), 1)

    def test_a_command_that_already_works_starts_eustace_without_a_pause(self):
        with self._start() as s:
            install.startcmd._check_start_command()
            self.assertEqual(len(s.calls), 1)
            self.assertEqual(s.waits, [])
            self.assertNotIn("fine", s.out.getvalue())

    def test_what_was_set_up_is_shown_and_eustace_starts_without_waiting_for_enter(self):
        # Cole's locked test PC, 2027-01-02: the installer said "Starting Eustace..." and then sat at a prompt
        notes = ["[..] eustace.exe does not run on this PC.", "[ok] Made eustace.cmd", "[ok] From now on: type eustace"]
        for enter in ("", EOFError()):
            with self._start(result={"works": True, "changed": True, "kind": "cmd", "notes": notes}, enter=enter) as s:
                install.startcmd._check_start_command()
                shown = s.out.getvalue()
                self.assertIn("From now on", shown)
                self.assertNotIn("does not run", shown)  # when it ends well, the detours are not the user's concern
                self.assertEqual(s.waits, [])

    def test_a_start_from_the_icon_or_the_installer_checks_in_the_background_and_says_and_waits_for_nothing(self):
        for result in ({"works": True, "changed": True, "kind": "cmd", "notes": ["[ok] Made eustace.cmd", "[ok] From now on: type eustace"]},
                       {"works": False, "changed": False, "kind": "none", "notes": ["[!!] no way worked"]}):
            with self._start(result=result) as s, mock.patch.object(sys, "argv", ["cli", "--window"]):
                install.startcmd._check_start_command()
                install.startcmd._BACKGROUND_CHECK["thread"].join(10)
                self.assertEqual(s.calls, [None])   # checked, with nobody asked
                self.assertEqual((s.waits, s.out.getvalue()), ([], ""))

    def test_a_background_check_that_breaks_is_logged_and_not_repeated_every_time(self):
        with self._start(error=RuntimeError("boom")) as s, mock.patch.object(sys, "argv", ["cli", "--window"]), \
                self.assertLogs("eustace", "WARNING"):
            install.startcmd._check_start_command()
            install.startcmd._BACKGROUND_CHECK["thread"].join(10)
            self.assertEqual((s.waits, s.out.getvalue()), ([], ""))
            with open(os.path.join(s.home, "start.json"), encoding="utf-8") as f:
                self.assertEqual(json.load(f)["kind"], "none")

    def test_a_typed_start_that_could_not_set_the_word_up_says_so_plainly_and_names_the_icon(self):
        notes = ["[..] eustace.exe does not run on this PC.", "[!!] This line always does: & python -m eustace"]
        with self._start(result={"works": False, "changed": False, "kind": "none", "notes": notes}) as s:
            install.startcmd._check_start_command()
            shown = s.out.getvalue()
            self.assertIn('The "eustace" command could not be set up on this PC. Eustace is installed and works.', shown)
            self.assertIn("Open it from the Eustace shortcut on your desktop or in the Start menu.", shown)
            self.assertIn("start.log", shown)
            self.assertNotIn("does not run", shown)   # what each PowerShell said is in the log, not on the first screen
            self.assertNotIn("[!!]", shown)           # Eustace is about to start: this is not a failed install
            self.assertEqual(s.waits, [])

    def test_a_word_that_could_not_be_set_up_is_tried_again_after_an_update_and_not_before(self):
        with self._start(record={"python": PYTHON, "kind": "none", "version": core.base.VERSION}) as s:
            install.startcmd._check_start_command()
            self.assertEqual(s.calls, [])
        with self._start(record={"python": PYTHON, "kind": "none", "version": "1.0.0"}) as s:
            install.startcmd._check_start_command()
            self.assertEqual(len(s.calls), 1)
        with self._start(record={"python": PYTHON, "kind": "cmd", "version": "1.0.0"}) as s, \
                mock.patch.object(install.startcmd, "_start_went_bad", lambda record: False):
            install.startcmd._check_start_command()
            self.assertEqual(s.calls, [])   # a way that works is not checked again because the version changed

    def test_a_check_that_breaks_never_stops_the_start_and_is_not_repeated_every_time(self):
        with self._start(error=RuntimeError("boom")) as s, self.assertLogs("eustace", "WARNING"):
            install.startcmd._check_start_command()  # no exception
            self.assertEqual(s.waits, [])
            with open(os.path.join(s.home, "start.json"), encoding="utf-8") as f:
                self.assertEqual(json.load(f)["python"], PYTHON)

    def test_main_runs_the_check_before_the_screen_starts(self):
        order = []
        names = ("_setup_logging", "_check_start_command", "_adopt_window_title", "_ensure_star_font", "_adopt_star_font",
                 "_refresh_star", "_init_client", "start_api_key_check", "_session")
        with contextlib.ExitStack() as stack:
            for name in names:
                stack.enter_context(mock.patch.object(owner(name), name, lambda name=name: order.append(name)))
            stack.enter_context(mock.patch.object(ui.widgets, "_ui_enabled", lambda: False))
            cli.main()
        self.assertEqual(order[:4], ["_setup_logging", "_check_start_command", "_adopt_window_title", "_ensure_star_font"])
        self.assertEqual(order[-1], "_session")


class StartedByTests(unittest.TestCase):
    def test_the_exe_is_told_from_a_module_start(self):
        for argv0, by_exe in (("C:\\Users\\me\\.local\\bin\\eustace.exe", True), ("C:\\x\\Scripts\\EUSTACE.EXE", True),
                              ("C:\\x\\Scripts\\eustace", True),  # pip's launcher drops the .exe
                              ("C:\\x\\Lib\\site-packages\\eustace.py", False),
                              ("C:\\x\\Lib\\site-packages\\cli.py", False), ("-c", False), ("", False)):
            with mock.patch.object(os, "path", ntpath):
                self.assertEqual(install.startcmd._started_by_exe(argv0), by_exe, argv0)


class IsInstalledTests(unittest.TestCase):
    """An install is told from a folder of source code by pip's own record of the files it installed."""

    def _dist(self, cli_path, record):
        return NS(locate_file=lambda name: cli_path, read_text=lambda name: record if name == "RECORD" else None)

    def _installed(self, dists):
        import importlib.metadata

        def distribution(name):
            if name not in dists:
                raise importlib.metadata.PackageNotFoundError(name)
            return dists[name]
        with mock.patch.object(importlib.metadata, "distribution", distribution):
            return install.startcmd._is_installed()

    def test_pips_record_of_this_very_file_is_an_install(self):
        self.assertTrue(self._installed({"eustace": self._dist(cli.__file__, "cli.py,sha256=x,1\n")}))

    def test_a_build_leftover_beside_the_source_is_not(self):
        # "pip install ." and "python -m build" leave eustace.egg-info in the folder; it names cli.py there
        for record in (None, ""):
            self.assertFalse(self._installed({"eustace": self._dist(cli.__file__, record)}))

    def test_an_install_somewhere_else_or_none_at_all_is_not(self):
        other = os.path.join(os.path.dirname(cli.__file__), "site-packages", "cli.py")
        self.assertFalse(self._installed({"eustace": self._dist(other, "cli.py,sha256=x,1\n")}))
        self.assertFalse(self._installed({}))


class FixStartCommandTests(unittest.TestCase):
    def _run(self, works=True, installed=True, windows=True):
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(install.startcmd, "_is_installed", lambda: installed))
            stack.enter_context(mock.patch.object(install.startcmd, "_on_windows", lambda: windows))
            fix = stack.enter_context(mock.patch.object(
                install.startcmd, "_fix_start", return_value={"works": works, "changed": False, "kind": "cmd", "notes": ["[ok] the note"]}))
            out = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            code = install.startcmd._fix_start_command()
        return code, out.getvalue(), fix

    def test_the_exit_code_says_whether_typing_eustace_works(self):
        self.assertEqual(self._run(works=True)[0], 0)
        code, out, _ = self._run(works=False)
        self.assertEqual(code, 1)
        self.assertIn("the note", out)

    def test_a_source_folder_or_another_system_has_nothing_to_set_up(self):
        for kwargs in ({"installed": False}, {"windows": False}):
            code, out, fix = self._run(**kwargs)
            self.assertEqual(code, 1)
            fix.assert_not_called()
            self.assertTrue(out.strip())


class ExeCandidateTests(unittest.TestCase):
    def test_a_pipx_install_offers_only_pipxs_folder_of_commands(self):
        with TempFolder() as tmp:
            prefix, bin_dir = os.path.join(tmp, "venvs", "eustace"), os.path.join(tmp, "bin")
            os.makedirs(os.path.join(prefix, "Scripts"))
            os.makedirs(bin_dir)
            for path in (os.path.join(prefix, "pipx_metadata.json"), os.path.join(prefix, "Scripts", "eustace.exe"),
                         os.path.join(bin_dir, "eustace.exe")):
                open(path, "w").close()
            with mock.patch.object(sys, "prefix", prefix), mock.patch.dict(os.environ, {"PIPX_BIN_DIR": bin_dir}):
                self.assertEqual(install.startcmd._exe_candidates(), [os.path.join(bin_dir, "eustace.exe")])
            os.remove(os.path.join(bin_dir, "eustace.exe"))
            with mock.patch.object(sys, "prefix", prefix), mock.patch.dict(os.environ, {"PIPX_BIN_DIR": bin_dir}):
                self.assertEqual(install.startcmd._exe_candidates(), [])

    def test_without_pipxs_own_setting_its_usual_folder_is_the_one(self):
        with TempFolder() as tmp:
            prefix, bin_dir = os.path.join(tmp, "pipx", "venvs", "eustace"), os.path.join(tmp, ".local", "bin")
            os.makedirs(prefix)
            os.makedirs(bin_dir)
            open(os.path.join(prefix, "pipx_metadata.json"), "w").close()
            open(os.path.join(bin_dir, "eustace.exe"), "w").close()
            env = {k: v for k, v in os.environ.items() if k != "PIPX_BIN_DIR"}
            with mock.patch.object(sys, "prefix", prefix), mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(os.path, "expanduser", lambda p: p.replace("~", tmp)):
                self.assertEqual(install.startcmd._exe_candidates(), [os.path.join(bin_dir, "eustace.exe")])

    def test_another_environments_scripts_folder_is_never_offered(self):
        # on the PATH it would put that environment's python.exe and pip.exe in front of the user's own
        import sysconfig
        with TempFolder() as prefix:
            scripts = os.path.join(prefix, "Scripts")
            os.makedirs(scripts)
            open(os.path.join(scripts, "eustace.exe"), "w").close()
            with mock.patch.object(sys, "prefix", prefix), mock.patch.object(sys, "base_prefix", prefix + "-base"), \
                    mock.patch.object(sysconfig, "get_path", lambda name, scheme=None: scripts):
                self.assertEqual(install.startcmd._exe_candidates(), [])

    def test_a_plain_python_offers_its_scripts_folders_that_hold_the_exe(self):
        import sysconfig
        with TempFolder() as tmp:
            user, main = os.path.join(tmp, "user"), os.path.join(tmp, "main")
            os.makedirs(user)
            os.makedirs(main)
            open(os.path.join(user, "eustace.exe"), "w").close()
            paths = {"nt_user": user, None: main}
            with mock.patch.object(sysconfig, "get_path", lambda name, scheme=None: paths[scheme]), \
                    mock.patch.object(sys, "prefix", tmp), mock.patch.object(sys, "base_prefix", tmp):
                self.assertEqual(install.startcmd._exe_candidates(), [os.path.join(user, "eustace.exe")])


class UserInstallTests(unittest.TestCase):
    """pip install --user: no environment of its own, so data files and updates go somewhere else."""

    def test_data_files_are_looked_for_where_pip_put_them(self):
        import site
        here = os.path.dirname(os.path.realpath(cli.__file__))
        with mock.patch.object(site, "getusersitepackages", lambda: here), \
                mock.patch.object(site, "getuserbase", lambda: os.path.join(os.sep, "appdata", "Python")):
            self.assertTrue(install.update._in_user_site())
            self.assertEqual(install.update._share_root(), os.path.join(os.sep, "appdata", "Python", "share", "eustace"))
        with mock.patch.object(site, "getusersitepackages", lambda: os.path.join(here, "elsewhere")):
            self.assertFalse(install.update._in_user_site())
            self.assertEqual(install.update._share_root(), os.path.join(sys.prefix, "share", "eustace"))

    def test_python_refusing_to_name_a_user_folder_is_not_a_user_install(self):
        import site

        def refuse():
            raise RuntimeError("no user site")
        with mock.patch.object(site, "getusersitepackages", refuse):
            self.assertFalse(install.update._in_user_site())

    def test_the_font_and_the_starter_skills_come_from_the_same_folder_as_the_persona(self):
        share = os.path.dirname(install.font.SHIPPED_FONT_PATH)
        self.assertEqual(share, install.update._share_root())
        self.assertEqual(agent.skills.BUILTIN_SKILLS_DIRS[0], os.path.join(share, "skills"))

    def _update_window_argv(self, user):
        with TempFolder() as home, mock.patch.object(subprocess, "Popen") as popen, \
                mock.patch.object(install.update, "_UPDATE_HOME", home), mock.patch.object(install.update, "_in_user_site", lambda: user), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(install.update._start_update_window("eustace==9.9.9"), 0)
        return popen.call_args[0][0]

    def test_an_update_of_a_user_install_is_told_so(self):
        self.assertEqual(self._update_window_argv(True)[-1], "user")
        self.assertNotIn("user", self._update_window_argv(False))

    def _helper_calls(self, extra):
        calls = []
        # the release already installed, asked for again: the one kind of release that takes both pip steps
        argv = ["-c", "0", "eustace==1.0.0", "1.0.0", "hash"] + extra
        cwd = os.getcwd()
        with TempFolder() as tmp, contextlib.ExitStack() as stack:
            os.chdir(tmp)
            try:
                stack.enter_context(mock.patch.object(sys, "argv", argv))
                stack.enter_context(mock.patch.object(subprocess, "call", lambda a: calls.append(a) or 0))
                stack.enter_context(mock.patch("time.sleep", lambda s: None))
                stack.enter_context(mock.patch("builtins.input", mock.Mock(side_effect=EOFError)))   # the window is closed
                stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                with self.assertRaises(SystemExit):
                    exec(compile(install.update._UPDATE_HELPER, "<update helper>", "exec"), {"__name__": "__main__"})
            finally:
                os.chdir(cwd)
        return calls

    def test_both_pip_steps_of_a_user_install_say_user_and_no_other_install_does(self):
        calls = self._helper_calls(["user"])
        self.assertTrue(all("--user" in c for c in calls[:2]))
        self.assertNotIn("--user", calls[2])  # the new version's own report
        self.assertTrue(all("--user" not in c for c in self._helper_calls([])))
        self.assertTrue(all("--user" not in c for c in self._helper_calls(["something-else"])))


class PackagingTests(unittest.TestCase):
    def test_the_package_ships_cli_and_the_eustace_package_beside_it(self):
        with open(os.path.join(REPO, "pyproject.toml"), encoding="utf-8") as f:
            packaging = f.read()
        self.assertIn('py-modules = ["cli"]', packaging)
        self.assertIn('include = ["eustace", "eustace.*"]', packaging)

    def _import_eustace(self, cwd, first, safe_path=False):
        """Runs eustace/__main__.py as "python -m eustace" would import it, with the given folder as the one Python
        was started in and `first` at the head of the module path. Returns (what it imported as main, the path left)."""
        entry = os.path.join(REPO, "eustace", "__main__.py")
        with open(entry, encoding="utf-8") as f:
            source = f.read()
        scope = {"__name__": "eustace.__main__", "__file__": entry}  # imported, not run
        saved_path, saved_cwd = list(sys.path), os.getcwd()
        os.chdir(cwd)
        try:
            sys.path.insert(0, first)
            with mock.patch.object(sys, "flags", NS(safe_path=safe_path)):
                exec(compile(source, entry, "exec"), scope)
            return scope["main"], list(sys.path)
        finally:
            os.chdir(saved_cwd)
            sys.path[:] = saved_path

    def test_python_dash_m_eustace_is_the_same_main(self):
        with TempFolder() as work:
            main, _ = self._import_eustace(work, work)
        self.assertIs(main, cli.main)

    def test_the_folder_eustace_is_started_in_is_taken_off_the_module_path(self):
        # a cli.py, openai.py or json.py lying in the user's working folder must never be imported
        with TempFolder() as work:
            work = os.path.realpath(work)
            for first in (work, ""):
                _, path = self._import_eustace(work, first)
                self.assertNotIn(work, path)
                self.assertNotIn("", path)

    def test_a_path_python_already_kept_safe_and_a_checkouts_own_folder_are_left_alone(self):
        with TempFolder() as work:
            work = os.path.realpath(work)
            _, path = self._import_eustace(work, work, safe_path=True)        # -P: Python prepended nothing
            self.assertEqual(path[0], work)
            _, path = self._import_eustace(work, os.path.join(work, "lib"))   # not the working folder
            self.assertEqual(path[0], os.path.join(work, "lib"))
        before = sys.path.count(REPO)
        _, path = self._import_eustace(REPO, REPO)                            # a checkout run where it lies
        self.assertEqual(path.count(REPO), before + 1)

    def test_a_planted_cli_in_the_working_folder_is_not_what_runs(self):
        if os.name != "nt":
            self.skipTest("cli.py imports Windows-only modules")
        with TempFolder() as work:
            for name in ("cli.py", "rich.py", "openai.py"):
                with open(os.path.join(work, name), "w") as f:
                    f.write("print('PLANTED'); raise SystemExit(7)\n")
            env = dict(os.environ, PYTHONPATH=REPO)  # stands in for the install: the eustace package is found there
            for flags in ([], ["-P"]):
                done = subprocess.run([sys.executable] + flags + ["-m", "eustace", "--version"], cwd=work, env=env,
                                      capture_output=True, text=True, timeout=120)
                self.assertEqual((done.returncode, done.stdout.strip()), (0, OURS), done.stderr)

    def test_every_command_eustace_sets_up_passes_dash_p(self):
        with mock.patch.object(sys, "executable", PYTHON), TempFolder() as home, \
                mock.patch.object(install.update, "_UPDATE_HOME", home):
            self.assertTrue(install.startcmd._start_command_line().endswith(" -P -m eustace"))
            self.assertIn(" -P -m eustace @args", install.startcmd._start_block())
            with open(install.startcmd._write_shim(), "rb") as f:
                self.assertIn(b" -P -m eustace %*", f.read())

    def test_python_dash_m_eustace_handles_flags_like_the_exe(self):
        if os.name != "nt":
            self.skipTest("cli.py imports Windows-only modules")
        done = subprocess.run([sys.executable, "-m", "eustace", "--version"], cwd=REPO, capture_output=True, text=True, timeout=120)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, OURS))
        done = subprocess.run([sys.executable, "-m", "eustace", "--help"], cwd=REPO, capture_output=True, text=True, timeout=120)
        self.assertIn("--fix-start", done.stdout)
        self.assertIn("python -m eustace", done.stdout)

    def test_fix_start_from_a_source_folder_changes_nothing(self):
        if os.name != "nt":
            self.skipTest("cli.py imports Windows-only modules")
        done = subprocess.run([sys.executable, "-m", "eustace", "--fix-start"], cwd=REPO, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 1)
        self.assertIn("not an install", done.stdout)

    def test_the_install_block_starts_eustace_through_python_and_never_through_the_exe(self):
        with open(os.path.join(REPO, "install-block.ps1"), encoding="utf-8") as f:
            script = f.read()
        self.assertNotIn("eustace.exe", script)
        self.assertTrue(script.rstrip().endswith("& $run -P -m eustace\n}"))  # the first start sets the typed command up
        self.assertTrue(script.isascii())  # Windows PowerShell reads pasted text with no mark in the ANSI code page


class UninstallRemovesStartTests(unittest.TestCase):
    def _uninstall(self, removal):
        with TempFolder() as home, contextlib.ExitStack() as stack:
            for name, value in (("_UPDATE_HOME", home), ("_remove_star_font", lambda: 0),
                                ("_installed_font_files", lambda: []), ("_on_windows", lambda: True),
                                ("_is_installed", lambda: True), ("_remove_start_command", removal), ("_uninstall_command", lambda: (["py", "-m", "x"], "hint"))):
                stack.enter_context(mock.patch.object(owner(name), name, value))
            popen = stack.enter_context(mock.patch.object(subprocess, "Popen"))
            out = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            code = install.uninstall._uninstall(["--uninstall", "--yes"])
        return code, out.getvalue(), popen

    def test_uninstall_removes_the_start_command_and_says_so(self):
        code, out, popen = self._uninstall(lambda later: ["[ok] Removed the function"])
        self.assertEqual(code, 0)
        self.assertIn("[ok] Removed the function\n", out)
        popen.assert_called_once()
        self.assertEqual(popen.call_args[0][0][-1], "hint")  # nothing left for the uninstall window to delete

    def test_the_cmd_file_is_left_for_the_uninstall_window_to_delete(self):
        def removal(later):
            later.append("C:\\Users\\me\\.eustace\\bin\\eustace.cmd")
            return ["[ok] Removed eustace.cmd"]
        _, _, popen = self._uninstall(removal)
        self.assertEqual(popen.call_args[0][0][-2:], ["hint", "C:\\Users\\me\\.eustace\\bin\\eustace.cmd"])

    def test_the_uninstall_window_deletes_what_it_was_left_and_the_folder_when_empty(self):
        with TempFolder() as tmp, contextlib.ExitStack() as stack:
            keep, gone = os.path.join(tmp, "keep"), os.path.join(tmp, "gone")
            os.makedirs(keep)
            os.makedirs(gone)
            files = [os.path.join(gone, "eustace.cmd"), os.path.join(keep, "eustace.cmd"), os.path.join(tmp, "missing.cmd")]
            for path in files[:2] + [os.path.join(keep, "mine.txt")]:
                open(path, "w").close()
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                stack.enter_context(mock.patch.object(sys, "argv", ["-c", "0", json.dumps(["x"]), "", "hint"] + files))
                stack.enter_context(mock.patch.object(subprocess, "call", lambda argv: 0))
                stack.enter_context(mock.patch("time.sleep", lambda s: None))
                stack.enter_context(mock.patch("builtins.input", lambda *a: ""))
                stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                with self.assertRaises(SystemExit) as done:
                    exec(compile(install.uninstall._UNINSTALL_HELPER, "<uninstall helper>", "exec"), {"__name__": "__main__"})
            finally:
                os.chdir(cwd)
            self.assertEqual(done.exception.code, 0)
            self.assertFalse(os.path.exists(gone))
            self.assertEqual(os.listdir(keep), ["mine.txt"])

    def test_a_failure_there_does_not_stop_the_uninstall(self):
        def broken(later):
            raise OSError("profile is read-only")
        code, out, popen = self._uninstall(broken)
        self.assertEqual(code, 0)
        self.assertIn("profile is read-only", out)
        popen.assert_called_once()

    def test_answering_no_removes_nothing(self):
        called = []
        with mock.patch.object(install.startcmd, "_remove_start_command", lambda later=None: called.append(1) or []), \
                mock.patch.object(install.startcmd, "_is_installed", lambda: True), \
                mock.patch("builtins.input", lambda *a: "n"), contextlib.redirect_stdout(io.StringIO()):
            install.uninstall._uninstall(["--uninstall"])
        self.assertEqual(called, [])


if __name__ == "__main__":
    unittest.main()


class TempFolderTests(unittest.TestCase):
    def test_a_folder_held_for_a_moment_is_removed_on_a_later_try_and_one_held_for_good_is_an_error(self):
        real, tries = tempfile.TemporaryDirectory.cleanup, []

        def held_twice(folder):
            tries.append(1)
            if len(tries) < 3:
                raise OSError(145, "The directory is not empty")
            real(folder)
        with mock.patch.object(tempfile.TemporaryDirectory, "cleanup", held_twice), mock.patch("time.sleep", lambda s: None), \
                mock.patch.object(sys, "__stderr__", io.StringIO()) as said:
            with TempFolder() as folder:
                open(os.path.join(folder, "start.json"), "w").close()
        self.assertFalse(os.path.exists(folder))
        self.assertEqual(len(tries), 3)
        self.assertIn("in it: ['start.json']", said.getvalue())   # what held it is named in the test log
        self.assertIn("MainThread", said.getvalue())

        def held_for_good(folder):
            raise OSError(145, "The directory is not empty")
        clock = iter(range(0, 1000, 2))
        with mock.patch.object(tempfile.TemporaryDirectory, "cleanup", held_for_good), mock.patch("time.sleep", lambda s: None), \
                mock.patch("time.monotonic", lambda: next(clock)), mock.patch.object(sys, "__stderr__", io.StringIO()):
            kept = TempFolder()
            with self.assertRaises(OSError):
                kept.cleanup()
        real(kept)
