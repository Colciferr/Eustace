"""eustace --uninstall: the question, what it removes, what it keeps, and the window that does the removing."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from _harness import program_source
from eustace import install, security


@contextlib.contextmanager
def _patched(answer="y", popen_error=None, font_error=None):
    """A fake machine: nothing is uninstalled, no window opens, and the settings folder is a temp folder."""
    with tempfile.TemporaryDirectory() as home, contextlib.ExitStack() as stack:
        settings = os.path.join(home, ".eustace")
        os.makedirs(settings)
        with open(os.path.join(settings, "audit.jsonl"), "w", encoding="utf-8") as f:
            f.write("{}\n")
        popen = stack.enter_context(mock.patch.object(subprocess, "Popen", side_effect=popen_error))
        removed, asked = [], []

        fonts = [os.path.join(home, "Fonts", name) for name in ("EustaceMono-Regular-0a1b2c3d.ttf", "EustaceMono-Regular.ttf")]

        def remove_font():
            removed.append(True)
            if font_error:
                raise font_error
            install.font._font_removed_mark(write=True)   # as the real one does
            return 0

        def fake_input(prompt=""):
            asked.append(prompt)
            if isinstance(answer, Exception):
                raise answer
            return answer

        stack.enter_context(mock.patch.object(install.font, "_remove_star_font", remove_font))
        # the start command lives in the account's PATH and PowerShell profile; never this machine's (test_start)
        stack.enter_context(mock.patch.object(install.startcmd, "_remove_start_command", lambda later=None: []))
        stack.enter_context(mock.patch.object(install.font, "_installed_font_files", lambda: list(fonts)))
        stack.enter_context(mock.patch.object(install.update, "_UPDATE_HOME", settings))
        stack.enter_context(mock.patch.object(install.startcmd, "_is_installed", lambda: True))
        stack.enter_context(mock.patch("builtins.input", fake_input))
        out = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        yield NS(settings=settings, popen=popen, removed=removed, asked=asked, out=out, fonts=fonts)


class UninstallTests(unittest.TestCase):
    def test_anything_but_yes_changes_nothing(self):
        for answer in ("", "n", "no", "maybe", "yes please", EOFError()):
            with _patched(answer) as p:
                self.assertEqual(install.uninstall._uninstall(["--uninstall"]), 0)
                self.assertEqual(len(p.asked), 1)
                self.assertEqual((p.removed, p.popen.call_count), ([], 0), answer)
                self.assertIn("Uninstall canceled", p.out.getvalue())

    def test_the_question_says_what_is_kept(self):
        with _patched("n") as p:
            install.uninstall._uninstall(["--uninstall"])
            for word in (p.settings, "API key", "saved sessions", "audit log", "kept"):
                self.assertIn(word, p.asked[0])

    def test_yes_removes_the_font_and_starts_the_uninstaller_in_its_own_window(self):
        for answer in ("y", "Y", " yes "):
            with _patched(answer) as p:
                self.assertEqual(install.uninstall._uninstall(["--uninstall"]), 0)
                self.assertEqual(p.removed, [True])
                (argv,), kwargs = p.popen.call_args
                command, hint = install.uninstall._uninstall_command()
                self.assertEqual(argv[:3], [command[0], "-c", install.uninstall._UNINSTALL_HELPER])
                self.assertEqual(argv[3:], [str(os.getpid()), json.dumps(command), "|".join(p.fonts), hint])
                self.assertEqual(kwargs["cwd"], p.settings)
                self.assertEqual(kwargs["creationflags"], getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
                self.assertIn(p.settings, p.out.getvalue())
                # the font goes with the program: nothing is left that would keep a later install from adding it
                self.assertFalse(os.path.exists(os.path.join(p.settings, install.font._FONT_REMOVED_MARK)))

    def test_yes_flag_skips_the_question(self):
        with _patched(AssertionError("asked anyway")) as p:
            self.assertEqual(install.uninstall._uninstall(["--uninstall", "--yes"]), 0)
            self.assertEqual((p.asked, p.removed, p.popen.call_count), ([], [True], 1))

    def test_the_settings_folder_is_never_touched(self):
        with _patched() as p:
            install.uninstall._uninstall(["--uninstall"])
            self.assertEqual(os.listdir(p.settings), ["audit.jsonl"])

    def test_a_font_that_cannot_be_removed_does_not_stop_the_uninstall(self):
        with _patched(font_error=OSError("registry is read-only")) as p:
            self.assertEqual(install.uninstall._uninstall(["--uninstall"]), 0)
            self.assertEqual(p.popen.call_count, 1)
            self.assertIn("registry is read-only", p.out.getvalue())

    def test_a_window_that_cannot_be_opened_says_what_to_run_instead(self):
        with _patched(popen_error=OSError("no")) as p:
            self.assertEqual(install.uninstall._uninstall(["--uninstall"]), 1)
            self.assertIn(install.uninstall._uninstall_command()[1], p.out.getvalue())

    def test_a_setup_install_is_removed_with_pipx_under_the_python_it_was_made_from(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = os.path.join(tmp, "eustace")
            os.makedirs(env)
            with mock.patch.object(sys, "prefix", env):
                command, hint = install.uninstall._uninstall_command()
                self.assertEqual(command, [sys.executable, "-m", "pip", "uninstall", "-y", install.update._DIST_NAME])
                open(os.path.join(env, "pipx_metadata.json"), "w").close()
                with mock.patch.object(sys, "_base_executable", r"C:\Python314\python.exe", create=True):
                    command, hint = install.uninstall._uninstall_command()
                    # not the environment's own python.exe: pipx could not delete a folder that is running it
                    self.assertEqual(command, [r"C:\Python314\python.exe", "-m", "pipx", "uninstall", "eustace"])
                    self.assertIn("pipx uninstall eustace", hint)

    def test_a_pipx_environment_is_removed_by_its_folder_name(self):
        # pipx finds an environment by its folder, whatever it is called (pipx install --suffix)
        with tempfile.TemporaryDirectory() as tmp:
            env = os.path.join(tmp, "eustace-work")
            os.makedirs(env)
            open(os.path.join(env, "pipx_metadata.json"), "w").close()
            with mock.patch.object(sys, "prefix", env):
                command, hint = install.uninstall._uninstall_command()
            self.assertEqual(command[-2:], ["uninstall", "eustace-work"])
            self.assertIn("pipx uninstall eustace-work", hint)

    def test_the_flag_is_documented_and_handled_before_a_session_starts(self):
        cli_py = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cli.py")
        shown = subprocess.run([sys.executable, cli_py, "--help"], capture_output=True, text=True, timeout=120)
        self.assertIn("--uninstall", shown.stdout)
        source = program_source()
        self.assertLess(source.index('if "--uninstall" in _ARGS'), source.index("DEV_MODE = "))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNotNone(security.permissions.shell_deny_match("eustace --uninstall --yes"))


class HelperWindowTests(unittest.TestCase):
    """The script that runs in the new window, run for real with a stand-in for the uninstall command."""

    def run_helper(self, exit_code, venv=None, python=""):
        with tempfile.TemporaryDirectory() as tmp:
            if venv is not None:   # a stand-in for the pipx environment: a folder, with or without pipx's own file
                self.venv = os.path.join(tmp, "venvs", "eustace")
                os.makedirs(os.path.join(self.venv, "Lib"))
                for name in venv:
                    open(os.path.join(self.venv, name), "w").close()
            fonts = [os.path.join(tmp, name) for name in ("font-0a1b2c3d.ttf", "font.ttf")]   # two builds of the font
            for font in fonts:
                open(font, "wb").close()
            finished = subprocess.Popen([sys.executable, "-c", "pass"])
            finished.wait()
            command = [sys.executable, "-c", f"import sys; print('removing'); sys.exit({exit_code})"]
            done = subprocess.run(
                [sys.executable, "-c", install.uninstall._UNINSTALL_HELPER, str(finished.pid), json.dumps(command), "|".join(fonts + [os.path.join(tmp, "gone.ttf")]), "RUN THIS"],
                cwd=tmp, capture_output=True, text=True, timeout=120,
                env={**os.environ, "EUSTACE_UPDATE_NO_PAUSE": "1", "EUSTACE_UNINSTALL_PYTHON": python,
                     "EUSTACE_UNINSTALL_VENV": self.venv if venv is not None else ""})
            with open(os.path.join(tmp, "uninstall.log"), encoding="utf-8") as f:
                log = f.read()
            return NS(code=done.returncode, out=done.stdout, log=log, font_left=any(map(os.path.exists, fonts)), tmp=tmp,
                      venv_left=venv is not None and os.path.exists(self.venv))

    def test_success_runs_the_command_deletes_the_font_file_and_logs(self):
        r = self.run_helper(0)
        self.assertEqual(r.code, 0)
        self.assertIn("removing", r.out)
        self.assertIn("Eustace has been uninstalled", r.out)
        self.assertIn(os.path.basename(r.tmp), r.out)  # where the settings folder is
        self.assertIn("exit=0", r.log)
        self.assertFalse(r.font_left)

    def test_a_failed_command_is_reported_with_what_to_run(self):
        r = self.run_helper(3)
        self.assertEqual(r.code, 3)
        self.assertIn("RUN THIS", r.out)
        self.assertNotIn("Eustace has been uninstalled", r.out)
        self.assertIn("exit=3", r.log)

    def test_when_pipx_fails_the_environment_is_deleted_directly(self):
        # by now the shortcut and the typed command are gone: a pipx that fails must not leave a program nobody can start
        r = self.run_helper(3, venv=["pipx_metadata.json", "pyvenv.cfg"])
        self.assertEqual(r.code, 0)
        self.assertFalse(r.venv_left)
        self.assertIn("pipx could not remove Eustace", r.out)
        self.assertIn("Eustace has been uninstalled", r.out)
        self.assertIn("exit=0", r.log)

    def test_only_a_folder_pipx_made_is_deleted_that_way_and_only_after_a_failure(self):
        r = self.run_helper(3, venv=["pyvenv.cfg"])   # no pipx_metadata.json: not known to be Eustace's alone
        self.assertEqual((r.code, r.venv_left), (3, True))
        self.assertIn("RUN THIS", r.out)
        r = self.run_helper(0, venv=["pipx_metadata.json"])   # the command worked: what it left is its business
        self.assertEqual((r.code, r.venv_left), (0, True))
        self.assertNotIn("pipx could not", r.out)

    def test_a_python_is_only_removed_when_it_is_the_one_this_window_runs_under(self):
        # the tests' own Python is named nowhere in what the helper is given, so nothing may be said or started
        r = self.run_helper(0, python=os.path.join(tempfile.gettempdir(), "Python314-eustace"))
        self.assertEqual(r.code, 0)
        self.assertNotIn("installed with Eustace", r.out)
        helper = install.uninstall._UNINSTALL_HELPER
        self.assertIn("os.path.normcase(os.path.dirname(sys.executable)) == os.path.normcase(fetched)", helper)
        # and never after a failed uninstall; cmd.exe and ping.exe by their full paths. It is started before the
        # window's last wait, so closing the window with its X removes the folder as Enter does.
        self.assertIn("if not (code == 0 and fetched and", helper)
        self.assertLess(helper.index("subprocess.Popen(clean"), helper.index("Press Enter to close this window"))
        self.assertIn('os.path.join(system, "cmd.exe"), running, running, os.path.join(system, "ping.exe"), fetched', helper)

    def test_the_last_words_say_what_the_settings_folder_holds_and_how_to_remove_it(self):
        r = self.run_helper(0)
        self.assertIn("[ok] Eustace has been uninstalled.", r.out)
        self.assertIn("It holds your API key and your saved conversations. To remove those too, delete that folder.", r.out)


class FetchedPythonTests(unittest.TestCase):
    """The Python install-block.ps1 unpacks is offered for removal; no other Python ever is."""

    def fetched(self, tmp, python_folder="Python314-eustace", under=("Programs", "Python"), pipx=True, others=()):
        local = os.path.join(tmp, "Local")
        base = os.path.join(local, *under, python_folder, "python.exe")
        venv = os.path.join(tmp, "pipx", "venvs", "eustace")
        os.makedirs(venv, exist_ok=True)
        if pipx:
            open(os.path.join(venv, "pipx_metadata.json"), "w").close()
        for other in others:
            os.makedirs(os.path.join(tmp, "pipx", "venvs", other), exist_ok=True)
        with mock.patch.object(sys, "prefix", venv), mock.patch.object(sys, "_base_executable", base, create=True), \
                mock.patch.dict(os.environ, {"LOCALAPPDATA": local}):
            return install.uninstall._fetched_python(), os.path.dirname(base)

    def test_the_unpacked_python_under_a_pipx_install_with_no_other_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            found, folder = self.fetched(tmp)
            self.assertEqual(found, folder)
            self.assertEqual(self.fetched(tmp, python_folder="python313-EUSTACE")[0][-17:], "python313-EUSTACE")

    def test_nothing_else_is_offered(self):
        for change in ({"python_folder": "Python314"}, {"python_folder": "Python314-eustace-old"}, {"under": ("Programs",)},
                       {"under": ("Other", "Python")}, {"pipx": False}, {"others": ("black",)}):
            with tempfile.TemporaryDirectory() as tmp:
                self.assertEqual(self.fetched(tmp, **change)[0], "", change)

    def test_the_question_is_asked_after_the_first_and_only_yes_removes_it(self):
        # Enter means yes: the folder is Eustace's own and nothing else uses it. --yes is yes to this too.
        for answers, yes_flag, want in ((["y", "y"], False, "FOLDER"), (["y", "n"], False, ""), (["y", ""], False, "FOLDER"),
                                        (["y", "no"], False, ""), (["y", "what?"], False, ""),
                                        (["y", EOFError()], False, ""), ([], True, "FOLDER")):
            with _patched() as p, mock.patch.object(install.uninstall, "_fetched_python", lambda: "FOLDER"), \
                    mock.patch.object(install.uninstall, "_pipx_environment", lambda: "VENV"):
                left = list(answers)

                def fake_input(prompt="", left=left, asked=p.asked):
                    asked.append(prompt)
                    answer = left.pop(0)
                    if isinstance(answer, Exception):
                        raise answer
                    return answer

                with mock.patch("builtins.input", fake_input):
                    self.assertEqual(install.uninstall._uninstall(["--uninstall"] + (["--yes"] if yes_flag else [])), 0)
                self.assertEqual(len(p.asked), len(answers))
                if answers:
                    self.assertIn("FOLDER", p.asked[1])
                    self.assertIn("installed its own copy of Python, which no other program uses", p.asked[1])
                    self.assertIn("[Y/n]", p.asked[1])
                env = p.popen.call_args.kwargs["env"]
                self.assertEqual((env["EUSTACE_UNINSTALL_PYTHON"], env["EUSTACE_UNINSTALL_VENV"]), (want, "VENV"), answers)

    def test_from_windows_list_of_apps_a_no_waits_to_be_read_and_typed_it_does_not(self):
        for args, waits in ((["--uninstall", "--window"], 1), (["--uninstall"], 0)):
            with _patched("n") as p:
                self.assertEqual(install.uninstall._uninstall(args), 0)
                self.assertEqual([q for q in p.asked if "Press Enter to close" in q], ["\nPress Enter to close this window."] * waits)
                self.assertIn("Uninstall canceled. Eustace is still installed.", p.out.getvalue())

    def test_no_to_the_first_question_asks_no_second(self):
        with _patched("n") as p, mock.patch.object(install.uninstall, "_fetched_python", lambda: "FOLDER"):
            install.uninstall._uninstall(["--uninstall"])
            self.assertEqual((len(p.asked), p.popen.call_count), (1, 0))


class _Registry:
    """A stand-in for winreg that holds one account's keys in a dict."""
    HKEY_CURRENT_USER, KEY_QUERY_VALUE, KEY_SET_VALUE, REG_SZ, REG_DWORD = "HKCU", 1, 2, "sz", "dword"

    def __init__(self):
        self.keys, self.writes = {}, 0

    @contextlib.contextmanager
    def OpenKey(self, root, sub, reserved=0, access=0):
        if sub not in self.keys:
            raise FileNotFoundError(sub)
        yield sub

    @contextlib.contextmanager
    def CreateKeyEx(self, root, sub, reserved=0, access=0):
        self.keys.setdefault(sub, {})
        yield sub

    def QueryValueEx(self, key, name):
        if name not in self.keys[key]:
            raise FileNotFoundError(name)
        return self.keys[key][name]

    def SetValueEx(self, key, name, reserved, kind, value):
        self.writes += 1
        self.keys[key][name] = (value, kind)

    def DeleteValue(self, key, name):
        if name not in self.keys[key]:
            raise FileNotFoundError(name)
        del self.keys[key][name]

    def DeleteKey(self, root, sub):
        if sub not in self.keys:
            raise FileNotFoundError(sub)
        del self.keys[sub]


class InstalledAppsTests(unittest.TestCase):
    """Settings, Apps, Installed apps: the way to uninstall that needs no typing, for an install no installer made."""

    @contextlib.contextmanager
    def machine(self, installed=True, by_installer=False, icon=r"C:\share\eustace.ico"):
        registry = _Registry()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(install.uninstall, "winreg", registry))
            stack.enter_context(mock.patch.object(install.startcmd, "_on_windows", lambda: True))
            stack.enter_context(mock.patch.object(install.startcmd, "_is_installed", lambda: installed))
            stack.enter_context(mock.patch.object(install.update, "_installer_record", lambda: {"product": "{X}"} if by_installer else {}))
            stack.enter_context(mock.patch.object(install.shortcut, "_icon_path", lambda: icon))
            yield registry

    def test_the_first_start_lists_eustace_with_an_uninstall_that_goes_through_python(self):
        with self.machine() as registry:
            install.uninstall._ensure_listed()
            (sub, values), = registry.keys.items()
            self.assertEqual(sub, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Eustace")
            self.assertEqual(values["UninstallString"], (f'"{sys.executable}" -P -m eustace --uninstall --window', "sz"))
            self.assertNotRegex(values["UninstallString"][0], r"(?i)eustace\.exe|pipx|pip\b|msiexec")
            self.assertEqual(values["DisplayName"], ("Eustace", "sz"))
            from eustace import core
            self.assertEqual(values["DisplayVersion"], (core.base.VERSION, "sz"))
            self.assertEqual((values["NoModify"], values["NoRepair"]), ((1, "dword"), (1, "dword")))
            self.assertEqual(values["DisplayIcon"], (r"C:\share\eustace.ico", "sz"))
            self.assertEqual(values["InstallLocation"], (sys.prefix, "sz"))

    def test_a_later_start_writes_nothing_until_something_changed(self):
        with self.machine() as registry:
            install.uninstall._ensure_listed()
            first = registry.writes
            install.uninstall._ensure_listed()
            self.assertEqual(registry.writes, first)
            from eustace import core
            with mock.patch.object(core.base, "VERSION", "99.0.0"):   # after an update
                install.uninstall._ensure_listed()
            self.assertGreater(registry.writes, first)
            self.assertEqual(registry.keys[install.uninstall._APPS_KEY]["DisplayVersion"][0], "99.0.0")

    def test_a_source_folder_and_an_installer_install_are_not_listed(self):
        for kwargs in ({"installed": False}, {"by_installer": True}):   # the installer's own entry is the one for it
            with self.machine(**kwargs) as registry:
                install.uninstall._ensure_listed()
                self.assertEqual(registry.keys, {}, kwargs)

    def test_a_registry_that_refuses_never_stops_the_start(self):
        with self.machine() as registry, mock.patch.object(registry, "CreateKeyEx", side_effect=PermissionError("policy")):
            with self.assertLogs(install.font._LOG, "WARNING") as logged:
                install.uninstall._ensure_listed()   # no exception
            self.assertIn("could not list Eustace among the installed apps", logged.output[0])
            self.assertEqual(registry.keys, {})

    def test_the_uninstall_takes_its_own_entry_away_and_leaves_another_installs(self):
        with self.machine() as registry:
            self.assertFalse(install.uninstall._unlist())   # not listed: nothing to do, no error
            install.uninstall._ensure_listed()
            self.assertTrue(install.uninstall._unlist())
            self.assertEqual(registry.keys, {})
            install.uninstall._ensure_listed()
            registry.keys[install.uninstall._APPS_KEY]["UninstallString"] = (r'"C:\Other\python.exe" -P -m eustace --uninstall', "sz")
            self.assertFalse(install.uninstall._unlist())
            self.assertEqual(len(registry.keys), 1)

    def test_every_start_checks_the_entry_and_the_uninstall_removes_it(self):
        source = program_source()
        self.assertIn("install.uninstall._ensure_listed()", source)
        with self.machine() as registry, _patched() as p, mock.patch.object(install.shortcut, "_remove_shortcuts", lambda ours_only=False: []), \
                mock.patch.object(install.doctor, "_remove_rescue", lambda: False):
            install.uninstall._ensure_listed()
            self.assertEqual(install.uninstall._uninstall(["--uninstall"]), 0)
            self.assertEqual(registry.keys, {})
            self.assertIn("Removed Eustace from Windows' list of installed apps", p.out.getvalue())


class TwoCopiesTests(unittest.TestCase):
    """One settings folder can serve two copies of Eustace (an older one from pip beside a new one). Removing one
    leaves the other its way in, and a folder of source code removes nothing at all."""

    def test_a_source_folder_uninstalls_nothing(self):
        with _patched() as p, mock.patch.object(install.startcmd, "_is_installed", lambda: False):
            self.assertEqual(install.uninstall._uninstall(["--uninstall", "--yes"]), 1)
            self.assertEqual((p.removed, p.popen.call_count, p.asked), ([], 0, []))
            self.assertIn("folder of source code", p.out.getvalue())

    def test_lines_that_start_another_python_that_is_still_there_are_the_other_copys(self):
        other = os.path.realpath(sys.executable)
        with mock.patch.object(sys, "executable", os.path.join(tempfile.gettempdir(), "this", "python.exe")):
            for line, expected in ((f'"{other}" -P -m eustace %*', True),
                                   (f"function eustace {{ & '{other}' -P -m eustace @args }}", True),
                                   (f'"{sys.executable}" -P -m eustace %*', False),          # this copy's own
                                   (r'"C:\Gone\python.exe" -P -m eustace --fix %*', False),  # a Python that is gone: stale, ours to clear
                                   ("echo nothing of the kind", False)):
                self.assertEqual(install.startcmd._another_installs(line), expected, line)

    def test_pythonw_beside_this_python_is_this_copy(self):
        # the installer's removal runs under pythonw.exe; the shortcuts and fix.cmd name python.exe in the same folder
        python = os.path.realpath(sys.executable)
        with mock.patch.object(sys, "executable", os.path.join(os.path.dirname(python), "pythonw.exe")):
            self.assertFalse(install.startcmd._another_python(python))
            self.assertFalse(install.startcmd._another_installs(f'"{python}" -P -m eustace --fix %*'))
            self.assertFalse(install.startcmd._another_python(None))

    def test_the_typed_command_and_fix_file_of_another_copy_stay(self):
        other = os.path.realpath(sys.executable)
        with tempfile.TemporaryDirectory() as home, mock.patch.object(install.update, "_UPDATE_HOME", home), \
                mock.patch.object(sys, "executable", os.path.join(home, "this", "python.exe")), \
                mock.patch.object(install.startcmd, "_user_path_set", lambda folder, where: True) as _:
            os.makedirs(os.path.join(home, "bin"))
            shim, fix = os.path.join(home, "bin", "eustace.cmd"), os.path.join(home, "fix.cmd")
            for path, line in ((shim, f'@echo off\r\n"{other}" -P -m eustace %*\r\n'),
                               (fix, f'@echo off\r\n"{other}" -P -m eustace --fix %*\r\n')):
                with open(path, "w", encoding="ascii", newline="") as f:
                    f.write(line)
            with open(os.path.join(home, "start.json"), "w", encoding="utf-8") as f:
                json.dump({"python": other, "kind": "cmd", "profiles": []}, f)
            with mock.patch.object(install.startcmd, "_start_shells", lambda: []):
                self.assertEqual(install.startcmd._remove_start_command([]), [])
            self.assertFalse(install.doctor._remove_rescue())
            self.assertTrue(all(map(os.path.isfile, (shim, fix, os.path.join(home, "start.json")))))
            # the same files once they name this copy: removed as before
            for path in (shim, fix):
                with open(path, "w", encoding="ascii", newline="") as f:
                    f.write(f'@echo off\r\n"{sys.executable}" -P -m eustace %*\r\n')
            with open(os.path.join(home, "start.json"), "w", encoding="utf-8") as f:
                json.dump({"python": sys.executable, "kind": "cmd", "profiles": []}, f)
            with mock.patch.object(install.startcmd, "_start_shells", lambda: []):
                self.assertEqual(len(install.startcmd._remove_start_command()), 1)
            self.assertTrue(install.doctor._remove_rescue())
            self.assertFalse(any(map(os.path.exists, (shim, fix, os.path.join(home, "start.json")))))

    def test_a_profile_function_of_another_copy_stays(self):
        other = os.path.realpath(sys.executable)
        with tempfile.TemporaryDirectory() as home:
            profile = os.path.join(home, "profile.ps1")
            block = (f"{install.startcmd._START_BLOCK_BEGIN} x\r\nfunction eustace {{ & '{other}' -P -m eustace @args }}\r\n"
                     f"{install.startcmd._START_BLOCK_END}\r\n")
            with open(profile, "w", encoding="ascii", newline="") as f:
                f.write("Set-Alias ll ls\r\n" + block)
            with mock.patch.object(sys, "executable", os.path.join(home, "this", "python.exe")):
                self.assertFalse(install.startcmd._remove_start_block(profile, ours_only=True))
                self.assertIn("function eustace", install.startcmd._read_profile(profile)[0])
            with mock.patch.object(sys, "executable", other):   # this copy's own
                self.assertTrue(install.startcmd._remove_start_block(profile, ours_only=True))
            self.assertNotIn("function eustace", install.startcmd._read_profile(profile)[0])

    def test_a_shortcut_that_starts_another_copy_stays_and_ours_goes(self):
        other = os.path.realpath(sys.executable)
        with tempfile.TemporaryDirectory() as home:
            links = {os.path.join(home, "Desktop", "Eustace.lnk"): other,
                     os.path.join(home, "Start", "Eustace.lnk"): os.path.join(home, "this", "python.exe")}
            for path in links:
                os.makedirs(os.path.dirname(path))
                open(path, "wb").close()
            read = lambda path: {"program": links[path], "arguments": install.shortcut.SHORTCUT_ARGUMENTS, "folder": ""}
            with mock.patch.object(install.shortcut, "_read_link", read), \
                    mock.patch.object(install.shortcut, "_shortcut_paths", lambda: [("your desktop", p) if "Desktop" in p else ("the Start menu", p) for p in links]), \
                    mock.patch.object(install.shortcut, "_fix_shortcut_path", lambda: ""), \
                    mock.patch.object(install.shortcut, "_tell_windows", lambda: None), \
                    mock.patch.object(sys, "executable", os.path.join(home, "this", "python.exe")):
                removed = install.shortcut._remove_shortcuts(ours_only=True)
                self.assertEqual(len(removed), 1)
                self.assertEqual([os.path.exists(p) for p in links], [True, False])
                install.shortcut._remove_shortcuts()   # --remove-shortcut: the person asked, so every one of Eustace's goes
                self.assertEqual([os.path.exists(p) for p in links], [False, False])


class InstalledAgainTests(unittest.TestCase):
    """Uninstall, then install again: the first start is a first start, and puts the shortcut back."""

    def test_the_uninstall_forgets_that_a_shortcut_was_made_and_remove_shortcut_does_not(self):
        with _patched() as p, mock.patch.object(install.startcmd, "_on_windows", lambda: True), \
                mock.patch.object(install.shortcut, "_remove_shortcuts", lambda ours_only=False: []), \
                mock.patch.object(install.doctor, "_remove_rescue", lambda: False), \
                mock.patch.object(install.uninstall, "_unlist", lambda: False):
            install.shortcut._mark(write=True)
            self.assertTrue(install.shortcut._mark())
            install.shortcut._remove_shortcut_command()
            self.assertTrue(install.shortcut._mark())    # taken away on purpose: never made again by itself
            self.assertEqual(install.uninstall._uninstall(["--uninstall", "--yes"]), 0)
            self.assertFalse(install.shortcut._mark())   # installed again, the first start makes it

    def test_a_first_start_that_could_not_write_a_shortcut_tries_again_next_time(self):
        with _patched(), mock.patch.object(install.startcmd, "_on_windows", lambda: True):
            with mock.patch.object(install.shortcut, "_make_shortcuts", lambda only_existing=False: ([], ["Could not write"])), \
                    self.assertLogs(install.font._LOG, "WARNING"):
                install.shortcut._ensure_shortcuts()
            self.assertFalse(install.shortcut._mark())
            seen = []
            with mock.patch.object(install.shortcut, "_make_shortcuts", lambda only_existing=False: (seen.append(only_existing) or ["your desktop"], [])):
                install.shortcut._ensure_shortcuts()
            self.assertEqual(seen, [False])
            self.assertTrue(install.shortcut._mark())


if __name__ == "__main__":
    unittest.main()
