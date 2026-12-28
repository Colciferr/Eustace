"""eustace --fix: the check of an install, the ways to reach it when "eustace" does nothing, the report, and the
typed command and the update finding another way by themselves."""
import ast
import codecs
import contextlib
import io
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from types import SimpleNamespace as NS
from unittest import mock

from _harness import REPO, owner, program_source
from eustace import core, install

PYTHON = "C:\\envs\\eustace\\Scripts\\python.exe"
if os.name != "nt":   # .cmd files are written in the console's code page, an encoding only Windows has by that name
    codecs.register(lambda name: codecs.lookup("cp437") if name == "oem" else None)


@contextlib.contextmanager
def _home(**replaced):
    """A settings folder of its own, an install on Windows, and whatever else the test replaces by name."""
    with tempfile.TemporaryDirectory() as home, contextlib.ExitStack() as stack:
        names = {"_UPDATE_HOME": home, "_on_windows": lambda: True, "_is_installed": lambda: True, **replaced}
        for name, value in names.items():
            stack.enter_context(mock.patch.object(owner(name), name, value))
        stack.enter_context(mock.patch.object(sys, "executable", PYTHON))
        yield home


class RescueFileTests(unittest.TestCase):
    """~\\.eustace\\fix.cmd: the way to the check that needs neither the PATH nor eustace.exe."""

    def test_it_runs_the_check_through_this_installs_python_by_its_full_path(self):
        with _home() as home:
            self.assertTrue(install.doctor._ensure_rescue())
            with open(os.path.join(home, "fix.cmd"), newline="") as f:
                text = f.read()
        self.assertIn(f'"{PYTHON}" -P -m eustace --fix %*\r\n', text)
        self.assertTrue(text.startswith("@echo off\r\n"))
        self.assertNotIn("eustace.exe", text)
        self.assertEqual(install.doctor._rescue_words(), "~\\.eustace\\fix")   # what a person is told to type

    def test_a_python_that_is_gone_is_said_in_one_plain_line_instead_of_an_error(self):
        with _home():
            text = install.doctor._rescue_bytes().decode("ascii")
        lines = text.split("\r\n")
        self.assertEqual(lines[1], f'if not exist "{PYTHON}" goto gone')
        self.assertLess(lines.index("goto :eof"), lines.index(":gone"))
        self.assertIn("Install Eustace again", text)

    def test_a_percent_sign_in_the_path_is_doubled(self):
        with _home(), mock.patch.object(sys, "executable", "C:\\100%\\python.exe"):
            self.assertIn(b'"C:\\100%%\\python.exe" -P', install.doctor._rescue_bytes())

    def test_a_current_file_is_not_written_again_and_a_stale_one_is_replaced(self):
        with _home() as home:
            path = os.path.join(home, "fix.cmd")
            install.doctor._ensure_rescue()
            os.utime(path, (1, 1))
            install.doctor._ensure_rescue()
            self.assertEqual(os.path.getmtime(path), 1)
            with mock.patch.object(sys, "executable", PYTHON + ".moved"):
                install.doctor._ensure_rescue()
                with open(path, "rb") as f:
                    self.assertIn(b"python.exe.moved", f.read())

    def test_a_source_folder_or_another_system_gets_none(self):
        for replaced in ({"_is_installed": lambda: False}, {"_on_windows": lambda: False}):
            with _home(**replaced) as home:
                self.assertFalse(install.doctor._ensure_rescue())
                self.assertEqual(os.listdir(home), [])

    def test_a_folder_that_cannot_be_written_never_stops_a_start(self):
        with _home() as home, self.assertLogs("eustace", "WARNING"):
            with mock.patch.object(install.update, "_UPDATE_HOME", os.path.join(home, "a file")):
                open(os.path.join(home, "a file"), "w").close()
                self.assertFalse(install.doctor._ensure_rescue())

    def test_uninstall_takes_it_away(self):
        with _home() as home:
            install.doctor._ensure_rescue()
            self.assertTrue(install.doctor._remove_rescue())
            self.assertFalse(install.doctor._remove_rescue())
            self.assertEqual(os.listdir(home), [])
        source = program_source()
        removal = source[source.index("def _remove_outside_the_program("):source.index("def _uninstall_by_installer(")]
        self.assertIn("install.doctor._remove_rescue()", removal, "the uninstall no longer removes fix.cmd")
        self.assertIn("_remove_outside_the_program(leftovers)", source[source.index("def _uninstall(args"):][:3000], "not called")

    def test_every_start_keeps_it_current_before_anything_can_go_wrong(self):
        source = program_source()
        main = source[source.index("def _main():"):]
        self.assertLess(main.index("install.doctor._ensure_rescue()"), main.index("install.startcmd._check_start_command()"))
        self.assertLess(main.index("install.doctor._ensure_rescue()"), main.index("service.client._init_client()"))


class StartWentBadTests(unittest.TestCase):
    """A way of starting that worked when it was set up and has stopped working since (the PC's rules changed)."""

    @contextlib.contextmanager
    def _pc(self, record, exe_runs=True, exes=("C:\\bin\\eustace.exe",)):
        ran = []

        def runs(argv):
            ran.append(argv)
            return exe_runs
        with _home(_exe_candidates=lambda: list(exes), _runs_this_version=runs) as home:
            with open(os.path.join(home, "start.json"), "w", encoding="utf-8") as f:
                json.dump(record, f)
            yield NS(home=home, ran=ran, record=install.startcmd._read_start_record)

    def test_a_typed_word_left_on_the_exe_by_an_older_version_has_gone_bad_and_the_exe_is_not_asked(self):
        for exe_runs in (True, False):
            with self._pc({"python": PYTHON, "kind": "exe", "checked": "2000-01-01"}, exe_runs=exe_runs) as pc:
                self.assertTrue(install.startcmd._start_went_bad(pc.record()))
                self.assertEqual(pc.ran, [])

    def test_a_command_of_the_users_own_that_starts_this_install_is_left_alone(self):
        with self._pc({"python": PYTHON, "kind": "other"}) as pc:
            self.assertFalse(install.startcmd._start_went_bad(pc.record()))
            self.assertEqual(pc.ran, [])

    def test_a_cmd_file_that_is_gone_or_names_another_python_has_gone_bad(self):
        with self._pc({"python": PYTHON, "kind": "cmd"}) as pc:
            self.assertTrue(install.startcmd._start_went_bad(pc.record()))
            self.assertTrue(install.startcmd._write_shim())
            self.assertFalse(install.startcmd._start_went_bad(pc.record()))
            shim = os.path.join(pc.home, "bin", "eustace.cmd")
            with open(shim, "w", newline="") as f:      # tidied by hand: it still starts this install
                f.write(f'@echo off\nrem mine\n"{PYTHON}" -P -m eustace %*\n')
            self.assertFalse(install.startcmd._start_went_bad(pc.record()))
            with open(shim, "w") as f:
                f.write('@echo off\r\n"C:\\old\\python.exe" -P -m eustace %*\r\n')
            self.assertTrue(install.startcmd._start_went_bad(pc.record()))
            self.assertEqual(pc.ran, [])   # looked at without starting anything

    def test_a_profile_that_lost_our_lines_has_gone_bad(self):
        with self._pc({"python": PYTHON, "kind": "function"}) as pc:
            profile = os.path.join(pc.home, "Microsoft.PowerShell_profile.ps1")
            record = {"python": PYTHON, "kind": "function", "profiles": [profile]}
            self.assertTrue(install.startcmd._start_went_bad(record))
            install.startcmd._write_start_block(profile)
            self.assertFalse(install.startcmd._start_went_bad(record))
            with open(profile, "w", newline="") as f:   # saved again by an editor with other line ends: still ours
                f.write(install.startcmd._start_block().replace("\r\n", "\n"))
            self.assertFalse(install.startcmd._start_went_bad(record))
            with open(profile, "w") as f:
                f.write(f"$mine = 1\r\n# {install.startcmd._start_command_line()}\r\n")
            self.assertTrue(install.startcmd._start_went_bad(record))

    def test_a_pc_where_nothing_worked_is_not_tried_again_at_every_start(self):
        with self._pc({"python": PYTHON, "kind": "none"}, exe_runs=False) as pc:
            self.assertFalse(install.startcmd._start_went_bad(pc.record()))
            self.assertEqual(pc.ran, [])

    def test_a_start_through_python_sets_the_typed_command_up_again_and_says_so(self):
        fixed = []

        def fix(ask=None):
            fixed.append(1)
            return {"works": True, "changed": True, "kind": "cmd", "notes": ["[..] eustace.exe does not run on this PC.",
                                                                              "[ok] Made eustace.cmd"]}
        with self._pc({"python": PYTHON, "kind": "exe"}, exe_runs=False), \
                mock.patch.object(install.startcmd, "_STARTED_BY_EXE", True), mock.patch.object(install.startcmd, "_fix_start", fix), \
                mock.patch("builtins.input", lambda *a: ""), contextlib.redirect_stdout(io.StringIO()) as out:
            install.startcmd._check_start_command()
        self.assertEqual(fixed, [1])
        self.assertIn('Checking that typing "eustace" still starts Eustace on this PC', out.getvalue())
        self.assertIn("Made eustace.cmd", out.getvalue())

    def test_a_start_that_finds_everything_as_it_was_says_nothing(self):
        with self._pc({"python": PYTHON, "kind": "other"}), mock.patch.object(install.startcmd, "_STARTED_BY_EXE", False), \
                mock.patch.object(install.startcmd, "_fix_start", lambda ask=None: self.fail("nothing went bad")), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            install.startcmd._check_start_command()
        self.assertEqual(out.getvalue(), "")


class UrlAnswersTests(unittest.TestCase):
    def _asked(self, outcome):
        def urlopen(request, timeout=None):
            if isinstance(outcome, Exception):
                raise outcome
            return contextlib.closing(NS(read=lambda n: b"x", close=lambda: None))
        with mock.patch("urllib.request.urlopen", urlopen):
            return install.update._url_answers("https://example.com/x.zip", timeout=7)

    def test_an_answer_is_no_reason_at_all(self):
        self.assertEqual(self._asked(None), "")

    def test_each_way_a_network_says_no_is_put_in_words_a_person_can_pass_on(self):
        for outcome, words in (
                (urllib.error.URLError(ssl.SSLCertVerificationError("self-signed certificate in chain")), "certificate"),
                (urllib.error.URLError(socket.timeout("timed out")), "no answer within 7 seconds"),
                (TimeoutError("timed out"), "no answer within 7 seconds"),
                (urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed")), "DNS"),
                (urllib.error.URLError(ConnectionResetError(10054, "reset")), "refused or cut off"),
                (urllib.error.HTTPError("u", 407, "Proxy Authentication Required", {}, None), "proxy"),
                (urllib.error.HTTPError("u", 404, "Not Found", {}, None), "not there"),
                (urllib.error.HTTPError("u", 503, "Unavailable", {}, None), "answered 503"),
                (urllib.error.URLError("something new"), "something new")):
            self.assertIn(words, self._asked(outcome), outcome)


class UpdateWithoutGitHubTests(unittest.TestCase):
    """eustace --update main on a PC with no git, or where GitHub does not answer: the archive, then the GitLab copy."""

    @contextlib.contextmanager
    def _update(self, answers, resolve):
        asked, started = [], []

        def url_answers(url, method="HEAD", timeout=20):
            asked.append(url)
            return answers[url.split("/")[2]]
        with _home(_url_answers=url_answers, _resolve_update_ref=resolve, _installed_commit=lambda: "",
                   _start_update_window=lambda spec: started.append(spec) or 0), contextlib.redirect_stdout(io.StringIO()) as out:
            yield NS(asked=asked, started=started, out=out)

    def _no_git(self, ref):
        raise RuntimeError("git was not found on PATH.")

    def test_without_git_the_branch_comes_as_a_download_from_github(self):
        with self._update({"github.com": ""}, self._no_git) as u:
            self.assertEqual(install.update._self_update(["main"]), 0)
            self.assertEqual(u.started, ["eustace @ https://github.com/Colciferr/eustace/archive/main.zip"])
            self.assertIn("as a download from GitHub", u.out.getvalue())

    def test_when_github_does_not_answer_the_gitlab_copy_is_used_and_the_reason_is_shown(self):
        with self._update({"github.com": "no answer within 20 seconds", "gitlab.com": ""}, self._no_git) as u:
            self.assertEqual(install.update._self_update(["main"]), 0)
            self.assertEqual(u.started, ["eustace @ https://gitlab.com/Colciferr/eustace/-/archive/main/archive.zip"])
            said = u.out.getvalue()
            self.assertIn("GitHub: no answer within 20 seconds", said)
            self.assertIn("as a download from GitLab", said)

    def test_when_neither_answers_pip_is_never_started_and_the_way_that_needs_neither_is_named(self):
        with self._update({"github.com": "DNS", "gitlab.com": "DNS"}, self._no_git) as u:
            self.assertEqual(install.update._self_update(["main"]), 1)
            self.assertEqual(u.started, [])
            self.assertIn("eustace --update latest", u.out.getvalue())
            self.assertIn("eustace --fix", u.out.getvalue())

    def test_a_name_the_repository_does_not_have_is_not_asked_for_anywhere_else(self):
        def missing(ref):
            raise install.update._NoSuchRef(f"there is no branch or tag named '{ref}'")
        with self._update({}, missing) as u:
            self.assertEqual(install.update._self_update(["nope"]), 1)
            self.assertEqual((u.asked, u.started), ([], []))

    def test_a_name_that_could_never_be_a_branch_is_refused_before_anything_is_asked(self):
        for ref in ("a b", "../x", "x;y", "http://evil/x"):
            with self.assertRaises(install.update._NoSuchRef):
                install.update._resolve_update_ref(ref)

    def test_git_that_works_still_pins_the_exact_commit(self):
        with self._update({}, lambda ref: ("1" * 40, "branch main")) as u:
            self.assertEqual(install.update._self_update(["main"]), 0)
            self.assertEqual(u.started, [f"git+{install.update.UPDATE_REPO_URL}@{'1' * 40}"])
            self.assertEqual(u.asked, [])

    def test_the_update_window_never_reuses_a_remembered_download_of_a_branch(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                stack.enter_context(mock.patch.object(sys, "argv", ["-c", "0", "eustace @ https://x/main.zip", "3.8.0", "-"]))
                stack.enter_context(mock.patch.object(subprocess, "call", lambda argv: calls.append(argv) or 1))
                stack.enter_context(mock.patch("time.sleep", lambda s: None))
                stack.enter_context(mock.patch.dict(os.environ, {"EUSTACE_UPDATE_NO_PAUSE": "1"}))
                out = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                with self.assertRaises(SystemExit):
                    exec(compile(install.update._UPDATE_HELPER, "<update helper>", "exec"), {"__name__": "__main__"})
            finally:
                os.chdir(cwd)
        self.assertIn("--no-cache-dir", calls[0])
        self.assertIn("eustace --fix", out.getvalue())   # a failed update says where the check is


class FixShortcutTests(unittest.TestCase):
    """"Fix Eustace" in the Start menu follows Eustace's own shortcut there."""

    @contextlib.contextmanager
    def _menu(self):
        with tempfile.TemporaryDirectory() as home:
            links = {}

            def write(path, program, arguments, start, icon="", about=""):
                links[path] = {"program": program, "arguments": arguments, "folder": start}
                open(path, "w").close()

            def read(path):
                if path not in links:
                    raise OSError("not a shortcut")
                return links[path]
            with mock.patch.object(install.shortcut, "_known_folder", lambda csidl: home), \
                    mock.patch.object(install.shortcut, "_write_link", write), mock.patch.object(install.shortcut, "_read_link", read):
                yield NS(home=home, links=links, main=os.path.join(home, "Eustace.lnk"), fix=os.path.join(home, "Fix Eustace.lnk"), write=write)

    def test_it_is_made_beside_eustaces_own_and_points_at_this_python(self):
        with self._menu() as m:
            m.write(m.main, sys.executable, install.shortcut.SHORTCUT_ARGUMENTS, "")
            self.assertEqual(install.shortcut._make_fix_shortcut(), [])
            self.assertEqual(m.links[m.fix]["program"], sys.executable)
            self.assertEqual(m.links[m.fix]["arguments"].split()[-2:], ["--fix", "--window"])
            m.links[m.fix]["program"] = "an older python.exe"
            install.shortcut._make_fix_shortcut()
            self.assertEqual(m.links[m.fix]["program"], sys.executable)

    def test_someone_who_took_eustace_out_of_the_start_menu_does_not_get_it(self):
        with self._menu() as m:
            install.shortcut._make_fix_shortcut()
            self.assertEqual(m.links, {})

    def test_a_file_of_the_users_own_with_that_name_is_left_alone_and_survives_removal(self):
        with self._menu() as m:
            m.write(m.main, sys.executable, install.shortcut.SHORTCUT_ARGUMENTS, "")
            m.write(m.fix, "notepad.exe", "todo.txt", "")
            install.shortcut._make_fix_shortcut()
            self.assertEqual(m.links[m.fix]["program"], "notepad.exe")
            install.shortcut._remove_shortcuts()
            self.assertTrue(os.path.exists(m.fix))
            self.assertFalse(os.path.exists(m.main))

    def test_removing_the_shortcuts_removes_it_too(self):
        with self._menu() as m:
            m.write(m.main, sys.executable, install.shortcut.SHORTCUT_ARGUMENTS, "")
            install.shortcut._make_fix_shortcut()
            install.shortcut._remove_shortcuts()
            self.assertEqual(os.listdir(m.home), [])


def _whole(**over):
    return {"error": "", "service": "ai.example.com", "parts": {}, "support": "== Eustace ==\nthe support file", **over}


class ExamineTests(unittest.TestCase):
    """What the check concludes on a PC in some state. Each part it looks at is stood in for."""

    @contextlib.contextmanager
    def _pc(self, whole=None, network=None, start=None, newest="9.9.9", update_log=None, **replaced):
        network = network or {}
        names = {"_fix_start": lambda ask=None: start or {"works": True, "changed": False, "kind": "cmd", "notes": ["[ok] Typing  eustace  starts it."]},
                 "_exe_candidates": lambda: ["C:\\bin\\eustace.exe"],
                 "_runs_this_version": lambda argv: self.fail(f"the check started {argv}"),
                 "_whole_program": lambda: whole or _whole(),
                 "_put_back": lambda: self.fail("the check started pip"),
                 "_url_answers": lambda url, method="HEAD", timeout=20: network.get(url.split("/")[2], ""),
                 "_newest_release": lambda: newest, "_mark": lambda write=False: False, **replaced}
        with _home(**names) as home:
            if update_log:
                with open(os.path.join(home, "update.log"), "w", encoding="utf-8") as f:
                    f.write(update_log)
            yield home

    def _found(self, **kwargs):
        with self._pc(**kwargs):
            found, support = install.doctor._examine(say=lambda line: None)
        return found, install.doctor._findings_text(found), support

    def test_a_pc_where_all_is_well_has_nothing_marked_wrong(self):
        found, text, support = self._found(newest=core.base.VERSION)
        self.assertEqual([f for f in found if f[1] == "!!"], [])
        self.assertEqual([section for section, _, _ in found if section not in ("This install", "The typed command", "The program", "The network", "Updates")], [])
        self.assertIn(f"All of Eustace v{core.base.VERSION} loads", text)
        self.assertIn("~\\.eustace\\fix", text)
        self.assertIn("The AI service (ai.example.com) answers", text)
        self.assertIn("nothing newer to get", text)
        self.assertEqual(support, "== Eustace ==\nthe support file")

    def test_this_mornings_pc_the_starter_program_is_named_as_not_used_and_never_started(self):
        start = {"works": True, "changed": True, "kind": "cmd",
                 "notes": ["[..] Windows PowerShell: typing \"eustace\" leads to eustace.exe, a starter program. Eustace does not use it.",
                           "[ok] Made eustace.cmd, which starts Eustace through Python, and put its folder first on your PATH."]}
        found, text, _ = self._found(start=start, network={"github.com": "no answer within 15 seconds"})
        self.assertEqual([f for f in found if f[1] == "!!"], [])   # all of it was repaired or is not needed
        self.assertIn("Made eustace.cmd", text)
        self.assertIn("[ok] C:\\bin\\eustace.exe is not used", text)
        self.assertIn("Eustace is started through Python, which is signed", text)
        self.assertIn("[..] GitHub, where the newest code is (github.com) does not answer this PC: no answer within 15 seconds.", text)
        self.assertIn("v9.9.9 is the newest release", text)
        self.assertIn("eustace --update latest", text)

    def test_a_typed_command_that_could_not_be_set_up_is_wrong(self):
        start = {"works": False, "changed": False, "kind": "none", "notes": ['[!!] Typing "eustace" does not start Eustace on this PC yet.']}
        found, _, _ = self._found(start=start)
        self.assertIn(("The typed command", "!!", 'Typing "eustace" does not start Eustace on this PC yet.'), found)

    def test_a_check_of_the_typed_command_that_breaks_does_not_end_the_check(self):
        def broken(ask=None):
            raise RuntimeError("boom")
        found, text, _ = self._found(_fix_start=broken)
        self.assertIn("boom", text)
        self.assertIn("The network", [section for section, _, _ in found])

    def test_an_eustace_that_does_not_load_is_said_with_its_last_line_and_what_puts_it_right(self):
        trace = 'Traceback (most recent call last):\n  File "cli.py", line 7\nModuleNotFoundError: No module named \'rich\''
        found, text, support = self._found(whole={"error": trace}, _put_back=lambda: "the package index does not answer")
        self.assertIn("[!!] Eustace does not start: ModuleNotFoundError: No module named 'rich'", text)
        self.assertIn("[..] A missing part could not be fetched again: the package index does not answer", text)
        self.assertIn("Install Eustace again with the file or the lines you were first sent", text)
        self.assertNotIn("puts it back", text)   # "eustace --update latest" said "Already up to date." and changed nothing
        self.assertEqual(support, "")
        self.assertNotIn("The AI service", text)   # which service is only known once Eustace has loaded

    RICH_GONE = 'Traceback (most recent call last):\n  File "cli.py", line 7\nModuleNotFoundError: No module named \'rich\''

    def test_a_missing_library_is_fetched_again_and_the_program_is_looked_at_a_second_time(self):
        looks, fetched = [{"error": self.RICH_GONE}, _whole()], []
        found, text, support = self._found(_whole_program=lambda: looks.pop(0), _put_back=lambda: fetched.append(1) or "")
        self.assertEqual((fetched, looks), ([1], []))
        self.assertIn("[ok] A part of Eustace was missing and has been put back (ModuleNotFoundError: No module named 'rich').", text)
        self.assertIn(f"All of Eustace v{core.base.VERSION} loads", text)
        self.assertEqual([f for f in found if f[0] == "The program" and f[1] == "!!"], [])
        self.assertEqual(support, "== Eustace ==\nthe support file")

    def test_a_missing_library_for_one_kind_of_work_is_fetched_again_too(self):
        gone = _whole(parts={"openpyxl": "ModuleNotFoundError: No module named 'openpyxl'"})
        looks = [gone, _whole()]
        found, text, _ = self._found(_whole_program=lambda: looks.pop(0), _put_back=lambda: "")
        self.assertIn("[ok] A part of Eustace was missing and has been put back (openpyxl was missing).", text)
        self.assertNotIn("will not work", text)

    def test_fetching_that_changes_nothing_is_not_called_a_repair(self):
        looks = [{"error": self.RICH_GONE}, {"error": self.RICH_GONE}]
        found, text, _ = self._found(_whole_program=lambda: looks.pop(0), _put_back=lambda: "")
        self.assertNotIn("put back", text.replace("to put it back", ""))
        self.assertIn("[!!] Eustace does not start", text)

    def test_a_part_this_pc_refuses_is_never_fetched_again(self):
        refused = _whole(parts={"pptx": "ImportError: DLL load failed: An Application Control policy has blocked this file."})
        self._found(whole=refused)   # _put_back fails the test when it is called
        self._found(whole={"error": "ImportError: DLL load failed while importing _x: blocked this file"})

    def test_pywin32_missing_is_left_alone_because_windows_itself_does_that_work(self):
        _, text, _ = self._found(whole=_whole(parts={"win32com.client": "ModuleNotFoundError: No module named 'win32com'"}))
        self.assertIn("go through Windows itself", text)

    def test_an_install_the_installer_made_is_never_changed_with_pip(self):
        found, text, _ = self._found(whole={"error": self.RICH_GONE}, _installer_record=lambda: {"product": "{X}"},
                                     _install_source=lambda: ("installer", ""))
        self.assertIn("Run the Eustace installer again", text)

    def test_a_folder_of_source_code_is_never_changed_with_pip(self):
        self._found(whole={"error": self.RICH_GONE}, _is_installed=lambda: False)

    def test_a_part_this_pc_refuses_to_load_names_the_work_that_is_lost(self):
        why = "ImportError: DLL load failed while importing _win32sysloader: An Application Control policy has blocked this file."
        _, text, _ = self._found(whole=_whole(parts={"win32com.client": why, "openpyxl": ""}))
        self.assertIn("[..] win32com.client does not load on this PC", text)
        self.assertIn("Outlook, and saving emails and documents as PDF go through Windows itself instead", text)
        self.assertNotIn("Outlook, and saving emails and documents as PDF will not work", text)
        self.assertNotIn("Excel files will not work", text)
        _, text, _ = self._found(whole=_whole(parts={"docx": why}))   # a library with no way round it
        self.assertIn("[!!] Word files will not work: docx does not load", text)
        self.assertIn("This PC's security rules refuse to load it", text)

    def test_an_ai_service_that_does_not_answer_is_wrong_and_a_refusal_from_it_is_an_answer(self):
        _, text, _ = self._found(network={"ai.example.com": "this PC could not find the site's address (DNS)"})
        self.assertIn("[!!] The AI service (ai.example.com) does not answer this PC", text)
        _, text, _ = self._found(network={"ai.example.com": "the site answered 401"})
        self.assertIn("[ok] The AI service (ai.example.com) answers.", text)

    def test_what_can_still_be_updated_from_follows_what_answers(self):
        down = "no answer within 15 seconds"
        _, text, _ = self._found(network={"pypi.org": down})
        self.assertIn("[..] Releases cannot be reached from this PC, but the code can:  eustace --update main", text)
        _, text, _ = self._found(network={"pypi.org": down, "github.com": down})
        self.assertIn("eustace --update main", text)   # the GitLab copy still answers
        _, text, _ = self._found(network={"pypi.org": down, "github.com": down, "gitlab.com": down})
        self.assertIn("[!!] Neither releases nor the code can be reached", text)

    def test_an_update_that_did_not_install_is_mentioned_and_one_that_did_is_not(self):
        _, text, _ = self._found(update_log="2026-12-01T08:00:00 eustace==3.7.0 exit=0\n2026-12-23T07:10:00 eustace @ https://x exit=1\n")
        self.assertIn("The last update did not install", text)
        _, text, _ = self._found(update_log="2026-12-23T07:10:00 eustace==3.8.0 exit=1\n2026-12-23T07:20:00 eustace==3.8.0 exit=0\n")
        self.assertNotIn("The last update did not install", text)

    def test_a_folder_of_source_code_is_checked_without_touching_a_typed_command(self):
        found, text, _ = self._found(_is_installed=lambda: False, _fix_start=lambda ask=None: self.fail("not an install"))
        self.assertIn("there is no typed command to set up", text)
        self.assertIn("The program", [section for section, _, _ in found])


class WholeProgramTests(unittest.TestCase):
    def test_a_second_python_really_loads_all_of_eustace_and_answers(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}), \
                mock.patch.object(install.update, "_quiet_cwd", lambda: home):
            whole = install.doctor._whole_program()
        self.assertEqual(whole["error"], "", whole)
        self.assertEqual(set(whole["parts"]), {module for module, _ in install.doctor._PARTS})
        self.assertEqual(whole["parts"]["openpyxl"], "")
        self.assertIn("Eustace support file", whole["support"])
        self.assertIn(f"Eustace v{core.base.VERSION}", whole["support"])

    def test_a_program_that_cannot_load_gives_its_last_lines(self):
        done = NS(returncode=1, stdout=b"", stderr=b"Traceback (most recent call last):\r\n  File x\r\nImportError: DLL load failed\r\n")
        with mock.patch.object(subprocess, "run", lambda *a, **k: done):
            self.assertTrue(install.doctor._whole_program()["error"].endswith("ImportError: DLL load failed"))
        with mock.patch.object(subprocess, "run", mock.Mock(side_effect=subprocess.TimeoutExpired("python", 300))):
            self.assertIn("TimeoutExpired", install.doctor._whole_program()["error"])

    def test_the_second_python_is_this_one_and_never_looks_in_the_working_folder(self):
        seen = []
        with mock.patch.object(subprocess, "run", lambda argv, **k: seen.append(argv) or NS(returncode=0, stdout=b"", stderr=b"")):
            install.doctor._whole_program()
        self.assertEqual(seen[0][:3], [sys.executable, "-P", "-c"])


class ReportTests(unittest.TestCase):
    FOUND = [("The program", "!!", "Eustace does not start: PermissionError: C:\\Users\\pat.lee\\.eustace\\config.json"),
             ("The network", "ok", "The package index (pypi.org) answers.")]

    def test_the_report_names_no_person_no_pc_and_no_key(self):
        key = "sk-" + "c3d4" * 12
        with _home() as home, mock.patch.dict(os.environ, {"USERNAME": "pat.lee", "COMPUTERNAME": "WS-0042"}), \
                mock.patch.object(os.path, "expanduser", lambda p: p.replace("~", "C:\\Users\\pat.lee", 1)):
            with open(os.path.join(home, "install.log"), "w", encoding="utf-8") as f:
                f.write(f"Python 3.14 at C:\\Users\\pat.lee\\AppData\\python.exe\npip said {key} to sam.jones@example.com on WS-0042\n")
            report = install.doctor._report_text(self.FOUND, "")
        for gone in ("pat.lee", "WS-0042", key, "sam.jones"):
            self.assertNotIn(gone, report, gone)
        for there in ("Eustace problem report", "1 thing(s) still wrong", "[!!] Eustace does not start: PermissionError: ~\\.eustace\\config.json",
                      "== End of install.log ==", "Python 3.14 at ~\\AppData\\python.exe", "<redacted>", "<email>", "<pc>",
                      "== End of update.log ==\n(not there)"):
            self.assertIn(there, report, there)

    def test_with_all_of_eustace_loaded_the_support_file_follows_the_findings(self):
        with _home():
            report = install.doctor._report_text(self.FOUND, "== Eustace ==\nthe support file")
        self.assertLess(report.index("What the check found"), report.index("the support file"))
        self.assertNotIn("End of install.log", report)   # the support file carries the logs

    def test_only_the_newest_few_reports_are_kept(self):
        with _home() as home:
            for stamp in range(20260101, 20260109):
                open(os.path.join(home, f"eustace-report-{stamp}-080000.txt"), "w").close()
            open(os.path.join(home, "config.json"), "w").close()
            path = install.doctor._write_report("the report")
            kept = sorted(os.listdir(home))
            self.assertEqual(len([n for n in kept if n.endswith(".txt")]), install.doctor.REPORTS_KEPT)
            self.assertIn(os.path.basename(path), kept)
            self.assertIn("config.json", kept)
            self.assertNotIn("eustace-report-20260101-080000.txt", kept)

    def test_a_folder_that_cannot_be_written_gives_no_path(self):
        with _home() as home, mock.patch.object(install.update, "_UPDATE_HOME", os.path.join(home, "a file")):
            open(os.path.join(home, "a file"), "w").close()
            self.assertEqual(install.doctor._write_report("x"), "")


class FixCommandTests(unittest.TestCase):
    @contextlib.contextmanager
    def _run(self, found, tty=True, answers=(), support="", copies=True, home_writable=True):
        copied, asked = [], []
        answers = list(answers)

        def fake_input(prompt=""):
            asked.append(prompt)
            if not answers:
                raise EOFError
            return answers.pop(0)
        stdin = NS(isatty=lambda: tty)
        replaced = {} if home_writable else {"_write_report": lambda text: ""}
        with _home(_examine=lambda ask=None, say=print: (say("looking") or found, support),
                   _to_clipboard=lambda text: copied.append(text) or copies, **replaced) as home, \
                mock.patch.object(sys, "stdin", stdin), mock.patch("builtins.input", fake_input), \
                mock.patch.object(os, "startfile", lambda *a: self.fail("nothing is opened"), create=True), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            yield NS(home=home, copied=copied, asked=asked, out=out)

    WRONG = [("The program", "!!", "Eustace does not start: ImportError"), ("The network", "ok", "pypi.org answers.")]
    FINE = [("The program", "ok", "All of Eustace loads."), ("The network", "..", "GitHub does not answer this PC.")]

    def test_with_nothing_wrong_it_says_so_writes_the_report_and_leaves_the_clipboard_alone(self):
        with self._run(self.FINE) as r:
            self.assertEqual(install.doctor._fix_command(["--fix"]), 0)
            said = r.out.getvalue()
            self.assertIn("Nothing is wrong that this check knows of", said)
            self.assertIn("[..] GitHub does not answer this PC.", said)
            self.assertEqual((r.asked, r.copied), ([], []))   # the clipboard is left as the person had it
            self.assertEqual([n[-4:] for n in os.listdir(r.home)], [".txt"])

    def test_with_something_wrong_the_report_is_a_file_and_on_the_clipboard_and_nothing_else_happens(self):
        for tty in (True, False):
            with self._run(self.WRONG, tty=tty) as r:
                self.assertEqual(install.doctor._fix_command(["--fix"]), 1)
                said = r.out.getvalue()
                self.assertIn("1 thing(s) are still wrong", said)
                self.assertIn("and on your clipboard", said)
                self.assertIn("Nothing was sent. To send it, paste it into a message", said)
                self.assertEqual(r.asked, [])                    # no question: nothing is offered beyond the two
                self.assertEqual(len(r.copied), 1)
                self.assertIn("Eustace problem report", r.copied[0])
                self.assertIn("\r\n", r.copied[0])
                self.assertEqual([n[-4:] for n in os.listdir(r.home)], [".txt"])

    def test_the_check_has_no_way_to_send_or_to_open_another_program(self):
        with open(os.path.join(REPO, "eustace", "install", "doctor.py"), encoding="utf-8") as f:
            source = f.read()
        for word in ("startfile", "smtplib", "email.message", "mailto", "webbrowser", "X-Unsent"):
            self.assertNotIn(word, source, word)

    def test_a_clipboard_that_cannot_be_written_leaves_the_file_and_says_to_attach_it(self):
        with self._run(self.WRONG, copies=False) as r:
            self.assertEqual(install.doctor._fix_command(["--fix"]), 1)
            said = r.out.getvalue()
            self.assertNotIn("on your clipboard", said)
            self.assertIn("attach that file or paste its text", said)

    def test_a_report_that_cannot_be_written_still_reaches_the_clipboard_or_the_screen(self):
        with self._run(self.WRONG, home_writable=False) as r:
            install.doctor._fix_command(["--fix"])
            self.assertIn("The report is on your clipboard.", r.out.getvalue())
        with self._run(self.WRONG, home_writable=False, copies=False) as r:
            install.doctor._fix_command(["--fix"])
            self.assertIn("send what is shown above", r.out.getvalue())

    def test_from_the_start_menu_the_window_waits_to_be_read(self):
        with self._run(self.FINE, answers=[""]) as r:
            install.doctor._fix_command(["--fix", "--window"])
            self.assertEqual(r.asked, ["\nPress Enter to close this window."])

    def test_the_flag_is_handled_before_any_setting_key_or_library_is_loaded(self):
        source = program_source()
        self.assertIn("--fix", core.flags._FLAGS)
        self.assertEqual(core.flags._unknown_argument(["--fix", "--window"]), "")
        self.assertLess(source.index('if "--fix" in _ARGS'), source.index("DEV_MODE = "))
        with open(os.path.join(REPO, "eustace", "install", "doctor.py"), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        loaded = {name.name if isinstance(node, ast.Import) else node.module
                  for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom)) for name in node.names[:1]}
        # the standard library and the install group: nothing that application control can refuse to load
        self.assertEqual(loaded - set(sys.stdlib_module_names) - {"concurrent.futures", "urllib.parse"}, {"eustace.install.handover", "eustace"})

    def test_help_names_the_flag_and_both_ways_to_it_that_need_no_typed_command(self):
        shown = subprocess.run([sys.executable, "-m", "eustace", "--help"], cwd=REPO, capture_output=True, text=True, timeout=120)
        self.assertIn("--fix ", shown.stdout)
        self.assertIn("~\\.eustace\\fix", shown.stdout)
        self.assertIn('"Fix Eustace" in the Start menu', shown.stdout)

    def test_a_start_that_ends_in_an_error_says_where_the_check_is(self):
        source = program_source()
        handler = source[source.index("    except BaseException:"):source.index("def _wait_before_closing")]
        self.assertIn("eustace --fix", handler)
        self.assertIn("install.doctor._rescue_words()", handler)



class PutBackTests(unittest.TestCase):
    """What pip is asked for when a library is missing."""

    def _run(self, needs, code=0, said=b"Successfully installed rich-14.0\n", user=False):
        ran = []

        def run(argv, **kwargs):
            ran.append((argv, kwargs))
            return NS(returncode=code, stdout=said)
        with _home(_in_user_site=lambda: user), mock.patch("importlib.metadata.requires", lambda name: needs), \
                mock.patch.object(subprocess, "run", run):
            return install.doctor._put_back(), ran

    def test_pip_gets_what_the_install_says_eustace_needs_and_not_eustace_itself(self):
        why, ran = self._run(["rich", "textual==8.2.8", "lxml!=6.2.1", 'pytest; extra == "dev"'])
        self.assertEqual(why, "")
        self.assertEqual(ran[0][0], [PYTHON, "-P", "-m", "pip", "install", "--disable-pip-version-check",
                                     "rich", "textual==8.2.8", "lxml!=6.2.1"])
        self.assertIs(ran[0][1]["stdin"], subprocess.DEVNULL)

    def test_an_install_in_the_accounts_own_folder_stays_there(self):
        _, ran = self._run(["rich"], user=True)
        self.assertEqual(ran[0][0][6:], ["--user", "rich"])

    def test_a_pip_that_fails_gives_its_last_line_as_the_reason(self):
        why, _ = self._run(["rich"], code=1, said=b"Looking in indexes\nERROR: No matching distribution found for rich\n")
        self.assertEqual(why, "ERROR: No matching distribution found for rich")

    def test_an_install_without_a_record_of_what_it_needs_starts_no_pip(self):
        why, ran = self._run(None)
        self.assertEqual((why, ran), ("the install does not say what Eustace needs", []))


class StartsWithoutALibraryTests(unittest.TestCase):
    """The flags that mend, update or remove an install are handled before any library is needed, and a start
    that cannot load the rest says so in plain words. Each runs in a Python of its own in which one library
    cannot be imported."""
    BLOCK = ("import sys\n"
             "class B:\n"
             "    def find_spec(self, name, path=None, target=None):\n"
             "        if name.split('.')[0] == GONE:\n"
             "            raise ModuleNotFoundError('No module named %r' % GONE, name=GONE)\n"
             "sys.meta_path.insert(0, B())\n")

    def _start(self, gone, args, installed=True, probe=False):
        code = (f"GONE = {gone!r}\n" + self.BLOCK + f"sys.argv = ['eustace'] + {list(args)!r}\n"
                "import eustace.install.startcmd as s\n"
                f"s._is_installed = lambda: {installed}\n"
                + ("import eustace.core.base as b\nb.PLAIN_START_ERRORS = False\n" if probe else "")
                + "import cli\n")
        done = subprocess.run([sys.executable, "-c", code], cwd=REPO, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=120, env=dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path)))
        return done.returncode, done.stdout, done.stderr

    def test_the_version_is_said_with_any_one_of_them_missing(self):
        for gone in ("rich", "dotenv", "truststore"):
            with self.subTest(gone):
                self.assertEqual(self._start(gone, ["--version"])[:2], (0, f"Eustace v{core.base.VERSION}\n"))

    def test_a_start_says_what_is_wrong_in_plain_words_and_names_the_check(self):
        for gone in ("rich", "truststore"):
            with self.subTest(gone):
                code, out, err = self._start(gone, [])
                self.assertEqual((code, out), (1, ""))
                self.assertIn("Eustace cannot start: a part of it is missing", err)
                self.assertIn(f"No module named '{gone}'", err)
                self.assertIn('"Fix Eustace" in the Start menu', err)
                self.assertIn("-P -m eustace --fix", err)
                self.assertNotIn("Traceback", err)

    def test_the_shortcuts_window_waits_to_be_read(self):
        waited = []
        with mock.patch("builtins.input", lambda prompt="": waited.append(prompt)), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(install.doctor._cannot_start(ImportError("x"), wait=True), 1)
            self.assertEqual(install.doctor._cannot_start(ImportError("x"), wait=False), 1)
        self.assertEqual(waited, ["\nPress Enter to close this window."])

    def test_the_checks_own_look_gets_the_error_itself_as_its_last_line(self):
        code, _, err = self._start("rich", [], probe=True)
        self.assertNotEqual(code, 0)
        self.assertEqual(err.strip().splitlines()[-1], "ModuleNotFoundError: No module named 'rich'")
        self.assertIn("eustace.core.base.PLAIN_START_ERRORS = False", install.doctor._WHOLE_PROGRAM)

    def test_a_folder_of_source_code_keeps_its_traceback(self):
        code, _, err = self._start("rich", [], installed=False)
        self.assertNotEqual(code, 0)
        self.assertIn("Traceback", err)
        self.assertNotIn("Eustace cannot start", err)

if __name__ == "__main__":
    unittest.main()
