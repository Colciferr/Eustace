"""Install-Eustace.cmd (installer/install_file.py): the install block as one file to double-click, for PCs that
let no .msi run and people who will not paste into PowerShell. What a double click does on a real PC is checked
by the "handover" and "constrained-language" jobs in .github/workflows/test.yml; here, that the file is the
block and nothing more, and that the few batch lines in front of it cannot go wrong on a path or a policy."""

import importlib.util
import os
import re
import subprocess
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load():
    spec = importlib.util.spec_from_file_location("install_file", os.path.join(REPO, "installer", "install_file.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _block() -> str:
    with open(os.path.join(REPO, "install-block.ps1"), "rb") as f:
        return f.read().decode("ascii").replace("\r\n", "\n")


class FileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.make = _load()
        with tempfile.TemporaryDirectory() as folder:
            out = cls.make.write(os.path.join(folder, "new folder", cls.make.NAME))
            with open(out, "rb") as f:
                cls.raw = f.read()
        cls.text = cls.raw.decode("ascii")   # anything outside ASCII fails here
        cls.head, cls.block = cls.text.split("\r\n::BLOCK\r\n")   # exactly one such line, or this fails

    def test_what_follows_the_mark_is_the_install_block_unchanged(self):
        self.assertEqual(self.block.replace("\r\n", "\n"), _block())
        self.assertEqual(self.make.NAME, "Install-Eustace.cmd")

    def test_every_line_ends_the_windows_way(self):
        # cmd.exe misreads batch files with bare line feeds
        self.assertNotRegex(self.text, r"(?<!\r)\n")
        self.assertNotIn("\r\r", self.text)
        self.assertTrue(self.text.endswith("}\r\n\r\n"))   # the block ends with an empty line, as in its own file

    def test_powershell_finds_the_block_the_way_this_test_did(self):
        # the pattern in the file's own command, used here on the file's own text: the second part is the block
        pattern = re.search(r"-split '([^']+)', 2\)\[1\]", self.head).group(1)
        self.assertEqual(pattern, r"\r?\n::BLOCK\r?\n")
        parts = re.split(pattern, self.text, maxsplit=1)
        self.assertEqual(len(parts), 2)
        self.assertTrue(parts[1].startswith("& {\r\n"))
        self.assertEqual(len(re.findall(pattern, self.text)), 1)

    def test_the_batch_lines_only_hand_the_block_to_the_powershell_that_is_part_of_windows(self):
        lines = [line for line in self.head.split("\r\n") if not line.startswith("rem ")]
        self.assertEqual(lines[0], "@echo off")
        self.assertEqual(lines[-1], "exit /b 0")   # cmd.exe never reads on into the block
        started = [line for line in lines if ".exe" in line]
        self.assertEqual(len(started), 1)
        run = started[0]
        self.assertTrue(run.startswith('"%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -NoLogo -NoProfile -Command "'))
        # as a command, like pasted lines: a script file would be refused where the execution policy says so,
        # and the block is not written out as one
        for word in ("-File", "-ExecutionPolicy", "-EncodedCommand", "Bypass", ".ps1", "%TEMP%", "curl", "http"):
            self.assertNotIn(word, "\r\n".join(lines), word)
        # the file's own path reaches PowerShell through the environment, in quotes on the way in, so a folder
        # with a space, a quote mark or an ampersand in its name is read as it is
        self.assertIn('set "EUSTACE_INSTALL_FILE=%~f0"', lines)
        self.assertIn("-LiteralPath $env:EUSTACE_INSTALL_FILE", run)
        command = run[run.index('-Command "') + len('-Command "'):-1]
        self.assertTrue(run.endswith('"'))
        for special in '"%^!':
            self.assertNotIn(special, command, special)   # nothing cmd.exe would read its own way
        # no .NET call, no cast, no New-Object: all of it is allowed in Constrained Language Mode
        self.assertNotRegex(command, r"\[[A-Za-z.]+\]|::[A-Za-z]+\(|New-Object|Add-Type")

    def test_the_window_stays_until_a_key_is_pressed(self):
        self.assertLess(self.head.index("powershell.exe"), self.head.index("pause"))
        self.assertLess(self.head.index("pause"), self.head.index("exit /b 0"))

    def test_the_block_says_again_the_way_it_was_started(self):
        block = _block()
        self.assertIn('$again = "Paste the lines again"', block)
        self.assertIn('if ($env:EUSTACE_INSTALL_FILE) { $again = "Double-click the install file again"; $given = "this file"; Remove-Item Env:EUSTACE_INSTALL_FILE }', block)
        # the name is taken away before anything is started, so Eustace and what it runs never see it
        self.assertLess(block.index("Remove-Item Env:EUSTACE_INSTALL_FILE"), block.index("function Say"))
        said = "\n".join(line for line in block.splitlines() if not line.lstrip().startswith("#"))
        self.assertEqual(len(re.findall(r"(?i)paste (the|these) lines", said)), 1)   # every other "again" goes through $again
        self.assertEqual(len(re.findall(r"\$\{?again\}?", said)), 6)   # set twice, said four times

    def test_a_block_that_would_break_the_file_is_refused(self):
        with self.assertRaises(ValueError):
            self.make.text("& {\n  'caf\u00e9'\n}\n")
        with self.assertRaises(ValueError):
            self.make.text("& {\n::BLOCK\n}\n")
        self.assertEqual(self.make.text("& {\r\n}\r\n"), self.make.text("& {\n}\n"))   # a Windows checkout of the block

    def test_the_tested_file_is_the_released_file(self):
        with open(os.path.join(REPO, ".github", "workflows", "test.yml"), encoding="utf-8") as f:
            tests = f.read()
        with open(os.path.join(REPO, ".github", "workflows", "publish.yml"), encoding="utf-8") as f:
            publish = f.read()
        handover = tests[tests.index("\n  handover:"):tests.index("\n  signed-code-only:")]
        self.assertIn("installer\\install_file.py", handover)
        self.assertIn("name: install-file", handover)
        release = publish[publish.index("\n  release:"):publish.index("\n  installs-from-pypi:")]
        self.assertIn("name: install-file", release)
        self.assertIn('"Install-Eustace.cmd"', release)
        self.assertNotIn("install_file.py", publish)   # the release makes no second copy of its own

    def test_cmd_and_powershell_run_it(self):
        if os.name != "nt":
            self.skipTest("needs cmd.exe and Windows PowerShell")
        with tempfile.TemporaryDirectory() as folder:
            # a stand-in block, so that nothing is installed: it says how it was started and what it was given
            stand_in = ('& {\n  "RAN " + $ExecutionContext.SessionState.LanguageMode\n'
                        '  "FILE " + (Split-Path $env:EUSTACE_INSTALL_FILE -Leaf)\n}\n')
            out = os.path.join(folder, "O'Brien & sons (new)", self.make.NAME)
            os.makedirs(os.path.dirname(out))
            with open(out, "w", encoding="ascii", newline="") as f:
                f.write(self.make.text(stand_in))
            # started the way a double click starts it: cmd.exe is given the path in quotes
            done = subprocess.run(f'cmd.exe /d /s /c ""{out}""', stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  timeout=120, cwd=folder)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("RAN ", done.stdout)
        self.assertIn("FILE Install-Eustace.cmd", done.stdout)
        self.assertIn("You can close this window.", done.stdout)
        self.assertEqual(done.stderr.strip(), "")


if __name__ == "__main__":
    unittest.main()
