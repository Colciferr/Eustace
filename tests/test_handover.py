"""The install block (install-block.ps1) and "eustace --handover", which prints it. What the block does on a
real PC is checked by the "handover" job in .github/workflows/test.yml; here, the properties that keep pasted
text from harming the window it is pasted into, and the command that hands it out."""
import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest import mock

import _harness  # noqa: F401  (puts the repository on the module path and loads the program)
from eustace import install

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _block() -> str:
    with open(os.path.join(REPO, "install-block.ps1"), "rb") as f:
        # anything outside ASCII fails here; a Windows checkout may have given the file Windows line ends
        return f.read().decode("ascii").replace("\r\n", "\n")


class BlockTextTests(unittest.TestCase):
    """Pasted text runs in the user's own PowerShell window, so it must leave that window as it found it."""

    def setUp(self):
        self.text = _block()
        self.code = "\n".join(re.sub(r'"[^"\n]*"', '""', line) for line in self.text.splitlines()
                              if not line.lstrip().startswith("#"))  # without strings and comments

    def test_it_is_one_script_block_so_nothing_it_defines_outlives_it(self):
        self.assertTrue(self.text.startswith("& {\n"))
        self.assertEqual(self.text.rstrip("\n").splitlines()[-1], "}")
        self.assertEqual(self.code.count("{"), self.code.count("}"))
        for scope in ("$script:", "$global:", "function global:", "Set-Variable", "Set-Location", "cd "):
            self.assertNotIn(scope, self.code, scope)
        # pip's settings are read (a person's own stand) and never set
        self.assertIsNone(re.search(r"\$env:PIP_\w*\s*=", self.code))

    def test_it_never_closes_the_window_it_was_pasted_into(self):
        self.assertIsNone(re.search(r"(?<![\w-])exit\b", self.code))
        self.assertNotIn("Stop-Process", self.code)
        self.assertNotIn('$ErrorActionPreference = "Stop"', self.text)

    def test_it_uses_nothing_constrained_language_mode_refuses(self):
        # Managed PCs run pasted PowerShell in Constrained Language Mode: cmdlets, core types and property reads
        # only. The CI job constrained-language runs the block there; this names the usual offenders early.
        for refused in ("[pscustomobject]", "New-Object", "Add-Type", "[Environment]::", "[IO.", "[System.",
                        ".WaitForExit(", ".Kill(", "::new("):
            self.assertNotIn(refused.lower(), self.code.lower(), refused)
        # the one .NET call left sets TLS 1.2 for old Windows, inside try/catch: refused there, harmlessly
        calls = [c for c in re.findall(r"\[([A-Za-z.]+)\]::", self.code) if c.lower() not in ("regex", "version")]
        self.assertEqual(set(calls), {"Net.ServicePointManager"})
        for line in self.code.splitlines():
            if "ServicePointManager" in line:
                self.assertRegex(line, r"try \{ \[Net\.ServicePointManager\].*\} catch \{ \}")

    def test_the_one_change_to_the_windows_environment_is_the_path_after_installing_python(self):
        assigned = re.findall(r"\$env:(\w+)\s*=", self.code)
        # pipx's setting is put back as it was after each step (see the next test)
        self.assertEqual(assigned, ["PIPX_DISABLE_SHARED_LIBS_AUTO_UPGRADE"] * 2 + ["PATH"])
        self.assertIn("} finally { $env:PIPX_DISABLE_SHARED_LIBS_AUTO_UPGRADE = $mine }", self.text)

    def test_it_ends_with_an_empty_line(self):
        # a console without PSReadLine waits for one before it runs a block typed over several lines
        self.assertTrue(self.text.endswith("}\n\n"))

    def test_every_give_up_is_followed_by_leaving_the_block(self):
        lines = self.text.splitlines()
        calls = [i for i, line in enumerate(lines) if "Give-Up " in line and "function Give-Up" not in line]
        self.assertGreaterEqual(len(calls), 4)
        for i in calls:
            self.assertTrue("return" in lines[i] or lines[i + 1].strip() == "return", lines[i])

    def test_no_tabs_and_no_line_that_only_fits_a_very_wide_message(self):
        self.assertNotIn("\t", self.text)
        self.assertLessEqual(max(len(line) for line in self.text.splitlines()), 200)

    def test_eustace_is_checked_and_started_through_python_and_never_through_the_exe(self):
        self.assertNotIn("eustace.exe", self.text)
        self.assertIn("& $run -P -m eustace --version", self.text)
        self.assertEqual(self.text.rstrip("\n").splitlines()[-2].strip(), "& $run -P -m eustace")
        self.assertNotIn("ensurepath", self.text)  # the first start sets up the typed command itself

    def test_pips_patience_is_given_as_arguments_to_both_installs(self):
        self.assertIn('$net = "--timeout 180 --retries 10"', self.text)
        self.assertIn('"-m pip install --user --disable-pip-version-check $net pipx" 10', self.text)
        # one argument: a value that starts with -- would otherwise be read as another option
        self.assertEqual(self.text.count('`"--pip-args=$net`" eustace"'), 2)  # install, upgrade

    def test_no_step_is_silent_or_without_an_end(self):
        # a person watching "Getting pipx..." for five minutes cannot tell a slow network from a hang
        self.assertNotIn("--quiet", self.text)
        self.assertIn("so far.", self.text)
        self.assertIn("Wait-Process -InputObject $p -Timeout 20", self.text)
        self.assertIn("taskkill.exe", self.text)
        steps = re.findall(r'\bStep "[^\n]*?(?:"|\$install) (\d+)\)?\)?(?: \{| \| Out-Null)?$', self.text, re.M)
        self.assertEqual(steps, ["10", "30", "30"])  # minutes: pipx, update, install
        self.assertEqual(self.text.count("& $py -m"), 4)  # the four that only ask pipx a question
        self.assertIn("It had not finished in the time allowed and was stopped", self.text)
        # a dropped download is tried again without the person pasting anything, and only a dropped download
        self.assertIn('if ((Cause) -in "stopped", "nothing", "certificate") { break }', self.text)
        # the first try does without pipx's download of pip, which a filtered network refused on a real PC; and
        # the command pipx echoes ("--timeout 180") is not taken for a network that timed out
        self.assertIn('$env:PIPX_DISABLE_SHARED_LIBS_AUTO_UPGRADE = if ($try -eq 2) { "1" } else { $fetch }', self.text)
        # a Python whose own pip is older than pipx accepts: pipx's shared folder, left holding that pip, is
        # removed and the next try lets pipx download one (seen on a real PC: three tries, the same refusal)
        self.assertIn('-match "must be at\\s+least\\s+version"', self.text)
        self.assertIn("PIPX_SHARED_LIBS", self.text)
        self.assertLess(self.text.index("PIPX_SHARED_LIBS"), self.text.index('$fetch = "0"'))
        self.assertNotIn("|Timeout|", self.text)
        self.assertIn("PIPX_LOG_DIR", self.text)
        self.assertIn("foreach ($try in 2, 3, 4)", self.text)
        # what a stopped install leaves behind is cleared before the next try, or pipx refuses to install over it
        self.assertLess(self.text.index('-not (Test-Path (Join-Path $half "pipx_metadata.json"))'), self.text.index("$install 30"))

    def test_it_installs_for_the_python_it_found_and_with_no_admin_rights(self):
        self.assertIn('pipx install --force --python `"$py`"', self.text)
        self.assertIn("--scope user", self.text)
        self.assertNotIn("RunAs", self.text)

    def test_a_working_eustace_is_updated_in_place_and_only_a_missing_or_broken_one_is_replaced(self):
        # "pipx install --force" deletes the install before it downloads: on a network that then fails, a
        # person who pasted the lines a second time would be left with nothing
        self.assertIn('$install = "-m pipx install --force', self.text)
        update, install = self.text.index("-m pipx upgrade"), self.text.index("} elseif (-not (Step")
        check = self.text.index('if ($have -match "^Eustace v")')
        self.assertLess(check, update)
        self.assertLess(update, install)
        self.assertLess(install, self.text.index("$install 30"))
        # asked through cli: installs from before 2.6.0 have no eustace module
        self.assertIn("& $run -P -m cli --version", self.text)
        self.assertIn("is still installed and unchanged", self.text)

    def test_any_python_from_3_11_up_to_the_newest_the_tests_run_on_counts(self):
        self.assertIn('$_.V -ge [version]"3.11"', self.text)
        # the ceiling is the newest Python the unit tests run on: raise both together
        with open(os.path.join(REPO, ".github", "workflows", "test.yml"), encoding="utf-8") as f:
            matrices = re.findall(r"python: \[([^\]]+)\]", f.read())
        newest = max(tuple(int(n) for n in v.strip(" '\"").split(".")) for matrix in matrices for v in matrix.split(","))
        ceiling = "%d.%d" % newest
        self.assertIn(f'$_.V -gt [version]"{ceiling}"', self.text)
        self.assertIn(f'$_.V -le [version]"{ceiling}"', self.text)

    def test_the_microsoft_store_python_is_never_chosen(self):
        self.assertIn(r'$_.P -notmatch "\\WindowsApps\\"', self.text)

    def test_a_python_newer_than_the_ceiling_is_used_only_when_none_could_be_fetched(self):
        self.assertLess(self.text.index("if (Unpack-Python)"), self.text.index("if (-not $python -and $state.newer)"))
        self.assertLess(self.text.index("if (-not $python -and $state.newer)"), self.text.index('$wargs = "install -e --id Python.Python.'))
        self.assertIn("which is newer than Eustace has been tested with", self.text)

    def test_only_a_signature_windows_calls_valid_is_accepted(self):
        self.assertIn('"$($signed.Status)" -ne "Valid" -or', self.text)
        self.assertNotIn('"NotSigned", "HashMismatch"', self.text)

    def test_python_is_unpacked_before_any_installer_is_tried_and_one_series_is_named_throughout(self):
        # locked-down PCs refuse the python.org installer ("Bad Image ... 0xc0e90002") but run a signed python.exe
        self.assertLess(self.text.index("if (Unpack-Python)"), self.text.index('$wargs = "install -e --id Python.Python.'))
        self.assertIn("-not $state.blocked -and (Get-Command winget", self.text)  # a refused Python is not installed twice
        self.assertIn('-notmatch "O=Python Software Foundation"', self.text)
        # the series winget is asked for is the one that is unpacked, pinned, and looked for in the list of releases
        series = re.search(r"--id Python\.Python\.([\d.]+) ", self.text).group(1)
        pinned = re.search(r'\$release = "([\d.]+)"', self.text).group(1)
        self.assertTrue(pinned.startswith(series + "."))
        for mine in (f'Python{series.replace(".", "")}-eustace', "^" + series.replace(".", r"\.") + r"\.\d+$",
                     "https://api.nuget.org/v3-flatcontainer", "$env:EUSTACE_PYTHON_FEED",
                     'AMD64 = "python"; ARM64 = "pythonarm64"', "Open the Software Center (Start menu)"):
            self.assertIn(mine, self.text)
        # the folder is one the block already searches, so a second run finds the Python and downloads nothing
        self.assertIn(r"Programs\Python\Python3*\python.exe", self.text)

    def test_the_failures_it_can_name(self):
        for cause in ("CERTIFICATE_VERIFY_FAILED", "timed out", "No matching distribution", "Access is denied"):
            self.assertIn(cause, self.text)
        self.assertIn("Eustace needs Python 3.11 or newer, and this PC has none", self.text)
        self.assertIn("This PC's security rules do not let a Python run from your own folders", self.text)
        self.assertIn("install.log", self.text)
        self.assertIn("Set-Clipboard", self.text)


class HandoverCommandTests(unittest.TestCase):
    def _run(self, text="& {\n}\n\n", clipboard=True):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(install.handover, "_install_block_text", lambda: text), \
                mock.patch.object(install.handover, "_to_clipboard", lambda t: clipboard) as _, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = install.handover._handover_command()
        return code, out.getvalue(), err.getvalue()

    def test_the_block_alone_goes_to_standard_output(self):
        code, out, err = self._run()
        self.assertEqual((code, out), (0, "& {\n}\n\n"))
        self.assertIn("on your clipboard", err)

    def test_without_a_clipboard_it_says_what_to_copy(self):
        _, out, err = self._run(clipboard=False)
        self.assertNotIn("on your clipboard", err)
        self.assertIn("Copy the block above", err)

    def test_a_block_that_does_not_end_its_last_line_is_given_one(self):
        self.assertEqual(self._run(text="& { }")[1], "& { }\n")

    def test_an_install_without_the_file_says_so_and_fails(self):
        code, out, err = self._run(text=None)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("install-block.ps1 is missing", err)

    def test_what_goes_on_the_clipboard_is_the_block_itself(self):
        seen = []
        with mock.patch.object(install.handover, "_install_block_text", lambda: "BLOCK"), \
                mock.patch.object(install.handover, "_to_clipboard", lambda t: seen.append(t) or True), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            install.handover._handover_command()
        self.assertEqual(seen, ["BLOCK"])

    def test_the_clipboard_copy_has_windows_line_ends(self):
        seen = []
        with mock.patch.object(install.handover, "_install_block_text", lambda: "& {\n}\n"), \
                mock.patch.object(install.handover, "_to_clipboard", lambda t: seen.append(t) or True), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            install.handover._handover_command()
        self.assertEqual(seen, ["& {\r\n}\r\n"])


class BlockFileTests(unittest.TestCase):
    def test_a_source_folder_reads_the_file_beside_cli(self):
        with mock.patch.object(install.update, "_share_root", lambda: os.path.join(REPO, "no-such-folder")):
            self.assertEqual(install.handover._install_block_text(), _block())

    def test_an_install_reads_the_shipped_file_first(self):
        with tempfile.TemporaryDirectory() as share:
            with open(os.path.join(share, "install-block.ps1"), "w", newline="") as f:
                f.write("SHIPPED")
            with mock.patch.object(install.update, "_share_root", lambda: share):
                self.assertEqual(install.handover._install_block_text(), "SHIPPED")

    def test_no_file_anywhere_is_none(self):
        with tempfile.TemporaryDirectory() as empty, mock.patch.object(install.update, "_share_root", lambda: empty), \
                mock.patch.object(os.path, "realpath", lambda p: os.path.join(empty, "cli.py")):
            self.assertIsNone(install.handover._install_block_text())

    def test_the_package_ships_it(self):
        with open(os.path.join(REPO, "pyproject.toml"), encoding="utf-8") as f:
            self.assertRegex(f.read(), r'"share/eustace" = \[[^\]]*"install-block\.ps1"')
        with open(os.path.join(REPO, ".github", "workflows", "publish.yml"), encoding="utf-8") as f:
            self.assertIn("install-block.ps1", f.read())  # the release checks the wheel for it


class ClipboardTests(unittest.TestCase):
    def test_clip_is_named_by_its_full_path_and_given_utf16(self):
        seen = {}

        def run(argv, **kwargs):
            seen.update(argv=argv, **kwargs)
            return NS(returncode=0)
        with mock.patch.object(install.startcmd, "_on_windows", lambda: True), mock.patch.object(subprocess, "run", run), \
                mock.patch.dict(os.environ, {"SystemRoot": os.path.join(os.sep, "Windows")}):
            self.assertTrue(install.handover._to_clipboard("& { }"))
        self.assertEqual(seen["argv"], [os.path.join(os.sep, "Windows", "System32", "clip.exe")])
        self.assertEqual(seen["input"].decode("utf-16"), "& { }")
        self.assertTrue(seen["input"].startswith((b"\xff\xfe", b"\xfe\xff")))

    def test_a_clip_that_fails_or_cannot_run_is_false_and_another_system_never_tries(self):
        def broken(argv, **kwargs):
            raise OSError("no clip")
        for run in (broken, lambda argv, **k: NS(returncode=1)):
            with mock.patch.object(install.startcmd, "_on_windows", lambda: True), mock.patch.object(subprocess, "run", run):
                self.assertFalse(install.handover._to_clipboard("x"))
        with mock.patch.object(install.startcmd, "_on_windows", lambda: False), mock.patch.object(subprocess, "run") as run:
            self.assertFalse(install.handover._to_clipboard("x"))
            run.assert_not_called()


class RealCommandTests(unittest.TestCase):
    def test_handover_prints_the_file_and_is_in_the_help(self):
        if os.name != "nt":
            self.skipTest("cli.py imports Windows-only modules")
        done = subprocess.run([sys.executable, "-m", "eustace", "--handover"], cwd=REPO, capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.decode("ascii").replace("\r\n", "\n"), _block())
        done = subprocess.run([sys.executable, "-m", "eustace", "--help"], cwd=REPO, capture_output=True, text=True, timeout=120)
        self.assertIn("--handover", done.stdout)

    def test_powershell_parses_the_block_without_an_error(self):
        if os.name != "nt":
            self.skipTest("needs PowerShell")
        check = ("$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
                 "'install-block.ps1', [ref]$null, [ref]$e); $e | ForEach-Object { $_.Message }; exit $e.Count")
        done = subprocess.run(["powershell", "-NoLogo", "-NoProfile", "-Command", check], cwd=REPO,
                              capture_output=True, text=True, timeout=120)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, ""), done.stderr)


if __name__ == "__main__":
    unittest.main()
