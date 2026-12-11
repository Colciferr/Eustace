"""2.19.1: a script run through run_powershell gets Eustace's own Python, which has the libraries Eustace was
installed with. Before, "python" was whichever one the PC found first, and a script that imported openpyxl failed
with "No module named 'openpyxl'" again and again."""
import os
import sys
import tempfile
import unittest
from unittest import mock

from _harness import RecordingApproval, sandbox
from eustace import install, security, toolset


class ShellEnvTests(unittest.TestCase):
    def test_eustace_python_is_first_on_the_path_and_named(self):
        other = os.path.join(tempfile.gettempdir(), "other-python")
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join([other, os.path.dirname(sys.executable), other])}):
            env = toolset.textio._shell_env()
        folders = env["PATH"].split(os.pathsep)
        self.assertTrue(install.font._same_path(folders[0], os.path.dirname(sys.executable)))
        self.assertEqual(sum(install.font._same_path(f, os.path.dirname(sys.executable)) for f in folders), 1)
        self.assertEqual(folders[1:], [other, other], "the user's own PATH follows, in its order")
        self.assertEqual(env["EUSTACE_PYTHON"], sys.executable)

    def test_exactly_one_path_variable_whatever_its_spelling(self):
        saved = dict(os.environ)
        fake = {k: v for k, v in saved.items() if k.upper() != "PATH"}
        fake["Path"] = "x"
        with mock.patch.object(os, "environ", fake):
            env = toolset.textio._shell_env()
        self.assertEqual([k for k in env if k.upper() == "PATH"], ["Path"])
        self.assertTrue(env["Path"].endswith(os.pathsep + "x"))

    def test_service_keys_stay_out(self):
        with mock.patch.dict(os.environ, {"STARK_API_KEY": "k", "GEMINI_API_KEY": "k"}):
            env = toolset.textio._shell_env()
        self.assertNotIn("STARK_API_KEY", env)
        self.assertNotIn("GEMINI_API_KEY", env)

    def test_virtual_env_follows_eustace_not_the_shell_it_was_started_from(self):
        with mock.patch.dict(os.environ, {"VIRTUAL_ENV": "someone-elses"}):
            with mock.patch.object(sys, "prefix", "venv"), mock.patch.object(sys, "base_prefix", "base"):
                self.assertEqual(toolset.textio._shell_env()["VIRTUAL_ENV"], "venv")
            with mock.patch.object(sys, "prefix", "base"), mock.patch.object(sys, "base_prefix", "base"):
                self.assertNotIn("VIRTUAL_ENV", toolset.textio._shell_env())

    def test_no_known_python_leaves_the_environment_alone(self):
        for exe in ("", None, os.path.join(tempfile.gettempdir(), "no-such-python.exe")):
            with self.subTest(exe=exe), mock.patch.object(sys, "executable", exe):
                env = toolset.textio._shell_env()
                self.assertNotIn("EUSTACE_PYTHON", env)
                self.assertEqual(env.get("PATH"), os.environ.get("PATH"))


class MissingModuleNoteTests(unittest.TestCase):
    def test_nothing_for_ordinary_output(self):
        for out in ("", "Exit code: 0", "ImportError: DLL load failed", "No module named"):
            self.assertEqual(toolset.textio._missing_module_note(out), "")

    def test_library_eustace_has_points_at_its_python(self):
        note = toolset.textio._missing_module_note("ModuleNotFoundError: No module named 'openpyxl'")
        self.assertIn("'openpyxl'", note)
        self.assertIn("$env:EUSTACE_PYTHON", note)
        self.assertIn("openpyxl.styles", toolset.textio._missing_module_note("No module named 'openpyxl.styles'"))
        self.assertIn("$env:EUSTACE_PYTHON", toolset.textio._missing_module_note("No module named 'openpyxl.styles'"))

    def test_library_nobody_has_says_stop(self):
        for out in ("ModuleNotFoundError: No module named 'no_such_library_xyz'",
                    "C:\\Python\\python.exe: No module named no_such_library_xyz"):
            note = toolset.textio._missing_module_note(out)
            self.assertIn("'no_such_library_xyz'", note)
            self.assertIn("fail the same way", note)
            self.assertNotIn("EUSTACE_PYTHON", note)

    def test_odd_names_do_not_raise(self):
        for out in ("No module named '.'", "No module named '..x'", "No module named 'a..b'", "No module named '" + "a" * 5000 + "'"):
            toolset.textio._missing_module_note(out)


@unittest.skipUnless(os.name == "nt" and security.paths._trusted_powershell(), "needs Windows PowerShell")
class RealShellTests(unittest.TestCase):
    """The real thing: a PC whose first "python" is some other one, and a script that needs openpyxl."""

    def run_script(self, body: str, command: str = "python probe.py") -> str:
        with sandbox(approval=RecordingApproval(default=True)) as (ws, home):
            decoy = os.path.join(home, "decoy")
            os.makedirs(decoy)
            with open(os.path.join(decoy, "python.cmd"), "w") as f:
                f.write("@echo WRONG-PYTHON\r\n@exit /b 7\r\n")
            with open(os.path.join(ws, "probe.py"), "w") as f:
                f.write(body)
            with mock.patch.dict(os.environ, {"PATH": decoy + os.pathsep + os.environ["PATH"]}):
                return toolset.textio.run_powershell(command)

    def test_python_in_a_command_is_eustaces_and_has_openpyxl(self):
        out = self.run_script("import sys, openpyxl\nprint('RAN', sys.executable)\n")
        self.assertIn("Exit code: 0", out)
        self.assertNotIn("WRONG-PYTHON", out)
        ran = next(line for line in out.splitlines() if line.startswith("RAN "))[4:].strip()
        self.assertTrue(install.font._same_path(os.path.realpath(ran), os.path.realpath(sys.executable)), out)

    def test_the_variable_runs_the_same_python(self):
        out = self.run_script("import openpyxl\nprint('RAN')\n", "& $env:EUSTACE_PYTHON probe.py")
        self.assertIn("Exit code: 0", out)
        self.assertIn("RAN", out)

    def test_a_library_nobody_has_ends_with_the_note(self):
        out = self.run_script("import no_such_library_xyz\n")
        self.assertIn("No module named 'no_such_library_xyz'", out)
        self.assertIn("fail the same way", out.splitlines()[-1])


if __name__ == "__main__":
    unittest.main()
