"""3.10.0: Eustace never starts a starter program.

pip makes a small .exe for every command a package brings (eustace.exe, pipx.exe, pip.exe). Nobody signs them, and
application control on some PCs refuses to run them while Python itself, which is signed, runs. A refusal is an
error on the user's screen and a line in the PC's security log, and a PC that ran them yesterday can refuse them
today. So no part of Eustace may start one, not even to find out whether it would run, and nothing a user is told
to type may rest on one. These tests are the list of everything Eustace starts; a new entry has to be a program
that its maker signs (Python, PowerShell, cmd, Edge, clip) or one the user chose (git), reached by a full path."""
import codecs
import contextlib
import os
import re
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from _harness import REPO, owner
from eustace import install, toolset

PYTHON = "C:\\envs\\eustace\\Scripts\\python.exe"
if os.name != "nt":   # .cmd files are written in the console's code page, an encoding only Windows has by that name
    codecs.register(lambda name: codecs.lookup("cp437") if name == "oem" else None)

# Every place the program starts another program: (file, what is started). When this list has to change, the new
# program must be one application control lets through wherever Python runs; see the top of this file.
STARTED = {
    ("eustace/install/doctor.py", "sys.executable"),          # a second Eustace, to see that all of it loads
    ("eustace/install/doctor.py", "pip"),                     # python -m pip, to fetch a library that is missing
    ("eustace/install/handover.py", "clip"),                  # System32\clip.exe, by full path
    ("eustace/install/startcmd.py", "argv + "),               # eustace.cmd through cmd.exe (see RunsThisVersionTests)
    ("eustace/install/startcmd.py", "shell"),                 # PowerShell, by full path
    ("eustace/install/startcmd.py", "base"),                  # the Python pipx runs under
    ("eustace/install/update.py", "edge"),                    # Edge, by full path, to say that an update failed when the
                                                              # window that showed the update was closed meanwhile
    ("eustace/install/uninstall.py", "command"),              # in the uninstall window: python -m pipx, or python -m pip
    ("eustace/install/uninstall.py", "command[0]"),           # the uninstall window itself: that same Python
    ("eustace/install/uninstall.py", "clean"),                # after that window: System32 cmd.exe and ping.exe, by full path,
                                                              # to delete the Python the install block fetched
    ("eustace/install/uninstall.py", "msiexec"),              # Windows Installer, by full path, for an install it made
    ("eustace/install/update.py", "cmd"),                     # the update window of such an install: cmd.exe, by full path
    ("eustace/install/update.py", "step"),                    # in the update window: python -m pip
    ("eustace/install/update.py", "sys.executable"),          # the update window, pip's list of releases, --post-update
    ("eustace/install/update.py", "git"),                     # the user's own git, by full path; a download when it fails
    ("eustace/toolset/textio.py", "shell"),                   # PowerShell, by full path
    ("eustace/ui/window_view.py", "edge"),                    # Microsoft Edge, by full path
}
_START_RE = re.compile(r"subprocess\.(?:run|Popen|call|check_output|check_call)\(\s*\[?\s*([A-Za-z_][\w.]*(?:\[\d+\])?(?: \+ )?)")
_OTHER_WAYS_RE = re.compile(r"\bos\.(?:system|popen|spawn\w*|exec[lv]\w*)\(|\bShellExecute|\bCreateProcess|\bWinExec\b")


def _sources():
    for folder, _, files in os.walk(os.path.join(REPO, "eustace")):
        for name in files:
            if name.endswith(".py"):
                path = os.path.join(folder, name)
                with open(path, encoding="utf-8") as f:
                    yield os.path.relpath(path, REPO).replace(os.sep, "/"), f.read()
    with open(os.path.join(REPO, "cli.py"), encoding="utf-8") as f:
        yield "cli.py", f.read()


class EverythingEustaceStartsTests(unittest.TestCase):
    def test_the_list_of_programs_eustace_starts_is_this_one(self):
        found = {(name, started) for name, text in _sources() for started in _START_RE.findall(text)}
        self.assertEqual(found, STARTED, "Eustace starts a program this test does not list (or no longer starts one "
                                         "it does). Read the top of tests/test_no_launchers.py before changing the list.")

    def test_programs_are_started_in_no_other_way(self):
        for name, text in _sources():
            code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
            self.assertIsNone(_OTHER_WAYS_RE.search(code), name)

    def test_no_starter_program_is_named_as_something_to_run(self):
        # eustace.exe and pipx.exe are named in comments and messages, and looked for as files; pip.exe never
        for name, text in _sources():
            self.assertNotRegex(text, r"(?i)\[\s*[\"'](?:pip|pip3|pipx|eustace)(?:\.exe)?[\"']", name)
            for line in text.splitlines():
                if re.search(r"(?i)\b(?:eustace|pipx)\.exe\b", line) and "subprocess" in line:
                    self.fail(f"{name}: {line.strip()}")

    def test_the_install_block_reaches_pipx_and_eustace_through_python_only(self):
        with open(os.path.join(REPO, "install-block.ps1"), encoding="utf-8") as f:
            lines = [line for line in f.read().splitlines() if not line.lstrip().startswith("#")]
        for line in lines:
            code = re.sub(r"\s#\s.*$", "", line)
            self.assertNotRegex(code, r"(?i)\b(?:pipx|pip|pip3|eustace)\.exe\b", line.strip())
            self.assertNotRegex(code, r"(?i)(?:^|[;{(|&])\s*(?:pipx|pip|pip3|eustace)\s", line.strip())
            self.assertNotIn("ensurepath", code, "it puts the folders of pipx.exe and eustace.exe on the PATH")

    def test_nothing_the_user_is_told_to_type_is_bare_pipx(self):
        for name, text in _sources():
            for found in re.finditer(r"run:\s+(pipx|pip)\s", text):
                self.fail(f"{name}: tells the user to type {found.group(0)!r}, which is {found.group(1)}.exe")


class ProbeNeverStartsAnExeTests(unittest.TestCase):
    def test_the_check_names_an_exe_and_does_not_run_it(self):
        probe = install.startcmd._START_PROBE
        named = probe.index("$c.Definition -like '*.exe'")
        self.assertLess(named, probe.index("& eustace --version"))
        # the run is the other branch of that test
        self.assertRegex(probe, r"\{ 'EUSTACE-PROBE launcher=yes' \} else \{ try \{ & eustace --version")
        self.assertNotIn('"', probe)
        self.assertEqual(probe.count("{"), probe.count("}"))

    def test_an_exe_is_reported_as_one_and_never_as_working(self):
        out = b"EUSTACE-PROBE kind=Application\r\nEUSTACE-PROBE source=C:\\bin\\eustace.exe\r\nEUSTACE-PROBE launcher=yes\r\n"
        with mock.patch.object(subprocess, "run", lambda argv, **kw: NS(stdout=out, stderr=b"", returncode=0)), \
                mock.patch.object(install.startcmd, "_new_window_path", lambda: "C:\\fresh"), \
                mock.patch.object(install.update, "_quiet_cwd", tempfile.gettempdir):
            found = install.startcmd._probe_start("powershell.exe")
        self.assertEqual((found["launcher"], found["works"], found["out"]), (True, False, []))
        line = install.startcmd._describe_probe("Windows PowerShell", found)
        self.assertIn("C:\\bin\\eustace.exe, a starter program", line)
        self.assertIn("Eustace does not use it", line)

    @unittest.skipUnless(os.name == "nt", "needs Windows PowerShell")
    def test_real_powershell_does_not_start_an_exe_named_eustace(self):
        # an eustace.exe that would leave a file behind if anything started it: a copy of cmd.exe cannot, so the
        # copy is of whoami.exe and the proof is that nothing of its output comes back
        with tempfile.TemporaryDirectory() as folder:
            system = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
            with open(os.path.join(system, "whoami.exe"), "rb") as f, open(os.path.join(folder, "eustace.exe"), "wb") as g:
                g.write(f.read())
            with mock.patch.object(install.startcmd, "_new_window_path", lambda: folder + ";" + system):
                found = install.startcmd._probe_start(install.startcmd._start_shells()[0][1])
        self.assertEqual((found["kind"], found["launcher"], found["out"], found["works"]), ("Application", True, [], False), found)
        self.assertTrue(found["source"].lower().endswith("eustace.exe"))


@contextlib.contextmanager
def _environment(commands=("pip", "pip3", "eustace", "Odd Name"), with_exe=("pip", "pip3", "eustace", "Odd Name", "python")):
    """An environment's Scripts folder with starter programs in it, and a settings folder of its own."""
    with tempfile.TemporaryDirectory() as home, contextlib.ExitStack() as stack:
        scripts = os.path.join(home, "env", "Scripts")
        os.makedirs(scripts)
        for name in with_exe:
            open(os.path.join(scripts, name + ".exe"), "wb").close()
        python = os.path.join(scripts, "python.exe")
        entries = lambda group=None, name=None: [NS(name=c) for c in commands] if group == "console_scripts" else []   # noqa: E731
        import importlib.metadata
        stack.enter_context(mock.patch.object(importlib.metadata, "entry_points", entries))
        stack.enter_context(mock.patch.object(owner("_UPDATE_HOME"), "_UPDATE_HOME", os.path.join(home, ".eustace")))
        stack.enter_context(mock.patch.object(install.startcmd, "_on_windows", lambda: True))
        stack.enter_context(mock.patch.object(sys, "executable", python))
        stack.enter_context(mock.patch.object(sys, "prefix", os.path.join(home, "env")))
        stack.enter_context(mock.patch.object(sys, "base_prefix", os.path.join(home, "base")))
        stack.enter_context(mock.patch.dict(install.startcmd._SHELL_SHIMS, {"done": False}))
        yield NS(home=home, scripts=scripts, python=python, shims=os.path.join(home, ".eustace", "shell-bin"))


class ShellCommandTests(unittest.TestCase):
    """A command Eustace runs has this Python's folder on its PATH, and pip.exe is in that folder."""

    def test_every_command_with_a_starter_exe_gets_a_cmd_file_ahead_of_it_on_the_path(self):
        with _environment() as pc, mock.patch.dict(os.environ, {"PATH": "C:\\other"}):
            env = toolset.textio._shell_env()
            folders = env["PATH"].split(os.pathsep)
            self.assertEqual(folders[:2], [pc.shims, pc.scripts])
            self.assertEqual(sorted(os.listdir(pc.shims)), ["eustace.cmd", "pip.cmd", "pip3.cmd"])   # no odd names, no python.cmd
            with open(os.path.join(pc.shims, "pip.cmd"), newline="") as f:
                text = f.read()
            self.assertTrue(text.startswith(f'@echo off\r\n"{pc.python}" -P -c "'), text)
            self.assertTrue(text.endswith('" %*\r\n'), text)
            self.assertIn("name='pip'", text)
            self.assertNotIn(".exe\" ", text.replace(pc.python, ""))

    def test_the_cmd_file_runs_the_command_it_stands_for(self):
        # the Python inside the file, run for real against this Python's own packaged commands
        with _environment(commands=("pip",)) as pc:
            install.startcmd._ensure_shell_shims()
            with open(os.path.join(pc.shims, "pip.cmd"), newline="") as f:
                code = re.search(r'-P -c "(.+)" %\*', f.read()).group(1)
        real = sys.executable
        done = subprocess.run([real, "-P", "-c", code, "--version"], capture_output=True, text=True, timeout=120,
                              cwd=tempfile.gettempdir())
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.startswith("pip "), done.stdout)

    def test_a_command_that_is_gone_loses_its_file_and_a_second_call_writes_nothing(self):
        with _environment() as pc:
            os.makedirs(pc.shims)
            for stale in ("gone.cmd", "mine.txt"):
                open(os.path.join(pc.shims, stale), "w").close()
            self.assertEqual(install.startcmd._ensure_shell_shims(), pc.shims)
            self.assertEqual(sorted(os.listdir(pc.shims)), ["eustace.cmd", "mine.txt", "pip.cmd", "pip3.cmd"])
            os.remove(os.path.join(pc.shims, "pip.cmd"))
            self.assertEqual(install.startcmd._ensure_shell_shims(), pc.shims)   # once per start
            self.assertFalse(os.path.exists(os.path.join(pc.shims, "pip.cmd")))

    def test_a_python_that_is_no_environment_gets_no_folder(self):
        with _environment() as pc, mock.patch.object(sys, "base_prefix", sys.prefix):
            self.assertEqual(install.startcmd._ensure_shell_shims(), "")
            self.assertFalse(os.path.exists(pc.shims))
            self.assertEqual(toolset.textio._shell_env()["PATH"].split(os.pathsep)[0], pc.scripts)

    def test_a_folder_that_cannot_be_written_never_stops_a_command(self):
        with _environment() as pc, self.assertLogs("eustace", "WARNING"):
            os.makedirs(os.path.dirname(pc.shims))
            open(pc.shims, "w").close()   # a file where the folder would go
            self.assertEqual(install.startcmd._ensure_shell_shims(), "")
            self.assertEqual(toolset.textio._shell_env()["PATH"].split(os.pathsep)[0], pc.scripts)

    def test_uninstall_takes_the_folder_away(self):
        with _environment() as pc, mock.patch.object(install.startcmd, "_start_shells", lambda: []), \
                mock.patch.object(install.startcmd, "_user_path_set", lambda folder, where: False):
            install.startcmd._ensure_shell_shims()
            install.startcmd._remove_start_command()
            self.assertFalse(os.path.exists(pc.shims))


class PipxCommandTests(unittest.TestCase):
    """Typing "pipx" on a PC that refuses pipx.exe: pipx.cmd beside eustace.cmd, through the Python pipx runs under."""
    BASE = "C:\\Python314\\python.exe"

    @contextlib.contextmanager
    def _pc(self, pipx_python):
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.object(owner("_UPDATE_HOME"), "_UPDATE_HOME", home), \
                mock.patch.object(install.startcmd, "_on_windows", lambda: True), \
                mock.patch.object(install.startcmd, "_pipx_python", lambda: pipx_python), \
                mock.patch.object(install.startcmd, "_user_path_set", lambda folder, where: False), \
                mock.patch.object(sys, "executable", PYTHON):
            yield os.path.join(home, "bin")

    def test_a_pipx_install_gets_pipx_cmd_and_uninstall_takes_it_away(self):
        with self._pc(self.BASE) as folder:
            self.assertTrue(install.startcmd._write_shim())
            with open(os.path.join(folder, "pipx.cmd"), newline="") as f:
                self.assertEqual(f.read(), f'@echo off\r\n"{self.BASE}" -m pipx %*\r\n')
            self.assertTrue(install.startcmd._remove_shim())
            self.assertFalse(os.path.exists(folder))

    def test_any_other_install_gets_none(self):
        with self._pc("") as folder:
            self.assertTrue(install.startcmd._write_shim())
            self.assertEqual(os.listdir(folder), ["eustace.cmd"])

    def test_the_python_pipx_runs_under_is_asked_and_only_for_a_pipx_environment(self):
        with tempfile.TemporaryDirectory() as prefix:
            base = os.path.join(prefix, "base-python.exe")
            open(base, "w").close()
            asked = []

            def run(argv, **kwargs):
                asked.append(argv)
                return NS(returncode=0 if self.loads else 1)
            with mock.patch.object(sys, "prefix", prefix), mock.patch.object(sys, "_base_executable", base, create=True), \
                    mock.patch.object(sys, "executable", PYTHON), mock.patch.object(subprocess, "run", run), \
                    mock.patch.object(install.update, "_quiet_cwd", tempfile.gettempdir):
                self.loads = True
                self.assertEqual(install.startcmd._pipx_python(), "")       # not a pipx environment
                self.assertEqual(asked, [])
                open(os.path.join(prefix, "pipx_metadata.json"), "w").close()
                self.assertEqual(install.startcmd._pipx_python(), base)
                self.assertEqual(asked, [[base, "-c", "import pipx"]])
                self.loads = False
                self.assertEqual(install.startcmd._pipx_python(), "")       # pipx lives somewhere else


if __name__ == "__main__":
    unittest.main()
