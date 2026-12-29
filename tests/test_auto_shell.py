"""Auto mode and the shell: a command runs without a prompt only when it plainly looks things up inside the
working folder. Everything here asks the gate; no command is run."""
import itertools
import os
import unittest
from unittest import mock

from _harness import RecordingApproval, sandbox, output
from eustace import core, security, toolset, ui
from test_hardening import audit
from test_permissions import mode, write_config


def verdict(command: str) -> str:
    return security.permissions.decide("shell", "run_powershell", command=command)[0]


# Each of these ran without a prompt in auto mode on 2.24.2: nothing in them is on the deny-list.
RAN_UNPROMPTED_BEFORE = [
    "'' > tracker.xlsx", "Set-Content report.txt ''", "Move-Item important.docx $env:TEMP", "Copy-Item x.txt budget.xlsx -Force",
    "& ('Rem'+'ove-Item') notes.txt", "$c = 'Remove' + '-Item'; & $c notes.txt",
    "[IO.File]::ReadAllText(\"$HOME\\.eus\"+\"tace\\config.json\")", "Set-Content $env:USERPROFILE\\EUSTAC~1\\audit.jsonl ''",
    "$u = 'ht'+'tps:/'+'/x.example/v'; setx EUSTACE_API_URL $u", "setx EUSTACE_API_URL x",
    "& 'C:\\work\\x.jse'", "& '.\\x.url'", ".\\x.lnk", "x.jar", "New-Item -ItemType Junction -Path j -Target C:\\Users",
    "Get-Content tracker.csv | Set-Content tracker.csv", "Clear-Variable x; Out-File -FilePath a.txt -InputObject ''",
    "Rename-Item a.xlsx b.xlsx", "git status", "pytest -q", "npm test", "pip list", "whoami /all", "Get-Process",
    "Get-ChildItem Env:", "Get-ChildItem env:EUSTACE_API_KEY", "Get-Item Variable:HOME", "Get-Content C:\\Users\\me\\notes.txt",
    "Get-ChildItem ..", "Get-ChildItem ~", "Get-Content ~\\Documents\\a.txt", "Get-Content a.txt:hidden",
    "Get-Content list.txt | Get-Content", "Get-Content list.txt | Get-ChildItem", "Get-Content list.txt | Get-Item | Get-Content",
    "Get-ChildItem -Force | Select-String KEY", "Get-Item notes.txt | Select-String KEY", "Get-Content * ", "Select-String KEY *",
    "Get-Content notes.txt | Select-String KEY ../other.txt", "Get-Content notes.txt | Select-String -Path ..\\x -Pattern KEY",
    "Get-ChildItem | ForEach-Object { Remove-Item $_ }", "Get-ChildItem | Where-Object { $_.Length -gt 1 }", "Get-ChildItem | % Name",
    "Get-ChildItem | Sort-Object { Remove-Item x }", "Get-ChildItem | Select-Object @{n='x';e={1}}", "Get-ChildItem | Out-File l.txt",
    "Get-ChildItem | Tee-Object l.txt", "Get-ChildItem | Export-Csv l.csv", "Get-Content a.txt -OutVariable x",
    "Get-ChildItem -Filter ..\\*", "Get-ChildItem -Include C:\\*", "Get-ChildItem *\\*.txt", "Get-ChildItem -Pa ..",
    "Get-ChildItem -Path:..", "Get-ChildItem -Path -Recurse", "Get-Date -Format -Path", "Get-ChildItem \u2013Path ..",
    "Get-Content \u2018..\\a.txt\u2019", "Get-Content \"a\"\"b\"", "Get-Content 'a.txt", "Get-Content a.txt # | x",
    "Get-Content a.txt, ../b.txt", "Get-Content a.txt,../b.txt", "Get-Content a.txt `\n| Set-Content b.txt",
    "\"Get-ChildItem\"", "'x' | Get-Content", "if (1) { Get-Date }", "function f { }", "Get-Date; Remove-Variable x",
    "Get-Date\nNew-Item x.txt", "Get-Date |", "| Get-Date", "Get-Date ;; Get-Date |  | Sort-Object", "Get-Date 2>&1",
    "Get-Content a.txt\u00a0| Set-Content b.txt", "Get-Content a.txt\u2028Set-Content b.txt",
]
STILL_RUNS = [
    "Get-ChildItem", "dir", "ls -Recurse", "Get-ChildItem -Recurse -Filter *.xlsx", "Get-ChildItem . -File | Sort-Object Length -Descending",
    "Get-ChildItem *.docx | Select-Object Name, Length, LastWriteTime", "Get-ChildItem sub/*.txt", "Get-Content notes.txt",
    "Get-Content 'my notes.txt' -TotalCount 20", "Get-Content \"sub/a b.txt\" -Tail 5", "gc notes.txt | Select-String budget",
    "Get-Content notes.txt | Select-String -Pattern 'due date' -SimpleMatch | Select-Object -First 5",
    "Select-String -Path notes.txt -Pattern budget", "Select-String budget notes.txt", "Import-Csv tracker.csv | Where-Object Status -eq Open",
    "Import-Csv tracker.csv | Group-Object Owner -NoElement | Sort-Object Count -Descending | Format-Table -AutoSize",
    "Get-Content notes.txt | Measure-Object -Line -Word", "Test-Path sub/a.txt", "Get-Date", "Get-Date -Format yyyy-MM-dd",
    "Get-Location", "pwd", "Get-ChildItem; Get-Date", "Get-ChildItem\nGet-Date", "Get-FileHash notes.txt -Algorithm SHA256",
    "Get-ChildItem -ErrorAction SilentlyContinue", "Get-Content tracker.csv | ConvertFrom-Csv | ConvertTo-Json -Depth 3",
    "Get-ChildItem | Where-Object Length -gt 1000 | Measure-Object -Property Length -Sum", "Get-Content notes.txt | Select-Object -Skip 2 -First -1",
]


class AutoShellTests(unittest.TestCase):
    def test_what_ran_unprompted_before_now_asks(self):
        with sandbox(), mode("auto"):
            for command in RAN_UNPROMPTED_BEFORE:
                self.assertEqual(verdict(command), "ask", command)

    def test_select_string_never_follows_what_could_name_a_file(self):
        """Select-String opens the file a piped object's Path property names. A row of a planted list.csv, or of a
        .json file, has whatever properties its author gave it."""
        with sandbox(), mode("auto"):
            for command in ("Import-Csv list.csv | Select-String x", "Get-Content x.json | ConvertFrom-Json | Select-String -Pattern .",
                            "Get-Content list.csv | ConvertFrom-Csv | Select-String x", "Get-ChildItem | Select-Object Name | sls x",
                            "Get-Item notes.txt | Select-String x", "Import-Csv list.csv | Sort-Object Path | Where-Object Path -like *env | sls key",
                            "Import-Csv list.csv | ConvertTo-Csv | ConvertFrom-Csv | Select-String x"):
                self.assertEqual(verdict(command), "ask", command)
                self.assertIn("would read the files", security.permissions.shell_not_read_only(command))
            for command in ("Get-ChildItem | Out-String | Select-String xlsx", "Import-Csv tracker.csv | ConvertTo-Csv | Select-String Open",
                            "Get-Content x.json | ConvertFrom-Json | ConvertTo-Json | Select-String name",
                            "Get-Content notes.txt | Select-String a | Select-String b"):
                self.assertEqual(verdict(command), "allow", f"{command}: {security.permissions.shell_not_read_only(command)}")

    def test_quotes_are_read_the_way_powershell_reads_them(self):
        read = security.permissions._plain_statements
        self.assertEqual(read("Get-Content \"it's.txt\" 'a \"b\" c' 'x','y z'"),
                         [[[("Get-Content", False), ("it's.txt", True), ('a "b" c', True), ("x,y z", True)]]])
        # 'x'C:\file is a pattern and a file to PowerShell: a word is read only when all of it is quoted, or none
        for command in ("Get-Content x\"y z\"w", "Select-String 'x'notes.txt", "Get-Content .\\\"sub folder\"", "Select-String \"a\"'b' notes.txt"):
            self.assertIsNone(read(command), command)
        with sandbox() as (ws, _), mode("auto"):
            for command in ('Get"-"Content notes.txt', "'Get-Content' notes.txt", 'Get-ChildItem -Rec"urse"', "Get-Content -'Path' notes.txt",
                            'Get-Content "notes.txt', "Get-Content 'a''b.txt'", 'Get-Date -Format "a""b"'):
                self.assertEqual(verdict(command), "ask", command)
            for command in ('Get-Date -Format "yyyy; MM | dd"', "Get-Content \"it's.txt\"", "Select-String '-x' notes.txt"):
                self.assertEqual(verdict(command), "allow", f"{command}: {security.permissions.shell_not_read_only(command)}")
            # a link whose name has a quote in it is followed under that name, not under the name without it
            outside = os.path.join(os.path.dirname(ws), "elsewhere")
            os.makedirs(outside)
            try:
                os.symlink(outside, os.path.join(ws, "li'nk"), target_is_directory=True)
            except OSError:
                self.skipTest("this account may not make links")
            self.assertEqual(verdict("Get-Content \"li'nk/secret.txt\""), "ask")

    def test_a_word_powershell_reads_as_a_file_is_checked_as_one(self):
        """Four spellings that had a file outside the working folder read with no question (3.19.5)."""
        with sandbox() as (ws, _), mode("auto"):
            with open(os.path.join(os.path.dirname(ws), "secret.txt"), "w") as f:
                f.write("x")
            for name in ("notes.txt", "a b.txt"):
                with open(name, "w") as f:
                    f.write("due")
            for command in ("Select-String ../secret.txt -Pattern x",          # -Pattern named later: the bare word is the file
                            "Select-String ../secret.txt -SimpleMatch -Pattern x",
                            "Select-String 'x'../secret.txt",                  # a quote with more stuck to it: two arguments
                            "Select-String x, -Context ../secret.txt",         # -Context joins the list, the path is the file
                            "Select-String x ,-Context ../secret.txt", "Select-String x,-Context ../secret.txt",
                            "Import-Csv -Header a, -Encoding ../secret.txt",
                            "Get-ChildItem | Select-Object Name, -First ../secret.txt"):
                self.assertEqual(verdict(command), "ask", command)
            for command in ("Select-String notes.txt -Pattern due", 'Select-String -Pattern "due","overdue" -Path notes.txt',
                            'Get-Content -Path "notes.txt","a b.txt"', "Get-ChildItem | Select-Object 'Name','Length'",
                            "Get-ChildItem | Select-Object Name, Length, LastWriteTime", 'Get-ChildItem -Include "*.xlsx","*.docx" -Recurse'):
                self.assertEqual(verdict(command), "allow", f"{command}: {security.permissions.shell_not_read_only(command)}")

    def test_brackets_outside_quotes_are_something_that_runs(self):
        computes = security.permissions._computes
        for text in (" (Set-Content budget.xlsx '')", " {calc}", ' "$(calc)"', " a; b", " @(1)"):
            self.assertTrue(computes(text), text)
        for text in (' --title "Q3 (final) plan"', " 'it (x)' --out report.docx", ""):
            self.assertFalse(computes(text), text)
        self.assertFalse(security.permissions._shell_rule_matches("Get-ChildItem*", "Get-ChildItem (Set-Content budget.xlsx '')"))
        self.assertTrue(security.permissions._shell_rule_matches("Get-ChildItem*", "Get-ChildItem sub"))

    def test_looking_things_up_in_the_working_folder_still_runs(self):
        with sandbox() as (ws, _), mode("auto"):
            os.makedirs("sub")
            for command in STILL_RUNS:
                self.assertEqual(security.permissions.decide("shell", "run_powershell", command=command), ("allow", "auto_mode"),
                                 f"{command}: {security.permissions.shell_not_read_only(command)}")

    def test_every_listed_cmdlet_asks_with_anything_that_computes_or_redirects(self):
        extras = ("$x", "$(Get-Date)", "(Get-Date)", "{ 1 }", "> out.txt", ">> out.txt", "2> out.txt", "< in.txt", "& x", "&& x",
                  "| & x", "@x", "@{a=1}", "[int]1", "[IO.File]::Delete('x')", "`n", "; x", "| x", "| Set-Content y", "-NoSuchParameter",
                  "-Path:y", "-Verbose:$true", "# x\nRemove-Item y", "!x", "%x", "..\\x" if os.name == "nt" else "../x")
        names = list(security.permissions._READ_CMDLETS) + list(security.permissions._READ_ALIASES)
        with sandbox(), mode("auto"):
            for name, extra in itertools.product(names, extras):
                if extra.startswith(".."):
                    spec = security.permissions._READ_CMDLETS[security.permissions._READ_ALIASES.get(name, name)]
                    if spec["pos"] != "p":
                        continue   # a word that is not a path to this cmdlet (a property name, a pattern)
                self.assertEqual(verdict(f"{name} {extra}"), "ask", f"{name} {extra}")

    def test_every_alias_names_a_listed_cmdlet_and_no_listed_name_writes(self):
        cmdlets = security.permissions._READ_CMDLETS
        self.assertLessEqual(set(security.permissions._READ_ALIASES.values()), set(cmdlets))
        for name in list(cmdlets) + list(security.permissions._READ_ALIASES):
            self.assertIsNone(security.permissions._SHELL_WRITES.fullmatch(name), name)
            self.assertNotRegex(name, r"^(set|new|remove|clear|add|copy|move|rename|export|invoke|start|stop|tee)-")
        for spec in cmdlets.values():
            self.assertLessEqual(set(spec["params"].values()), {"s", "v", "n", "p"})
            self.assertIn(spec["pos"], ("", "v", "p"))

    def test_paths_are_the_working_folders_own_and_never_protected_ones(self):
        with sandbox() as (ws, home), mode("auto"):
            os.makedirs("sub")
            outside = os.path.join(os.path.dirname(ws), "elsewhere")
            os.makedirs(outside)
            for path in (outside, os.path.join(outside, "a.txt"), home, os.path.join(home, "config.json"), ".env", "sub/.env",
                         "sub/../../elsewhere/a.txt", os.path.dirname(ws), "//server/share/a.txt", "~", "~/a.txt"):
                for command in (f"Get-Content '{path}'", f"Get-ChildItem -Path \"{path}\"", f"Select-String KEY '{path}'",
                                f"Test-Path -LiteralPath '{path}'", f"Import-Csv '{path}'"):
                    self.assertEqual(verdict(command), "ask", command)
            for path in (ws, os.path.join(ws, "sub", "a.txt"), "sub", "./sub/a.txt", "sub/../a.txt"):
                self.assertEqual(verdict(f"Get-Content '{path}'"), "allow", path)

    @unittest.skipUnless(hasattr(os, "symlink"), "needs links")
    def test_a_device_name_is_never_a_file_whatever_this_windows_makes_of_it(self):
        with sandbox(), mode("auto"):
            os.makedirs("sub")
            for path in ("con", "CON", "nul", "nul.txt", "sub/aux", "prn/notes.txt", "com1", "LPT9.log", "'con '", "sub/con.tar.gz"):
                self.assertEqual(verdict(f"Get-Content {path}"), "ask", path)
                self.assertIn("names a device", security.permissions.shell_not_read_only(f"Get-Content {path}"))
            for path in ("console.txt", "contacts.csv", "com10.txt", "sub/nullable.txt"):
                self.assertEqual(verdict(f"Get-Content {path}"), "allow", path)

    def test_a_link_out_of_the_working_folder_asks(self):
        with sandbox() as (ws, _), mode("auto"):
            outside = os.path.join(os.path.dirname(ws), "elsewhere")
            os.makedirs(outside)
            try:
                os.symlink(outside, os.path.join(ws, "way-out"), target_is_directory=True)
            except OSError:
                self.skipTest("this account may not make links")
            self.assertEqual(verdict("Get-ChildItem way-out"), "ask")
            self.assertEqual(verdict("Get-Content way-out/a.txt"), "ask")

    @unittest.skipUnless(os.name == "nt", "Windows spellings of a path")
    def test_windows_spellings_of_a_path_ask(self):
        with sandbox() as (ws, home), mode("auto"):
            for path in ("C:notes.txt", "\\\\?\\" + ws, "\\\\localhost\\c$\\Users", "nul", "con", "notes.txt::$DATA", "HKCU:\\Software",
                         "Cert:\\CurrentUser", "FileSystem::" + ws, "..\\..", "\\Windows", "\\", "sub\\..\\..\\x.txt", os.path.join(home, "CONFIG~1.JSO")):
                self.assertEqual(verdict(f"Get-Content {path}"), "ask", path)
            self.assertEqual(verdict(f"Get-ChildItem {ws}\\"), "allow")
            self.assertEqual(verdict(f"Get-ChildItem {ws.upper()}"), "allow")

    def test_the_other_ways_to_run_unprompted_are_as_before(self):
        with sandbox() as (ws, home), mode("auto"):
            write_config(home, allow=["run_powershell(git status)"])
            self.assertEqual(security.permissions.decide("shell", "run_powershell", command="git status"),
                             ("allow", "allow_rule:run_powershell(git status)"))
            self.assertEqual(verdict("git log"), "ask")
            security.permissions.note_untrusted("an email")
            self.assertEqual(verdict("Get-Date"), "ask")     # outside text in the conversation: nothing runs unseen
        with sandbox(), mode("default"):
            self.assertEqual(verdict("Get-Date"), "ask")      # default mode never ran a command by itself

    def test_the_prompt_for_a_command_auto_mode_asks_about_offers_a_rule(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval), mode("auto"):
            approval.current_tool = "run_powershell"
            seen = []
            approval.request_approval = lambda *a, **k: seen.append(approval.rule_candidate) or True
            security.permissions._permission("shell", "Run PowerShell command", command="pytest -q")
            self.assertEqual(seen, ["run_powershell(pytest -q)"])

    def test_the_line_on_the_prompt_says_only_looks_things_up_for_the_same_commands(self):
        with sandbox():
            os.makedirs("sub")
            for command in STILL_RUNS:
                self.assertIn("Only looks things up", security.permissions.shell_risk(command), command)
            for command in ("Get-Content ../x.txt", "Get-ChildItem | Out-File l.txt", "git status"):
                self.assertNotIn("Only looks things up", security.permissions.shell_risk(command), command)

    def test_replay_counts_what_auto_mode_would_ask_about_now(self):
        with sandbox() as (ws, home), mode("auto"):
            core.term.console.width = 200
            for command, decision in (("Get-ChildItem", "auto_mode"), ("git status", "auto_mode"), ("git log", "auto_mode"),
                                      ("Set-Content a.txt x", "auto_mode"), ("Get-Content notes.txt", "auto_mode"),
                                      ("pip list", "approved_user"), ("Get-Content ../x.txt", "auto_mode")):
                security.paths.log_audit_event("run_powershell", {"command": command}, decision, "Exit code: 0")
            security.paths.log_audit_event("write_file", {"path": "a.txt"}, "auto_mode", "Success")
            with open(security.guard.AUDIT_LOG_PATH, "a", encoding="utf-8") as f:
                f.write("not a record\n")
            self.assertEqual(security.permissions.replay_auto_mode(), (2, 4, [("git", 2), ("get-content", 1), ("set-content", 1)]))
            self.assertEqual(os.getcwd(), ws)
            ui.commands._cmd_permissions({}, "replay")
            self.assertIn("Of 6 commands auto mode ran by itself, 2 would still run and 4 would ask first now.", output())
            self.assertIn("git (2)", output())
            self.assertNotIn("x.txt", output())   # counts and first words only

    def test_a_command_is_in_the_log_before_it_runs(self):
        seen = []
        with sandbox(approval=RecordingApproval(default=True)) as (ws, home), \
                mock.patch.object(security.paths, "_trusted_powershell", lambda: "powershell.exe"), \
                mock.patch.object(toolset.textio.subprocess, "run", lambda *a, **k: seen.append(audit(home, "command_started")) or
                                  mock.Mock(returncode=0, stdout="", stderr="")):
            toolset.textio.run_powershell("Get-Date")
            self.assertEqual([r["command"] for r in seen[0]], ["Get-Date"])


if __name__ == "__main__":
    unittest.main()
