"""The notice that a newer release is there (3.12.0): the daily look, where it is said, /update, and the wait
that is no longer the default."""
import contextlib
import io
import json
import os
import re
import subprocess
import time
import unittest
from unittest import mock

from _harness import INDEX_RELEASES, REPO, core, install, sandbox, ui
from test_window import WindowCase
import eustace.ui.window_view as wv

up = install.update
NOW = 1_800_000_000.0
DAY = 86400


@contextlib.contextmanager
def notice(releases=("3.12.0", "3.11.1", "3.11.0"), version="3.11.1", check=None, config=None, dates=None, now=NOW):
    """A home with this update-check.json and config.json, an index that lists these releases (an exception:
    it cannot be read), and a clock. Yields what was asked of the index and what was started."""
    asked = []

    def index():
        asked.append("index")
        if isinstance(releases, BaseException):
            raise releases
        return list(releases)

    def release_dates():
        asked.append("dates")
        return {release: now - days * DAY for release, days in (dates or {}).items()}

    with sandbox() as (_, home), mock.patch.object(up, "_index_releases", index), \
            mock.patch.object(up, "_release_dates", release_dates), mock.patch.object(core.base, "VERSION", version), \
            mock.patch.object(time, "time", lambda: now), mock.patch.object(subprocess, "Popen") as popen:
        for name, data in (("update-check.json", check), ("config.json", config)):
            if data is not None:
                with open(os.path.join(home, name), "w", encoding="utf-8") as f:
                    f.write(data if isinstance(data, str) else json.dumps(data))
        asked_of = type("Asked", (), {})()
        asked_of.index, asked_of.popen, asked_of.home = asked, popen, home
        asked_of.check = lambda: up._read_check()
        yield asked_of


def look(changed=lambda: None):
    thread = up.start_update_check(changed)
    if thread is not None:
        thread.join(10)
    return thread


def said() -> str:
    return core.term.console.file.getvalue()


class NoWaitTests(unittest.TestCase):
    def test_a_plain_update_takes_a_release_the_minute_it_is_listed_and_never_asks_for_dates(self):
        with notice(dates={"3.12.0": 0}) as n, contextlib.redirect_stdout(io.StringIO()) as out, \
                mock.patch.object(up, "_install_source", lambda: ("index", "")):
            self.assertEqual(up._self_update([]), 0)
            self.assertEqual(n.popen.call_args[0][0][4], "eustace==3.12.0")
            self.assertEqual(n.index, ["index"])
            self.assertNotIn("has not been out", out.getvalue())

    def test_a_wait_someone_set_still_works(self):
        with notice(config={"update_min_days": 2}, dates={"3.12.0": 1, "3.11.1": 9, "3.11.0": 20}, version="3.11.0") as n, \
                contextlib.redirect_stdout(io.StringIO()) as out, mock.patch.object(up, "_install_source", lambda: ("index", "")):
            self.assertEqual(up._self_update([]), 0)
            self.assertEqual(n.popen.call_args[0][0][4], "eustace==3.11.1")
            self.assertIn("v3.12.0, which has not been out for 2 days yet", out.getvalue())

    def test_no_text_of_the_program_promises_a_wait(self):
        for name in ("core/flags.py", "install/update.py"):
            with open(os.path.join(REPO, "eustace", name), encoding="utf-8") as f:
                text = f.read()
            self.assertIsNone(re.search(r"few days|UPDATE_MIN_DAYS = [1-9]", text), name)


class DailyLookTests(unittest.TestCase):
    def test_the_first_start_looks_in_the_background_and_offers_the_newer_release(self):
        changes = []
        with notice() as n:
            self.assertIsNotNone(look(lambda: changes.append(1)))
            self.assertEqual((up.NOTICE["version"], changes, n.index), ("3.12.0", [1], ["index"]))
            self.assertEqual(n.check(), {"checked": NOW, "newest": "3.12.0"})

    def test_a_look_less_than_a_day_old_is_used_and_the_index_is_left_alone(self):
        with notice(check={"checked": NOW - DAY + 60, "newest": "3.12.0"}) as n:
            self.assertIsNone(look())
            self.assertEqual((up.NOTICE["version"], n.index), ("3.12.0", []))

    def test_after_a_day_it_looks_again_and_meanwhile_says_what_it_knew(self):
        with notice(releases=("3.13.0", "3.12.0"), check={"checked": NOW - DAY, "newest": "3.12.0"}) as n:
            with mock.patch.object(up.threading, "Thread") as thread:   # the look has not run yet
                up.start_update_check()
                self.assertEqual(up.NOTICE["version"], "3.12.0")
                thread.assert_called_once()
            look()
            self.assertEqual((up.NOTICE["version"], n.check()["newest"]), ("3.13.0", "3.13.0"))

    def test_nothing_newer_says_nothing(self):
        for releases, version in ((("3.11.1", "3.11.0"), "3.11.1"), (("3.11.1",), "3.12.0"), (("3.9.9",), "3.10.0"), (("3.12.0",), "3.12.0")):
            with self.subTest(version=version), notice(releases=releases, version=version):
                changes = []
                look(lambda: changes.append(1))
                self.assertEqual((up.NOTICE["version"], changes), ("", []))

    def test_versions_compare_by_number_not_by_text(self):
        with notice(releases=("3.9.0", "3.10.0", "3.100.0")[::-1], version="3.99.0"):
            look()
            self.assertEqual(up.NOTICE["version"], "3.100.0")

    def test_an_index_that_cannot_be_read_shows_nothing_and_is_asked_again_in_an_hour(self):
        for error in (RuntimeError("the package index did not answer within 2 minutes."), OSError("blocked"), ValueError("?")):
            with self.subTest(error=error), notice(releases=error, check={"checked": NOW - 2 * DAY, "newest": "3.12.0"}) as n:
                look()
                self.assertEqual(up.NOTICE["version"], "3.12.0")              # what was known stays
                self.assertEqual(said(), "")
                self.assertEqual(n.check()["checked"], NOW - DAY + 3600)
                with mock.patch.object(time, "time", lambda: NOW + 3599):
                    self.assertIsNone(look())
                with mock.patch.object(time, "time", lambda: NOW + 3600):
                    self.assertIsNotNone(look())

    def test_a_record_that_is_not_one_offers_nothing_and_is_replaced(self):
        for text in ("[1, 2", "[]", '"3.99.0"', "null", '{"checked": "yesterday", "newest": 4}', '{"newest": "<script>alert(1)</script>"}',
                     '{"newest": "99.0.0\\n[red]"}', '{"newest": ["99.0.0"]}', '{"checked": true, "newest": "99.0.0rc1"}', "\x00\xff"):
            with self.subTest(text=text), notice(check=text, releases=("3.11.1",)) as n:
                with mock.patch.object(up.threading, "Thread"):
                    up.start_update_check()
                    self.assertEqual(up.NOTICE["version"], "")
                self.assertIsNotNone(look())
                self.assertEqual(n.check(), {"checked": NOW, "newest": "3.11.1"})

    def test_a_clock_that_went_back_does_not_stop_the_look(self):
        with notice(check={"checked": NOW + 400 * DAY, "newest": "3.11.1"}) as n:
            self.assertIsNotNone(look())
            self.assertEqual(up.NOTICE["version"], "3.12.0")

    def test_a_home_that_cannot_be_written_is_not_an_error(self):
        with notice() as n, mock.patch.object(core.config, "_write_json_atomic", mock.Mock(side_effect=OSError("read only"))):
            look()
            self.assertEqual(up.NOTICE["version"], "")   # nothing kept, so nothing offered: said at the next start that can write

    def test_switched_off_it_neither_looks_nor_says(self):
        with notice(config={"update_check": False}, check={"checked": 0, "newest": "3.12.0"}) as n:
            self.assertIsNone(look())
            self.assertEqual((up.NOTICE["version"], n.index), ("", []))

    def test_the_notice_follows_a_wait_someone_set(self):
        ages = {"3.12.0": 1, "3.11.1": 9, "3.11.0": 20}
        with notice(config={"update_min_days": 2}, dates=ages, version="3.11.0"):
            look()
            self.assertEqual(up.NOTICE["version"], "3.11.1")   # what a plain --update would install, not the newest
        with notice(config={"update_min_days": 2}, dates=ages):
            look()
            self.assertEqual(up.NOTICE["version"], "")
        with notice(config={"update_min_days": 2}, dates=None):   # pypi.org cannot say: --update takes the newest, so that is offered
            look()
            self.assertEqual(up.NOTICE["version"], "3.12.0")

    def test_later_puts_that_release_aside_and_the_next_one_is_offered(self):
        with notice(check={"checked": NOW, "newest": "3.12.0"}) as n:
            look()
            up._put_off_update()
            self.assertEqual((up.NOTICE["version"], n.check()["later"]), ("", "3.12.0"))
            look()
            self.assertEqual(up.NOTICE["version"], "")
            with mock.patch.object(time, "time", lambda: NOW + DAY), mock.patch.object(up, "_index_releases", lambda: ["3.12.1", "3.12.0"]):
                look()
            self.assertEqual(up.NOTICE["version"], "3.12.1")

    def test_only_the_list_of_releases_is_asked_for(self):
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            return mock.Mock(returncode=0, stdout="eustace (3.12.0)\nAvailable versions: 3.12.0, 3.11.1\n", stderr="")

        with sandbox(), mock.patch.object(core.base, "VERSION", "3.11.1"), mock.patch.object(subprocess, "run", run), \
                mock.patch.object(up, "_index_releases", INDEX_RELEASES), \
                mock.patch("urllib.request.urlopen", side_effect=AssertionError("nothing else is asked")):
            look()
            self.assertEqual(up.NOTICE["version"], "3.12.0")
            self.assertEqual([argv[1:6] for argv in calls], [["-m", "pip", "index", "versions", "eustace"]])


class WhereItIsSaidTests(unittest.TestCase):
    def test_the_start_screen_says_it_once(self):
        with notice(check={"checked": NOW, "newest": "3.12.0"}):
            look()
            ui.startscreen._print_where_things_stand()
            ui.startscreen._print_where_things_stand()
            self.assertEqual(said().count("Eustace 3.12.0 is available."), 1)
            self.assertIn("/update installs it", said())

    def test_a_release_found_later_is_said_again(self):
        with notice(check={"checked": NOW - DAY, "newest": "3.12.0"}, releases=("3.13.0",)):
            with mock.patch.object(up.threading, "Thread"):
                up.start_update_check()
            ui.commands.say_update()
            look()
            ui.commands.say_update()
            ui.commands.say_update()
            self.assertEqual(re.findall(r"Eustace (\S+) is available", said()), ["3.12.0", "3.13.0"])

    def test_nothing_to_offer_prints_nothing(self):
        with notice(releases=("3.11.1",)):
            look()
            ui.commands.say_update()
            self.assertEqual(said(), "")

    def test_a_run_with_p_never_looks(self):
        with open(os.path.join(REPO, "eustace", "program", "main.py"), encoding="utf-8") as f:
            main = f.read()
        self.assertLess(main.index("raise SystemExit(_run_headless("), main.index("install.update.start_update_check("))
        self.assertEqual(main.count("start_update_check("), 1)


class UpdateCommandTests(unittest.TestCase):
    def submit(self, text):
        return ui.startscreen._submit({"messages": [{"role": "system", "content": "s"}]}, text)

    def test_update_asks_the_index_again_installs_that_release_and_ends_eustace(self):
        with notice(check={"checked": NOW, "newest": "3.12.0"}, releases=("3.12.1", "3.12.0")) as n:
            look()
            with self.assertRaises(ui.commands._Quit):
                self.submit("/update")
            argv = n.popen.call_args[0][0]
            self.assertEqual(argv[3:6], [str(os.getpid()), "eustace==3.12.1", "3.11.1"])
            self.assertIn("Updating in a new window", said())

    def test_a_release_taken_back_since_the_notice_is_not_installed(self):
        with notice(check={"checked": NOW, "newest": "3.12.0"}, releases=("3.11.1", "3.11.0")) as n:
            look()
            self.assertIsNone(self.submit("/update"))
            n.popen.assert_not_called()
            self.assertIn("Eustace v3.11.1 is the newest release.", said())
            self.assertEqual((up.NOTICE["version"], n.check()["newest"]), ("", "3.11.1"))

    def test_an_index_that_cannot_be_read_installs_nothing_and_says_so(self):
        with notice(check={"checked": NOW, "newest": "3.12.0"}, releases=RuntimeError("no route")) as n:
            look()
            self.assertIsNone(self.submit("/update"))
            n.popen.assert_not_called()
            self.assertIn("Could not read the list of releases just now", said())
            self.assertEqual(up.NOTICE["version"], "3.12.0")

    def test_an_installer_that_cannot_start_leaves_eustace_running(self):
        with notice() as n:
            n.popen.side_effect = OSError("blocked by policy")
            self.assertIsNone(self.submit("/update"))
            self.assertIn("the installer could not be started (blocked by policy)", said())

    def test_off_on_and_later(self):
        with notice(check={"checked": NOW, "newest": "3.12.0"}) as n:
            look()
            self.submit("/update off")
            self.assertIs(core.config._read_config()["update_check"], False)
            self.assertEqual(up.NOTICE["version"], "")
            self.assertIsNone(look())
            self.submit("/update on")
            self.assertIs(core.config._read_config()["update_check"], True)
            self.assertEqual(up.NOTICE["version"], "3.12.0")
            self.submit("/update later")
            self.assertEqual((up.NOTICE["version"], n.check()["later"]), ("", "3.12.0"))
            self.submit("/update now please")
            self.assertIn("Usage: /update", said())
            n.popen.assert_not_called()


class WindowBarTests(WindowCase):
    def test_the_bar_shows_the_release_and_later_takes_it_away(self):
        with notice(check={"checked": NOW, "newest": "3.12.0"}) as n:
            look()

            def work(view):
                view.read_input()

            view, page = self.start(work)
            state = page.until(lambda s: s["bar"].get("update") == "3.12.0")
            self.assertEqual(wv.settings_data()["update"], "3.12.0")
            self.assertIs(wv.settings_data()["update_check"], True)
            self.assertEqual(page.post("later", {"version": "3.11.9"}), 200)   # a click on a bar that has moved on
            self.assertEqual(up.NOTICE["version"], "3.12.0")
            self.assertEqual(page.post("later", {"version": "3.12.0"}), 200)
            page.until(lambda s: s["bar"].get("update") == "")
            self.assertEqual(n.check()["later"], "3.12.0")
            page.post("send", {"text": "x"})
            self.ended()

    def test_a_release_found_while_the_window_is_open_reaches_the_bar_and_no_line_is_printed(self):
        with notice(releases=("3.12.0",)):
            def work(view):
                ui.view.SCREEN = view
                try:
                    look(ui.commands._update_changed)
                    ui.commands.say_update()
                    view.read_input()
                finally:
                    ui.view.SCREEN = None

            view, page = self.start(work)
            page.until(lambda s: s["bar"].get("update") == "3.12.0" and s["mode"] == "input")
            self.assertEqual(view.plain_text(), "")
            page.post("send", {"text": "x"})
            self.ended()

    def test_the_page_has_the_bar_and_draws_the_release_as_text(self):
        for part in ('id="updatenow"', 'id="updatelater"', '$("updatesays").textContent = b.update', 'run("/update")', 'post("later"'):
            self.assertIn(part, wv.PAGE, part)


class CheckOnlyTests(unittest.TestCase):
    def test_check_for_updates_looks_and_installs_nothing(self):
        """Settings' "Check for updates" sends /update check: a newer release is said and offered, never installed."""
        with notice(), mock.patch.object(install.update, "_look_for_update", return_value="3.12.0"), \
                mock.patch.object(install.update, "_start_update_window", side_effect=AssertionError("installed")) as started:
            ui.commands._cmd_update({}, "check")
            self.assertFalse(started.called)
            self.assertEqual(install.update.NOTICE["version"], "3.12.0")
            self.assertIn("Eustace 3.12.0 is available.", said())
        with notice(), mock.patch.object(install.update, "_look_for_update", return_value=None):
            ui.commands._cmd_update({}, "check")
            self.assertIn("Could not look for a new release", said())


if __name__ == "__main__":
    unittest.main()
