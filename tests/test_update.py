"""eustace --update: resolving what to install, starting the installer window, and the persona offer afterwards."""
import contextlib
from datetime import datetime, timezone
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from _harness import cli

MAIN = "1" * 40
TAG_OBJECT = "2" * 40
TAG_COMMIT = "3" * 40
LIGHT = "4" * 40

LS_REMOTE = "\n".join([
    f"{MAIN}\trefs/heads/main",
    f"{TAG_OBJECT}\trefs/tags/v1.5.0",
    f"{TAG_COMMIT}\trefs/tags/v1.5.0^{{}}",
    f"{LIGHT}\trefs/tags/1.6.0",
]) + "\n"


def _git(stdout=LS_REMOTE, returncode=0, stderr="", error=None):
    """Stands in for subprocess.run: answers ls-remote with only the refs that were asked for, as git does."""
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if error:
            raise error
        wanted = set(argv[3:])
        lines = [line for line in stdout.splitlines() if line.split("\t")[1] in wanted]
        return NS(returncode=returncode, stdout="\n".join(lines), stderr=stderr)

    run.calls = calls
    return run


def _read(path):
    """A file's exact text, or None when it does not exist."""
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


@contextlib.contextmanager
def _patched(run=None, installed="", git="C:\\Git\\cmd\\git.exe"):
    with tempfile.TemporaryDirectory() as home, contextlib.ExitStack() as stack:
        run = run or _git()
        popen = stack.enter_context(mock.patch.object(cli.subprocess, "Popen"))
        stack.enter_context(mock.patch.object(cli.subprocess, "run", run))
        stack.enter_context(mock.patch.object(cli, "_git_exe", lambda: git))
        stack.enter_context(mock.patch.object(cli, "_installed_commit", lambda: installed))
        stack.enter_context(mock.patch.object(cli, "_install_source", lambda: ("git", installed) if installed
                                              else ("folder", "")))
        stack.enter_context(mock.patch.object(cli, "_UPDATE_HOME", os.path.join(home, ".eustace")))
        stack.enter_context(mock.patch.object(cli, "SHIPPED_PROMPT_PATH", os.path.join(home, "shipped.md")))
        # an update also installs the star font; never on the machine running the tests (test_star covers it)
        stack.enter_context(mock.patch.object(cli, "_install_star_font", lambda brief=False: 0))
        # an update tidies the old name's records out of the environment; never the one running the tests
        retired = []
        stack.enter_context(mock.patch.object(cli, "_retire_old_dists", lambda: retired.append(1) or []))
        out = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        yield NS(home=home, run=run, popen=popen, out=out, retired=retired)


class ResolveRefTests(unittest.TestCase):
    def test_a_branch_resolves_to_its_newest_commit(self):
        with _patched() as p:
            self.assertEqual(cli._resolve_update_ref("main"), (MAIN, "branch main"))
            argv, kwargs = p.run.calls[0]
            self.assertEqual(argv[:3], ["C:\\Git\\cmd\\git.exe", "ls-remote", cli.UPDATE_REPO_URL])
            self.assertEqual(kwargs["timeout"], 60)

    def test_an_annotated_tag_resolves_to_the_commit_not_the_tag_object(self):
        with _patched():
            self.assertEqual(cli._resolve_update_ref("v1.5.0"), (TAG_COMMIT, "tag v1.5.0"))

    def test_a_lightweight_tag_resolves(self):
        with _patched():
            self.assertEqual(cli._resolve_update_ref("1.6.0"), (LIGHT, "tag 1.6.0"))

    def test_a_full_commit_hash_is_taken_as_given(self):
        with _patched():
            self.assertEqual(cli._resolve_update_ref("a" * 40), ("a" * 40, "commit"))

    def test_an_unknown_name_or_a_short_hash_is_refused(self):
        with _patched():
            for ref in ("nope", "abc1234"):
                with self.subTest(ref=ref), self.assertRaisesRegex(RuntimeError, "no branch or tag named"):
                    cli._resolve_update_ref(ref)

    def test_names_that_are_not_refs_never_reach_git(self):
        with _patched() as p:
            for ref in ("", "-main", "--upload-pack=calc", "a..b", "main;calc", "a b", "main@{1}", "x" * 101,
                        "https://evil.example/x.git", "main\nother"):
                with self.subTest(ref=ref), self.assertRaisesRegex(RuntimeError, "not a branch, tag or commit"):
                    cli._resolve_update_ref(ref)
            self.assertEqual(p.run.calls, [])

    def test_git_problems_are_explained(self):
        cases = [
            (dict(git=None), "git was not found on PATH"),
            (dict(run=_git(returncode=128, stderr="warning: x\nfatal: unable to access")), "fatal: unable to access"),
            (dict(run=_git(error=subprocess.TimeoutExpired("git", 60))), "did not answer within 60 seconds"),
            (dict(run=_git(error=OSError("blocked by policy"))), "blocked by policy"),
        ]
        for kwargs, message in cases:
            with self.subTest(message=message), _patched(**kwargs):
                with self.assertRaisesRegex(RuntimeError, message):
                    cli._resolve_update_ref("main")

    def test_lines_that_are_not_ref_lines_are_ignored(self):
        with _patched(run=_git(stdout=f"not-a-hash\trefs/heads/main\n{MAIN}\trefs/heads/main\n")):
            self.assertEqual(cli._resolve_update_ref("main")[0], MAIN)


class GitLookupTests(unittest.TestCase):
    def test_git_is_only_taken_from_absolute_path_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            real, here = os.path.join(tmp, "Git", "cmd"), os.path.join(tmp, "project")
            os.makedirs(real)
            os.makedirs(here)
            for folder in (real, here):
                open(os.path.join(folder, "git.exe"), "w").close()
            cwd = os.getcwd()
            os.chdir(here)
            try:
                with mock.patch.dict(os.environ, {"PATH": os.pathsep.join(["", ".", "bin", f'"{real}"'])}):
                    self.assertEqual(cli._git_exe(), os.path.join(real, "git.exe"))
                with mock.patch.dict(os.environ, {"PATH": os.pathsep.join(["", ".", "bin"])}):
                    self.assertIsNone(cli._git_exe())  # the planted git.exe in the current folder is not used
            finally:
                os.chdir(cwd)


class SelfUpdateTests(unittest.TestCase):
    def test_the_same_commit_installs_nothing(self):
        with _patched(installed=MAIN) as p:
            self.assertEqual(cli._self_update(["main"]), 0)
            p.popen.assert_not_called()
            self.assertIn("Already up to date.", p.out.getvalue())
            self.assertIn(f"commit {MAIN[:7]}", p.out.getvalue())

    def test_a_newer_commit_starts_the_installer_pinned_to_that_commit(self):
        with _patched(installed="9" * 40) as p:
            with open(cli.SHIPPED_PROMPT_PATH, "w", encoding="utf-8") as f:
                f.write("old persona\n")
            self.assertEqual(cli._self_update(["main"]), 0)
            (argv,), kwargs = p.popen.call_args
            self.assertEqual(argv[:3], [sys.executable, "-c", cli._UPDATE_HELPER])
            self.assertEqual(argv[3:6], [str(os.getpid()), f"git+{cli.UPDATE_REPO_URL}@{MAIN}", cli.VERSION])
            self.assertEqual(argv[6], cli._persona_hash("old persona"))
            # not the project folder: pip starts git by bare name, and Windows looks in the current folder first
            self.assertEqual(kwargs["cwd"], cli._UPDATE_HOME)
            self.assertTrue(os.path.isdir(cli._UPDATE_HOME))
            self.assertIn("Updating in a new window", p.out.getvalue())

    def test_an_install_from_a_folder_is_always_updated_and_has_no_persona_hash(self):
        with _patched(installed="") as p:
            self.assertEqual(cli._self_update(["v1.5.0"]), 0)
            argv = p.popen.call_args[0][0]
            self.assertTrue(argv[4].endswith("@" + TAG_COMMIT))
            self.assertEqual(argv[6], "-")
            self.assertIn("installed from a folder", p.out.getvalue())
            self.assertIn("tag v1.5.0", p.out.getvalue())

    def test_a_commit_hash_is_reported_plainly(self):
        with _patched() as p:
            cli._self_update(["a" * 40])
            self.assertIn("Available: commit aaaaaaa\n", p.out.getvalue())

    def test_a_name_that_cannot_be_resolved_fails_without_installing(self):
        with _patched() as p:
            self.assertEqual(cli._self_update(["nope"]), 1)
            p.popen.assert_not_called()
            self.assertIn("Update failed:", p.out.getvalue())

    def test_an_installer_that_cannot_start_is_reported(self):
        with _patched() as p:
            p.popen.side_effect = OSError("blocked")
            self.assertEqual(cli._self_update(["main"]), 1)
            self.assertIn("could not be started (blocked)", p.out.getvalue())


class HelperTests(unittest.TestCase):
    """Runs the installer window's own script with pip replaced by a recorder."""

    def _run(self, results):
        calls, results = [], list(results)

        def fake_call(argv):
            calls.append(argv)
            return results.pop(0) if results else 0

        argv = ["-c", "0", "git+https://example/x.git@" + MAIN, "1.6.0", "oldhash"]
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            os.chdir(tmp)
            try:
                stack.enter_context(mock.patch.object(sys, "argv", argv))
                stack.enter_context(mock.patch.object(subprocess, "call", fake_call))
                stack.enter_context(mock.patch("time.sleep", lambda s: None))
                stack.enter_context(mock.patch("builtins.input", lambda *a: ""))
                stack.enter_context(mock.patch.dict(os.environ))
                out = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                with self.assertRaises(SystemExit) as done:
                    exec(compile(cli._UPDATE_HELPER, "<update helper>", "exec"), {"__name__": "__main__"})
                with open("update.log", encoding="utf-8") as f:
                    log = f.read()
            finally:
                os.chdir(cwd)
        return calls, done.exception.code, out.getvalue(), log

    def test_dependencies_first_then_a_forced_reinstall_of_eustace_alone_then_the_new_version_reports(self):
        calls, code, out, log = self._run([0, 0, 0])
        self.assertEqual(code, 0)
        spec = "git+https://example/x.git@" + MAIN
        self.assertEqual([c[:4] for c in calls[:2]], [[sys.executable, "-m", "pip", "install"]] * 2)
        self.assertNotIn("--force-reinstall", calls[0])
        self.assertEqual(calls[0][-1], spec)
        # pip leaves an unchanged version number alone, so without the force a new commit would not install
        for flag in ("--upgrade", "--force-reinstall", "--no-deps", spec):
            self.assertIn(flag, calls[1])
        self.assertEqual(calls[2], [sys.executable, "-m", "cli", "--post-update", "1.6.0", "oldhash"])
        self.assertIn("exit=0", log)

    def test_a_failed_dependency_step_leaves_the_install_alone(self):
        calls, code, out, log = self._run([1, 1, 1])
        self.assertEqual(code, 1)
        self.assertEqual(len(calls), 3)  # three tries of step 1, nothing else
        self.assertTrue(all("--force-reinstall" not in c for c in calls))
        self.assertIn("Eustace v1.6.0 is still in place", out)
        self.assertIn("exit=1", log)

    def test_a_step_that_fails_once_is_retried(self):
        calls, code, _, _ = self._run([1, 0, 0, 0])
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[-1][3], "--post-update")


class PostUpdateTests(unittest.TestCase):
    OLD, NEW = "line one\nline two\n", "line one\nline two\nline three\n"

    def _run(self, mine, shipped, old_hash, answer=""):
        with _patched() as p:
            os.makedirs(cli._UPDATE_HOME)
            mine_path = os.path.join(cli._UPDATE_HOME, "system_prompt.md")
            for path, text in ((mine_path, mine), (cli.SHIPPED_PROMPT_PATH, shipped)):
                if text is not None:
                    with open(path, "w", encoding="utf-8", newline="") as f:
                        f.write(text)
            asked = []

            def fake_input(prompt=""):
                asked.append(prompt)
                if isinstance(answer, Exception):
                    raise answer
                return answer

            with mock.patch("builtins.input", fake_input):
                self.assertEqual(cli._post_update(["1.6.0", old_hash]), 0)
            return NS(mine=_read(mine_path), bak=_read(mine_path + ".bak"), asked=asked, out=p.out.getvalue())

    def test_reports_the_version_change(self):
        r = self._run(self.NEW, self.NEW, "-")
        self.assertIn(f"Eustace updated: v1.6.0 -> v{cli.VERSION}", r.out)
        self.assertEqual(r.asked, [])

    def test_an_unedited_copy_of_the_previous_persona_is_brought_up_to_date_without_asking(self):
        r = self._run(self.OLD, self.NEW, cli._persona_hash(self.OLD.strip()))
        self.assertEqual(r.mine, self.NEW)
        self.assertEqual(r.asked, [])
        self.assertIsNone(r.bak)
        self.assertIn("yours had no changes of your own", r.out)

    def test_an_edited_persona_is_shown_and_replaced_only_on_yes_with_a_backup(self):
        mine = "line one\nmy own line\n"
        r = self._run(mine, self.NEW, cli._persona_hash(self.OLD.strip()), answer="y")
        self.assertEqual(r.mine, self.NEW)
        self.assertEqual(r.bak, mine)
        self.assertIn("  -my own line", r.out)
        self.assertIn("  +line three", r.out)
        self.assertEqual(len(r.asked), 1)

    def test_no_or_no_answer_keeps_the_edited_persona(self):
        mine = "line one\nmy own line\n"
        for answer in ("", "n", "maybe", EOFError()):
            with self.subTest(answer=answer):
                r = self._run(mine, self.NEW, "-", answer=answer)
                self.assertEqual(r.mine, mine)
                self.assertIsNone(r.bak)
                self.assertIn("Kept yours", r.out)

    def test_a_first_update_has_no_previous_persona_to_compare_so_it_asks(self):
        r = self._run(self.OLD, self.NEW, "-", answer="yes")
        self.assertEqual(len(r.asked), 1)
        self.assertEqual(r.mine, self.NEW)
        self.assertEqual(r.bak, self.OLD)

    def test_nothing_is_offered_when_this_update_did_not_change_the_shipped_persona(self):
        r = self._run("entirely my own\n", self.NEW, cli._persona_hash(self.NEW.strip()))
        self.assertEqual(r.mine, "entirely my own\n")
        self.assertEqual(r.asked, [])

    def test_line_endings_and_a_bom_are_not_a_difference(self):
        r = self._run("\ufeff" + self.NEW.replace("\n", "\r\n"), self.NEW, "-")
        self.assertEqual(r.asked, [])
        self.assertTrue(r.mine.startswith("\ufeff"))  # untouched

    def test_no_persona_of_the_users_or_none_shipped_does_nothing(self):
        for mine, shipped in ((None, self.NEW), (self.OLD, None)):
            with self.subTest(mine=mine, shipped=shipped):
                r = self._run(mine, shipped, "-")
                self.assertEqual(r.mine, mine)
                self.assertEqual(r.asked, [])


class PostUpdateNameTests(unittest.TestCase):
    def test_the_same_version_from_the_index_says_it_is_installed_and_the_old_name_is_retired(self):
        with _patched() as p:
            self.assertEqual(cli._post_update([cli.VERSION, "-"]), 0)
            self.assertIn(f"Eustace v{cli.VERSION} is installed.", p.out.getvalue())
            self.assertNotIn("newest commit", p.out.getvalue())
            self.assertEqual(p.retired, [1])

    def test_a_failure_to_tidy_up_is_reported_and_does_not_stop_the_update(self):
        def broken():
            raise OSError("access denied")
        with _patched() as p, mock.patch.object(cli, "_retire_old_dists", broken):
            self.assertEqual(cli._post_update(["1.0.0", "-"]), 0)
            self.assertIn("access denied", p.out.getvalue())


INDEX_OUT = "eustace (2.4.0)\nAvailable versions: 2.4.0, 2.10.0, 2.3.0, 2.5.0rc1, 2.2.0\n  LATEST:    2.10.0\n"


def _pip_index(stdout=INDEX_OUT, returncode=0, stderr="", error=None):
    """Stands in for subprocess.run answering "pip index versions eustace"; fails the test if git is asked."""
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        assert argv[1:4] == ["-m", "pip", "index"], argv
        if error:
            raise error
        return NS(returncode=returncode, stdout=stdout, stderr=stderr)

    run.calls = calls
    return run


NOW = 1_800_000_000.0
DAY = 86400


@contextlib.contextmanager
def _index(source=("index", ""), version="2.3.0", dates=None, min_days=3, **pip):
    """dates: release -> days since it came out, as PyPI would report it (None: PyPI's record cannot be read)."""
    dates = {release: NOW - days * DAY for release, days in (dates or {}).items()}
    with _patched(run=_pip_index(**pip)) as p, \
            mock.patch.object(cli, "_install_source", lambda: source), \
            mock.patch.object(cli, "VERSION", version), \
            mock.patch.object(cli, "_release_dates", lambda: dates), \
            mock.patch.object(cli, "_update_min_days", lambda: min_days), \
            mock.patch.object(cli.time, "time", lambda: NOW):
        yield p


class IndexUpdateTests(unittest.TestCase):
    def test_no_name_installs_the_newest_release_pinned_by_number(self):
        with _index() as p:
            self.assertEqual(cli._self_update([]), 0)
            argv = p.popen.call_args[0][0]
            self.assertEqual(argv[3:6], [str(os.getpid()), "eustace==2.10.0", "2.3.0"])  # 2.10 is newer than 2.4
            self.assertIn("Available: v2.10.0 on the package index (the newest release)", p.out.getvalue())
            argv, kwargs = p.run.calls[0]
            self.assertEqual(argv[:6], [sys.executable, "-m", "pip", "index", "versions", "eustace"])
            self.assertIn("--no-cache-dir", argv)   # pip's ten-minute memory of the list hid 2.13.0 behind 2.12.1
            self.assertEqual(kwargs["cwd"], cli._UPDATE_HOME)  # not the project folder

    def test_the_newest_release_already_installed_from_the_index_installs_nothing(self):
        with _index(version="2.10.0") as p:
            self.assertEqual(cli._self_update([]), 0)
            p.popen.assert_not_called()
            self.assertIn("Already up to date.", p.out.getvalue())
            self.assertIn("a release from the package index", p.out.getvalue())

    def test_a_commit_or_folder_install_at_the_same_number_moves_to_the_release(self):
        for source in (("git", MAIN), ("folder", "")):
            with self.subTest(source=source[0]), _index(source=source, version="2.10.0") as p:
                self.assertEqual(cli._self_update([]), 0)
                self.assertEqual(p.popen.call_args[0][0][4], "eustace==2.10.0")

    def test_a_named_release_is_installed_even_when_it_is_older(self):
        with _index(version="2.10.0") as p:
            self.assertEqual(cli._self_update(["2.2.0"]), 0)
            self.assertEqual(p.popen.call_args[0][0][4], "eustace==2.2.0")
            self.assertNotIn("(the newest release)", p.out.getvalue())

    def test_a_release_that_does_not_exist_is_refused_with_the_list(self):
        with _index() as p:
            self.assertEqual(cli._self_update(["9.9.9"]), 1)
            p.popen.assert_not_called()
            self.assertIn("no release 9.9.9", p.out.getvalue())
            self.assertIn("2.10.0, 2.4.0, 2.3.0, 2.2.0", p.out.getvalue())  # newest first; 2.5.0rc1 is no release

    def test_an_install_newer_than_every_release_is_left_alone(self):
        with _index(version="3.0.0") as p:
            self.assertEqual(cli._self_update([]), 0)
            p.popen.assert_not_called()
            self.assertIn("eustace --update 2.10.0", p.out.getvalue())

    def test_release_shaped_names_never_reach_git_and_other_names_do(self):
        with _index() as p:
            cli._self_update(["2.3.0"])  # _pip_index fails the test if this asks git
        with _patched() as p:
            self.assertEqual(cli._self_update(["v1.5.0"]), 0)
            self.assertEqual(p.run.calls[0][0][1], "ls-remote")

    def test_problems_reading_the_index_are_explained(self):
        cases = [
            (dict(returncode=1, stderr="ERROR: No matching distribution found for eustace"),
             "no release of eustace on the package index yet"),
            (dict(returncode=1, stderr="WARNING: retrying\nERROR: ProxyError 403"), "ProxyError 403"),
            (dict(error=subprocess.TimeoutExpired("pip", 120)), "did not answer within 2 minutes"),
            (dict(error=OSError("blocked by policy")), "blocked by policy"),
            (dict(stdout="nothing useful\n"), "listed no release"),
        ]
        for pip, message in cases:
            with self.subTest(message=message), _index(source=("folder", ""), **pip) as p:
                self.assertEqual(cli._self_update([]), 1)
                p.popen.assert_not_called()
                self.assertIn(message, p.out.getvalue())
                self.assertIn("eustace --update main", p.out.getvalue())  # the git route is offered instead

    def test_an_older_pip_that_prints_only_the_newest_release_is_understood(self):
        with _index(stdout="eustace (2.4.0)\n") as p:
            self.assertEqual(cli._self_update([]), 0)
            self.assertEqual(p.popen.call_args[0][0][4], "eustace==2.4.0")


class SettledReleaseTests(unittest.TestCase):
    """A plain --update takes the newest release that has been out for a few days (2.18.0): a release that turns
    out to be bad is found by the people who asked for it by name, before it reaches everyone else."""
    AGES = {"2.10.0": 1, "2.4.0": 5, "2.3.0": 30, "2.2.0": 60}

    def test_a_release_that_just_came_out_waits_and_the_one_before_is_installed(self):
        with _index(version="2.3.0", dates=self.AGES) as p:
            self.assertEqual(cli._self_update([]), 0)
            self.assertEqual(p.popen.call_args[0][0][4], "eustace==2.4.0")
            said = p.out.getvalue()
            self.assertIn("v2.10.0, which has not been out for 3 days yet", said)
            self.assertIn("eustace --update latest", said)
            self.assertIn("Available: v2.4.0 on the package index (the newest release out for 3 days)", said)

    def test_already_on_the_newest_settled_release_installs_nothing(self):
        with _index(version="2.4.0", dates=self.AGES) as p:
            self.assertEqual(cli._self_update([]), 0)
            p.popen.assert_not_called()
            self.assertIn("Nothing to install: this is the newest release that has been out for 3 days.", p.out.getvalue())
            self.assertIn("eustace --update latest", p.out.getvalue())

    def test_latest_takes_the_newest_whatever_its_age(self):
        with _index(version="2.4.0", dates=self.AGES) as p:
            self.assertEqual(cli._self_update(["latest"]), 0)
            self.assertEqual(p.popen.call_args[0][0][4], "eustace==2.10.0")
            self.assertNotIn("has not been out", p.out.getvalue())
            self.assertEqual([c for c in p.run.calls if c[0][1] == "ls-remote"], [])   # "latest" is no branch

    def test_latest_on_the_newest_says_up_to_date(self):   # what the release workflow checks
        with _index(version="2.10.0", dates=self.AGES) as p:
            self.assertEqual(cli._self_update(["latest"]), 0)
            p.popen.assert_not_called()
            self.assertIn("Already up to date.", p.out.getvalue())
            self.assertIn("a release from the package index", p.out.getvalue())

    def test_an_install_ahead_of_the_settled_release_is_not_taken_back(self):
        with _index(version="2.10.0", dates=self.AGES) as p:   # got there with --update latest
            self.assertEqual(cli._self_update([]), 0)
            p.popen.assert_not_called()
            self.assertIn("Already up to date.", p.out.getvalue())
        with _index(version="2.10.0", dates={**self.AGES, "2.11.0": 0},
                    stdout="eustace (2.11.0)\nAvailable versions: 2.11.0, 2.10.0, 2.4.0, 2.3.0\n") as p:
            self.assertEqual(cli._self_update([]), 0)
            p.popen.assert_not_called()
            self.assertIn("Nothing to install", p.out.getvalue())

    def test_a_named_release_is_installed_whatever_its_age(self):
        with _index(version="2.3.0", dates=self.AGES) as p:
            self.assertEqual(cli._self_update(["2.10.0"]), 0)
            self.assertEqual(p.popen.call_args[0][0][4], "eustace==2.10.0")

    def test_when_no_release_is_old_enough(self):
        fresh = {"2.10.0": 0, "2.4.0": 1, "2.3.0": 2, "2.2.0": 2}
        with _index(version="2.3.0", dates=fresh) as p:
            self.assertEqual(cli._self_update([]), 0)
            p.popen.assert_not_called()
            self.assertIn("Nothing to install", p.out.getvalue())
        with _index(source=("folder", ""), version="2.3.0", dates=fresh) as p:
            self.assertEqual(cli._self_update([]), 0)
            p.popen.assert_not_called()
            self.assertIn("No release has been out for 3 days yet.", p.out.getvalue())

    def test_when_pypi_cannot_say_how_old_releases_are_the_newest_is_taken_and_that_is_said(self):
        with _index(version="2.3.0", dates=None) as p:
            self.assertEqual(cli._self_update([]), 0)
            self.assertEqual(p.popen.call_args[0][0][4], "eustace==2.10.0")
            self.assertIn("Could not read from pypi.org when each release came out", p.out.getvalue())

    def test_a_release_whose_date_is_missing_is_not_taken_for_settled(self):
        with _index(version="2.3.0", dates={"2.4.0": 9, "2.3.0": 30}) as p:   # nothing known about 2.10.0
            self.assertEqual(cli._self_update([]), 0)
            self.assertEqual(p.popen.call_args[0][0][4], "eustace==2.4.0")

    def test_zero_days_takes_every_release_at_once(self):
        with _index(version="2.3.0", dates=self.AGES, min_days=0) as p:
            self.assertEqual(cli._self_update([]), 0)
            self.assertEqual(p.popen.call_args[0][0][4], "eustace==2.10.0")

    def test_the_setting(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(cli, "_UPDATE_HOME", home):
            self.assertEqual(cli._update_min_days(), cli.UPDATE_MIN_DAYS)
            for value, days in ((0, 0), (10, 10), (-1, 3), ("5", 3), (True, 3), (9999, 3)):
                with open(os.path.join(home, "config.json"), "w", encoding="utf-8") as f:
                    json.dump({"update_min_days": value}, f)
                self.assertEqual(cli._update_min_days(), days, value)
            with open(os.path.join(home, "config.json"), "w", encoding="utf-8") as f:
                f.write("[1, 2")
            self.assertEqual(cli._update_min_days(), 3)

    def test_release_dates_come_from_pypis_record_and_yanked_files_do_not_count(self):
        record = {"releases": {
            "2.4.0": [{"upload_time_iso_8601": "2026-12-01T10:00:00.000000Z", "yanked": False},
                      {"upload_time_iso_8601": "2026-12-01T10:00:05.000000Z", "yanked": False}],
            "2.5.0": [{"upload_time_iso_8601": "2026-12-02T10:00:00.000000Z", "yanked": True}],
            "2.6.0": []}}

        class Answer(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        seen = {}

        def urlopen(url, timeout=None):
            seen.update(url=url, timeout=timeout)
            return Answer(json.dumps(record).encode())
        with mock.patch.object(cli.urllib.request, "urlopen", urlopen):
            dates = cli._release_dates()
        self.assertEqual(seen["url"], "https://pypi.org/pypi/eustace/json")
        self.assertTrue(seen["timeout"])
        self.assertEqual(list(dates), ["2.4.0"])
        self.assertEqual(dates["2.4.0"], datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc).timestamp())
        for broken in (OSError("no route"), ValueError("not json")):
            with mock.patch.object(cli.urllib.request, "urlopen", mock.Mock(side_effect=broken)):
                self.assertEqual(cli._release_dates(), {})


class _Dist:
    """Stands in for an importlib.metadata distribution."""

    def __init__(self, direct_url=None, site=""):
        self.direct_url, self.site = direct_url, site

    def read_text(self, name):
        return self.direct_url if name == "direct_url.json" else None

    def locate_file(self, path):
        return os.path.join(self.site, path)


def _dists(table):
    def distribution(name):
        if name not in table:
            raise ModuleNotFoundError(name)  # importlib.metadata.PackageNotFoundError is a subclass of this
        return table[name]
    return distribution


class InstallSourceTests(unittest.TestCase):
    def _source(self, table, running_from=None):
        import importlib.metadata
        with tempfile.TemporaryDirectory() as site:
            for dist in table.values():
                dist.site = site
            with mock.patch.object(importlib.metadata, "distribution", _dists(table)), \
                    mock.patch.object(cli, "__file__", running_from or os.path.join(site, "cli.py")):
                return cli._install_source(), cli._installed_commit()

    def test_a_record_that_is_not_this_programs_own_is_ignored(self):
        # run from a source checkout, where a build left eustace.egg-info beside cli.py's copy elsewhere
        with tempfile.TemporaryDirectory() as checkout:
            self.assertEqual(self._source({"eustace": _Dist(None)}, os.path.join(checkout, "cli.py")),
                             (("folder", ""), ""))

    def test_each_origin_is_told_apart(self):
        git = '{"url": "https://github.com/Colciferr/eustace.git", "vcs_info": {"vcs": "git", "commit_id": "%s"}}' % MAIN
        folder = '{"url": "file:///C:/Users/me/eustace", "dir_info": {}}'
        cases = [
            ({"eustace": _Dist(None)}, (("index", ""), "")),
            ({"eustace": _Dist(git)}, (("git", MAIN), MAIN)),
            ({"eustace": _Dist(folder)}, (("folder", ""), "")),
            ({"eustace": _Dist("not json")}, (("folder", ""), "")),
            ({}, (("folder", ""), "")),  # a source checkout
            ({"genai-cli": _Dist(git)}, (("git", MAIN), MAIN)),  # still under the old name
        ]
        for table, expected in cases:
            with self.subTest(table=list(table)):
                self.assertEqual(self._source(table), expected)


class RetireOldNameTests(unittest.TestCase):
    META = {"main_package": {"package": "genai-cli", "package_or_url": "C:\\Users\\me\\eustace",
                             "package_version": "2.3.0", "apps": ["eustace.exe"], "pip_args": []},
            "pipx_metadata_version": "0.5", "python_version": "Python 3.14.0"}

    @contextlib.contextmanager
    def _env(self, records=("genai_cli-2.3.0.dist-info", "eustace-2.4.0.dist-info"), meta=META, site_inside=True,
             installed=True):
        import importlib.metadata
        import json
        with tempfile.TemporaryDirectory() as tmp:
            prefix = os.path.join(tmp, "genai-cli")
            os.makedirs(prefix)
            site = os.path.join(prefix if site_inside else tmp, "Lib", "site-packages")
            os.makedirs(site)
            for record in records:
                os.makedirs(os.path.join(site, record))
                open(os.path.join(site, record, "RECORD"), "w").close()
            open(os.path.join(site, "cli.py"), "w").close()
            if meta is not None:
                with open(os.path.join(prefix, "pipx_metadata.json"), "w", encoding="utf-8") as f:
                    json.dump(meta, f)
            table = {"eustace": _Dist(None, site)} if installed else {}
            with mock.patch.object(importlib.metadata, "distribution", _dists(table)), \
                    mock.patch.object(cli.sys, "prefix", prefix), \
                    mock.patch.object(cli, "VERSION", "2.4.0"), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                yield NS(site=site, prefix=prefix, out=out, removed=lambda: cli._retire_old_dists(),
                         meta=lambda: json.loads(_read(os.path.join(prefix, "pipx_metadata.json"))))

    def test_the_old_record_goes_and_the_files_and_new_record_stay(self):
        with self._env() as e:
            self.assertEqual(e.removed(), ["genai_cli-2.3.0.dist-info"])
            self.assertEqual(sorted(os.listdir(e.site)), ["cli.py", "eustace-2.4.0.dist-info"])
            self.assertIn("installed under its new name, eustace", e.out.getvalue())

    def test_pipx_is_told_the_new_name_and_its_other_settings_are_kept(self):
        with self._env() as e:
            e.removed()
            meta = e.meta()
            self.assertEqual(meta["main_package"]["package"], "eustace")
            self.assertEqual(meta["main_package"]["package_or_url"], "eustace")
            self.assertEqual(meta["main_package"]["package_version"], "2.4.0")
            self.assertEqual(meta["main_package"]["apps"], ["eustace.exe"])
            self.assertEqual(meta["pipx_metadata_version"], "0.5")
            self.assertFalse(os.path.exists(os.path.join(e.prefix, "pipx_metadata.json.tmp")))

    def test_any_spelling_of_the_old_name_matches_and_nothing_else_does(self):
        records = ("Genai.CLI-2.0.0.dist-info", "genai_cli_extra-1.0.dist-info", "genai_clix-1.0.dist-info",
                   "genai_cli-1.0.dist-info.old", "eustace-2.4.0.dist-info")
        with self._env(records=records) as e:
            self.assertEqual(e.removed(), ["Genai.CLI-2.0.0.dist-info"])

    def test_an_environment_already_on_the_new_name_is_left_as_it_is(self):
        meta = {"main_package": {"package": "eustace", "package_or_url": "eustace", "package_version": "2.4.0"}}
        with self._env(records=("eustace-2.4.0.dist-info",), meta=meta) as e:
            path = os.path.join(e.prefix, "pipx_metadata.json")
            before = os.path.getmtime(path), _read(path)
            self.assertEqual(e.removed(), [])
            self.assertEqual((os.path.getmtime(path), _read(path)), before)
            self.assertEqual(e.out.getvalue(), "")

    def test_no_pipx_record_or_an_unreadable_one_is_fine(self):
        for meta in (None, "not a dict"):
            with self.subTest(meta=meta), self._env(meta=meta) as e:
                if meta is not None:
                    with open(os.path.join(e.prefix, "pipx_metadata.json"), "w") as f:
                        f.write("{broken")
                self.assertEqual(e.removed(), ["genai_cli-2.3.0.dist-info"])

    def test_nothing_is_touched_outside_this_environment_or_without_the_new_install(self):
        with self._env(site_inside=False) as e:
            self.assertEqual(e.removed(), [])
            self.assertIn("genai_cli-2.3.0.dist-info", os.listdir(e.site))
        with self._env(installed=False) as e:
            self.assertEqual(e.removed(), [])
            self.assertIn("genai_cli-2.3.0.dist-info", os.listdir(e.site))
            self.assertEqual(e.meta()["main_package"]["package"], "genai-cli")


class ShippedPersonaTests(unittest.TestCase):
    def test_the_shipped_persona_is_used_when_there_is_no_other(self):
        with tempfile.TemporaryDirectory() as tmp:
            shipped = os.path.join(tmp, "shipped.md")
            with open(shipped, "w", encoding="utf-8") as f:
                f.write("shipped persona")
            missing = os.path.join(tmp, "missing.md")
            with mock.patch.object(cli, "GLOBAL_PROMPT_PATH", missing), \
                    mock.patch.object(cli, "BUNDLED_PROMPT_PATH", missing), \
                    mock.patch.object(cli, "SHIPPED_PROMPT_PATH", shipped):
                self.assertEqual(cli._load_persona(), "shipped persona")

    def test_pyproject_ships_the_persona_where_the_code_looks_for_it(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "pyproject.toml"), encoding="utf-8") as f:
            self.assertIn('"share/eustace" = ["system_prompt.md", ', f.read())  # the star font follows it
        self.assertEqual(cli.SHIPPED_PROMPT_PATH, os.path.join(sys.prefix, "share", "eustace", "system_prompt.md"))

    def test_the_distribution_name_matches_pyproject(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "pyproject.toml"), encoding="utf-8") as f:
            self.assertIn(f'name = "{cli._DIST_NAME}"', f.read())


class UnknownArgumentTests(unittest.TestCase):
    """A mistyped flag used to be ignored: "eustace --upadte" simply started Eustace."""

    def test_every_flag_in_the_help_and_every_way_eustace_calls_itself_is_known(self):
        for args in ([], ["--auto"], ["--classic", "--devmode"], ["--version"], ["--help"], ["-h"], ["--update"],
                     ["--update", "2.13.0"], ["--update", "main"], ["--update", "feat/no-compiled-core"],
                     ["--install-font"], ["--install-font", "auto"], ["--remove-font"], ["--fix-start"],
                     ["--handover"], ["--uninstall"], ["--uninstall", "--yes"], ["--auto", "--update", "main"],
                     ["--post-update", "2.12.1", "abc", "anything", "--at-all"]):
            self.assertEqual(cli._unknown_argument(args), "", args)

    def test_a_mistyped_flag_is_named_with_the_one_that_was_meant(self):
        for typed, meant in (("--upadte", "--update"), ("--udpate", "--update"), ("--verison", "--version"),
                             ("--unistall", "--uninstall"), ("--Auto", "--auto"), ("-update", "--update"),
                             ("--hand-over", "--handover"), ("--install-fonts", "--install-font")):
            said = cli._unknown_argument([typed])
            self.assertIn(f"does not know the flag {typed}. Did you mean {meant}?", said)
            self.assertIn("eustace --help", said)

    def test_a_flag_like_nothing_eustace_has_gets_no_guess(self):
        said = cli._unknown_argument(["--auto", "--frobnicate"])
        self.assertIn("does not know the flag --frobnicate.\n", said)
        self.assertNotIn("Did you mean", said)

    def test_a_bare_word_is_refused_too_except_where_a_flag_takes_one(self):
        self.assertIn('does not take "update"', cli._unknown_argument(["update"]))
        self.assertIn('does not take "extra"', cli._unknown_argument(["--update", "main", "extra"]))
        self.assertIn('does not take "auto"', cli._unknown_argument(["--remove-font", "auto"]))
        self.assertIn("--upadte", cli._unknown_argument(["--upadte", "main"]))   # the flag, not the word after it

    def test_typed_for_real_it_exits_with_the_message_and_starts_nothing(self):
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        done = subprocess.run([sys.executable, os.path.join(repo, "cli.py"), "--upadte"], capture_output=True, text=True,
                              timeout=120, stdin=subprocess.DEVNULL)
        self.assertEqual(done.returncode, 2)
        self.assertIn("Did you mean --update?", done.stderr)
        self.assertEqual(done.stdout, "")


if __name__ == "__main__":
    unittest.main()
