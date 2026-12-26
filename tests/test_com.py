"""3.11.0: Outlook and Word are reached without pywin32 on a PC that refuses to load pywin32.

pywin32's compiled parts are signed by nobody, and application control on some PCs will not load them. What
Eustace needs of pywin32 (make or find a program's object, read and set properties, call methods, walk a
collection) Windows offers to any program, and toolset.com reaches it with ctypes, which is part of Python.

Outlook and Word are not on the machines these tests run on. The built-in objects are tested against the
scripting objects every Windows has, and against pywin32 itself doing the same things to the same objects."""
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime
from unittest import mock

from _harness import program_source
from eustace import toolset

WINDOWS = os.name == "nt"


class WhichOneTests(unittest.TestCase):
    """pywin32 where it loads; the built-in way only where it does not."""

    def _refused(self, module, feature):
        raise toolset.files.ToolUnavailable(f"{feature} is unavailable on this machine (could not load '{module}': blocked)")

    def test_pywin32_is_used_where_it_loads(self):
        theirs = object()
        with mock.patch.object(toolset.files, "_need", lambda module, feature: theirs), mock.patch.dict(os.environ, {"EUSTACE_COM": ""}):
            self.assertIs(toolset.com.client("Outlook support"), theirs)

    def test_where_pywin32_is_refused_windows_gets_the_built_in_way_and_nothing_else_changes_its_words(self):
        with mock.patch.object(toolset.files, "_need", self._refused):
            with mock.patch.object(toolset.com.os, "name", "nt"):
                self.assertIs(toolset.com.client("Outlook support"), toolset.com.BUILT_IN)
            with mock.patch.object(toolset.com.os, "name", "posix"), self.assertRaises(toolset.files.ToolUnavailable) as raised:
                toolset.com.client("Outlook support")
            self.assertIn("Outlook support is unavailable on this machine", str(raised.exception))

    def test_the_switch_for_trying_the_built_in_way_passes_pywin32_over(self):
        with mock.patch.object(toolset.files, "_need", lambda module, feature: self.fail("pywin32 was asked for")), \
                mock.patch.object(toolset.com.os, "name", "nt"), mock.patch.dict(os.environ, {"EUSTACE_COM": "builtin"}):
            self.assertIs(toolset.com.client("Outlook support"), toolset.com.BUILT_IN)

    def test_the_tools_ask_here_and_nowhere_else(self):
        source = program_source()
        for name in ("win32com.client", "pythoncom", "win32print"):
            self.assertEqual(source.count(f'_pywin32("{name}"'), 1, name)
            self.assertEqual(source.count(f'_need("{name}"'), 1 if name == "win32com.client" else 0, name)   # off Windows, for its words
        self.assertNotIn("import win32", source)
        self.assertNotIn("import pythoncom", source)


class DateTests(unittest.TestCase):
    def test_windows_date_numbers_are_the_clock_time_they_stand_for(self):
        for days, want in ((0.0, datetime(1899, 12, 30)), (46379.427083333336, datetime(2026, 12, 23, 10, 15)),
                           (46379.99998842592, datetime(2026, 12, 23, 23, 59, 59)), (2.5, datetime(1900, 1, 1, 12)),
                           (-1.25, datetime(1899, 12, 29, 6))):
            self.assertEqual(toolset.com._to_date(days), want, days)
        # what the tools show: the first 19 characters, as with pywin32's own dates
        self.assertEqual(str(toolset.com._to_date(46379.427083333336))[:19], "2026-12-23 10:15:00")

    def test_a_date_goes_out_and_comes_back_the_same(self):
        for when in (datetime(2026, 12, 23, 10, 15), datetime(2027, 1, 4, 7, 30, 59), datetime(1999, 12, 31, 23, 59, 59)):
            self.assertEqual(toolset.com._to_date(toolset.com._from_date(when)), when)

    def test_a_class_id_is_read_as_windows_writes_it(self):
        guid = toolset.com._guid("{00020400-0000-0000-C000-000000000046}")
        self.assertEqual((guid.a, guid.b, guid.c, bytes(guid.d)), (0x20400, 0, 0, b"\xc0\x00\x00\x00\x00\x00\x00\x46"))


def _script(make, folder):
    """The same things done to the same kinds of object, whoever makes the objects. Returns what came back."""
    seen = []
    d = make("Scripting.Dictionary")
    seen.append(("empty", d.Count, d.CompareMode))
    d.CompareMode = 1
    seen.append(("mode", d.CompareMode))
    inner = make("Scripting.Dictionary")
    inner.Add("deep", "value")
    for key, value in (("text", "two"), ("int", 7), ("float", 2.5), ("yes", True), ("no", False), ("empty text", ""),
                       ("accents", "caf\u00e9 \u2605 \u65e5\u672c"), ("two units", "a\U0001F600b"), ("big", 2**40), ("negative", -3), ("nothing", None),
                       ("when", datetime(2026, 12, 23, 10, 15, 0)), ("list", ["x", 2, True]), ("object", inner)):
        d.Add(key, value)
    seen.append(("count", d.Count, len(d)))
    for key in ("text", "int", "float", "yes", "no", "empty text", "accents", "two units", "big", "negative", "nothing"):
        value = d.Item(key)
        seen.append((key, type(value).__name__, value))
    seen.append(("when", str(d.Item("when"))[:19]))
    seen.append(("list", tuple(d.Item("list"))))
    seen.append(("object", d.Item("object").Item("deep"), d.Item("object").Count))
    seen.append(("default member", d("text"), d["int"]))
    seen.append(("exists", d.Exists("text"), d.Exists("TEXT"), d.Exists("absent")))
    seen.append(("keys", tuple(d.Keys())))
    seen.append(("walked", tuple(key for key in d)))
    d.Remove("text")
    seen.append(("removed", d.Count, d.Exists("text")))
    try:
        d.Add("int", 1)
        seen.append(("duplicate", "no error"))
    except Exception:
        seen.append(("duplicate", "error"))
    seen.append(("unknown name", hasattr(d, "NoSuchMember")))

    fso = make("Scripting.FileSystemObject")
    seen.append(("exists", fso.FileExists(os.path.join(folder, "one.txt")), fso.FileExists(os.path.join(folder, "none.txt"))))
    there = fso.GetFolder(folder)
    files = there.Files
    seen.append(("files", files.Count, sorted(f.Name for f in files)))
    one = fso.GetFile(os.path.join(folder, "one.txt"))
    seen.append(("file", one.Name, one.Size, str(one.DateLastModified)[:19], one.ParentFolder.Path.lower() == folder.lower()))
    one.Name = "renamed.txt"
    seen.append(("renamed", sorted(os.listdir(folder))))
    fso.GetFile(os.path.join(folder, "renamed.txt")).Name = "one.txt"
    seen.append(("built", fso.BuildPath("C:\\a", "b.txt"), fso.GetExtensionName("x.tar.gz"), fso.GetBaseName("C:\\a\\b.txt")))
    shell = make("WScript.Shell")
    seen.append(("shell", shell.ExpandEnvironmentStrings("%SystemRoot%").lower(), shell.SpecialFolders("Desktop") != ""))
    # a service reached through objects that describe themselves fully: optional arguments left out, a query,
    # a collection walked, properties of each item
    wmi = make("WbemScripting.SWbemLocator").ConnectServer()
    found = wmi.ExecQuery("select Caption, NumberOfProcesses from Win32_OperatingSystem")
    seen.append(("wmi", found.Count, [(type(item.Caption).__name__, item.Caption, item.Path_.Class) for item in found]))
    seen.append(("wmi get", wmi.Get("Win32_Process").Path_.RelPath))
    return seen


@unittest.skipUnless(WINDOWS, "needs Windows")
class RealObjectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = os.path.realpath(self.tmp.name)
        for name, text in (("one.txt", "12345"), ("two.txt", "")):
            with open(os.path.join(self.folder, name), "w") as f:
                f.write(text)
        when = time.mktime((2026, 12, 23, 10, 15, 0, 0, 0, -1))
        os.utime(os.path.join(self.folder, "one.txt"), (when, when))

    def test_the_built_in_objects_give_what_pywin32_gives(self):
        try:
            import win32com.client
        except ImportError as e:
            self.skipTest(f"pywin32 does not load here: {e}")
        theirs = _script(win32com.client.Dispatch, self.folder)
        ours = _script(toolset.com.BUILT_IN.Dispatch, self.folder)
        self.assertEqual(len(ours), len(theirs))
        for mine, want in zip(ours, theirs):
            self.assertEqual(mine, want)

    def test_what_comes_back_is_what_is_expected_whatever_pywin32_would_say(self):
        seen = dict((row[0], row[1:]) for row in _script(toolset.com.BUILT_IN.Dispatch, self.folder))
        self.assertEqual(seen["count"], (14, 14))
        self.assertEqual(seen["two units"], ("str", "a\U0001F600b"))
        self.assertEqual(seen["wmi"][0], 1)
        self.assertEqual(seen["wmi get"], ("Win32_Process",))
        self.assertEqual(seen["text"], ("str", "two"))
        self.assertEqual(seen["yes"], ("bool", True))
        self.assertEqual(seen["big"], ("int", 2**40))
        self.assertEqual(seen["nothing"], ("NoneType", None))
        self.assertEqual(seen["accents"], ("str", "caf\u00e9 \u2605 \u65e5\u672c"))
        self.assertEqual(seen["when"], ("2026-12-23 10:15:00",))
        self.assertEqual(seen["list"], (("x", 2, True),))
        self.assertEqual(seen["object"], ("value", 1))
        self.assertEqual(seen["walked"], seen["keys"])
        self.assertEqual(seen["duplicate"], ("error",))
        self.assertEqual(seen["unknown name"], (False,))
        self.assertEqual(seen["files"], (2, ["one.txt", "two.txt"]))
        self.assertEqual(seen["file"], ("one.txt", 5, "2026-12-23 10:15:00", True))
        self.assertEqual(seen["built"], ("C:\\a\\b.txt", "gz", "b"))

    def test_a_refusal_carries_the_other_programs_own_words(self):
        d = toolset.com.BUILT_IN.Dispatch("Scripting.Dictionary")
        d.Add("a", 1)
        with self.assertRaises(toolset.com.ComError) as raised:
            d.Add("a", 2)
        self.assertNotIn("no description", str(raised.exception))   # this object gives a number and no words
        self.assertRegex(str(raised.exception), r"refused \((its error 457|error 0x[0-9A-F]{8}|.*already.*)\)")
        with self.assertRaises(AttributeError):
            d.NoSuchMember
        with self.assertRaises(AttributeError):
            d.NoSuchMember = 1
        with self.assertRaises(TypeError):
            d.Add("b", object())

    def test_a_program_that_is_not_installed_or_not_running_is_said_so(self):
        for call in (toolset.com.BUILT_IN.Dispatch, toolset.com.BUILT_IN.DispatchEx, toolset.com.BUILT_IN.GetActiveObject):
            with self.assertRaises(toolset.com.ComError) as raised:
                call("Eustace.NoSuchProgram")
            self.assertIn("is not installed on this PC", str(raised.exception))
        with self.assertRaises(toolset.com.ComError) as raised:
            toolset.com.BUILT_IN.GetActiveObject("Scripting.Dictionary")
        self.assertIn("is not running", str(raised.exception))

    def test_another_thread_can_use_objects_once_it_has_said_so(self):
        seen = []

        def work():
            try:
                with mock.patch.dict(os.environ, {"EUSTACE_COM": "builtin"}):
                    toolset.com.co_initialize()
                d = toolset.com.BUILT_IN.Dispatch("Scripting.Dictionary")
                d.Add("a", 1)
                seen.append(d.Count)
            except Exception as e:
                seen.append(e)
        thread = threading.Thread(target=work)
        thread.start()
        thread.join(60)
        self.assertEqual(seen, [1])

    def test_many_objects_come_and_go_without_harm(self):
        for _ in range(300):
            d = toolset.com.BUILT_IN.Dispatch("Scripting.Dictionary")
            d.Add("list", ["a" * 100] * 20)
            self.assertEqual(len(d.Item("list")), 20)
            self.assertEqual([key for key in d], ["list"])

    def test_the_default_printer_is_read_the_same_without_pywin32(self):
        try:
            import win32print
        except ImportError as e:
            self.skipTest(f"pywin32 does not load here: {e}")
        with mock.patch.dict(os.environ, {"EUSTACE_COM": "builtin"}):
            ours = toolset.com.default_printer()
        self.assertIsInstance(ours, str)
        try:
            want = str(win32print.GetDefaultPrinter() or "")
        except Exception as e:
            self.skipTest(f"pywin32 could not read it here ({e}); without pywin32 it reads {ours!r}")
        self.assertEqual(ours, want)
        with mock.patch.dict(os.environ, {"EUSTACE_COM": ""}):
            self.assertEqual(toolset.com.default_printer(), want)


if __name__ == "__main__":
    unittest.main()
