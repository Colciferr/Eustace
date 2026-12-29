"""Outlook reads and drafts: what a calendar line says, which appointments belong to a day, how drafts are
ordered and kept, and what Eustace says when Outlook cannot be reached."""
import os
import time
import unittest
from datetime import datetime
from unittest import mock

from _harness import RecordingApproval, sandbox
from eustace import agent, security, toolset


class Event:
    def __init__(self, subject, start, end, all_day=False, busy=2, where=""):
        self.Subject, self.Start, self.End, self.AllDayEvent, self.BusyStatus, self.Location = subject, start, end, all_day, busy, where


class Items:
    """A folder's items as Outlook hands them over: sorted, filtered, then walked one at a time."""

    def __init__(self, items):
        self.items, self.sorted_by, self.at = list(items), [], 0

    def Sort(self, prop, descending=False):
        self.sorted_by.append(prop)

    def Restrict(self, query):
        return self

    def GetFirst(self):
        self.at = 0
        return self.GetNext()

    def GetNext(self):
        self.at += 1
        return self.items[self.at - 1] if self.at <= len(self.items) else None


def folder(items):
    return type("Folder", (), {"Items": Items(items)})()


def lines(events, start="2026-12-08 00:00", end="2026-12-08 23:59", limit=50):
    found, _ = toolset.outlook._calendar_events(folder(events), datetime.strptime(start, "%Y-%m-%d %H:%M"), datetime.strptime(end, "%Y-%m-%d %H:%M"), limit)
    return [line for _, line in found]


class CalendarLineTests(unittest.TestCase):
    def test_a_meeting_within_one_day_names_the_day_once(self):
        self.assertEqual(lines([Event("Stand-up", "2026-12-08 09:00:00", "2026-12-08 09:30:00")]), ["- 2026-12-08 09:00 to 09:30 (Busy): **Stand-up**"])

    def test_a_meeting_past_midnight_names_both_days(self):
        self.assertIn("2026-12-08 22:00 to 2026-12-09 01:00", lines([Event("Cutover", "2026-12-08 22:00:00", "2026-12-09 01:00:00")])[0])

    def test_an_all_day_event_shows_its_days_and_not_two_midnights(self):
        one, three = lines([Event("Site visit", "2026-12-08 00:00:00", "2026-12-09 00:00:00", True, 0, "Gate 3"),
                            Event("Leave", "2026-12-08 00:00:00", "2026-12-11 00:00:00", True, 3)])
        self.assertEqual(one, "- 2026-12-08 [ALL DAY] (Free): **Site visit** @ Gate 3")
        self.assertEqual(three, "- 2026-12-08 to 2026-12-10 [ALL DAY] (Out of Office): **Leave**")

    def test_yesterdays_all_day_event_is_not_todays(self):
        # Outlook's filter takes an event that ends at the very minute the day starts; it is over
        found = lines([Event("Yesterday off", "2026-12-07 00:00:00", "2026-12-08 00:00:00", True),
                       Event("Late call", "2026-12-07 23:00:00", "2026-12-08 00:00:00"),
                       Event("Overnight", "2026-12-07 23:00:00", "2026-12-08 00:30:00"),
                       Event("Midnight reminder", "2026-12-08 00:00:00", "2026-12-08 00:00:00")])
        self.assertEqual([line.split("**")[1] for line in found], ["Overnight", "Midnight reminder"])

    def test_a_date_with_a_time_zone_reads_the_same(self):
        self.assertIn("2026-12-08 09:00 to 09:30", lines([Event("Sync", "2026-12-08 09:00:00+00:00", "2026-12-08 09:30:00+00:00")])[0])

    def test_skipped_events_do_not_count_toward_the_limit(self):
        events = [Event("Old", "2026-12-07 00:00:00", "2026-12-08 00:00:00", True)] * 3 + [Event("Now", "2026-12-08 10:00:00", "2026-12-08 11:00:00")]
        self.assertEqual(len(lines(events, limit=1)), 1)
        self.assertIn("Now", lines(events, limit=1)[0])


class TodayMeetingTests(unittest.TestCase):
    def test_todays_date_and_busy_are_left_out(self):
        m = agent.board._meeting
        self.assertEqual(m("- 2026-12-08 09:00 to 09:30 (Busy): **Stand-up** @ Room 2", "2026-12-08"), "09:00 to 09:30: Stand-up @ Room 2")
        self.assertEqual(m("- 2026-12-08 13:00 to 14:00 (Tentative): **Review**", "2026-12-08"), "13:00 to 14:00 (Tentative): Review")
        self.assertEqual(m("- 2026-12-08 [ALL DAY] (Free): **Site visit**", "2026-12-08"), "All day (Free): Site visit")
        self.assertEqual(m("- 2026-12-07 23:00 to 2026-12-08 00:30 (Busy): **Overnight**", "2026-12-08"), "2026-12-07 23:00 to 2026-12-08 00:30: Overnight")
        self.assertEqual(m("- 2026-12-08 to 2026-12-10 [ALL DAY] (Out of Office): **Leave**", "2026-12-08"), "to 2026-12-10 All day (Out of Office): Leave")

    def test_a_subject_with_brackets_and_colons_stays_whole(self):
        self.assertEqual(agent.board._meeting("- 2026-12-08 09:00 to 09:30 (Busy): **Plan (draft): part 2**", "2026-12-08"), "09:00 to 09:30: Plan (draft): part 2")

    def test_a_line_of_another_shape_is_left_alone(self):
        self.assertEqual(agent.board._meeting("something else", "2026-12-08"), "something else")


class ReachTests(unittest.TestCase):
    def test_an_outlook_error_is_said_in_words_not_numbers(self):
        class ComError(Exception):
            def __init__(self):
                super().__init__(-2147352567, "Exception occurred.", (4096, "Microsoft Outlook", "The operation failed.", None, 0, -2147467259), None)
                self.strerror, self.excepinfo = "Exception occurred.", self.args[2]
        self.assertEqual(toolset.outlook._plain(ComError()), "The operation failed.")
        plain = type("E", (Exception,), {"strerror": "Invalid class string", "excepinfo": None})(-2147221005, "Invalid class string", None, None)
        self.assertEqual(toolset.outlook._plain(plain), "Invalid class string")
        self.assertEqual(toolset.outlook._plain(RuntimeError("no window")), "no window")
        self.assertEqual(toolset.outlook._plain(KeyError()), "KeyError")

    def test_outlook_that_cannot_be_reached_says_what_to_do(self):
        with mock.patch.object(toolset.com, "client", side_effect=RuntimeError("it is not installed")):
            with self.assertRaises(RuntimeError) as caught:
                toolset.outlook._get_outlook_ns()
        self.assertEqual(str(caught.exception), "Outlook could not be reached (it is not installed). Open classic Outlook, then try again.")


class Mail:
    def __init__(self, subject, received="4501-01-01 00:00:00", changed=""):
        self.Subject, self.ReceivedTime, self.LastModificationTime, self.UnRead = subject, received, changed, False
        self.MessageClass, self.Categories, self.EntryID = "IPM.Note", "", "AB" * 20


class MailListTests(unittest.TestCase):
    def test_drafts_are_ordered_and_dated_by_when_they_were_last_changed(self):
        box = folder([Mail("Reply to Dana", changed="2026-12-08 08:15:00")])
        found, _ = toolset.outlook._recent_mail(box, 20, by="LastModificationTime")
        self.assertEqual(box.Items.sorted_by, ["[LastModificationTime]"])
        self.assertEqual(found[0]["received"], "2026-12-08 08:15:00")

    def test_other_folders_still_go_by_when_mail_was_received(self):
        box = folder([Mail("Quote", received="2026-12-08 07:00:00", changed="2026-12-09 00:00:00")])
        found, _ = toolset.outlook._recent_mail(box, 20)
        self.assertEqual((box.Items.sorted_by, found[0]["received"]), (["[ReceivedTime]"], "2026-12-08 07:00:00"))

    def _list(self, items, **said):
        ns = object()
        with sandbox(), mock.patch.object(toolset.outlook, "_get_outlook_ns", lambda: (None, ns)), \
                mock.patch.object(toolset.mailsetup, "_mail_folder", lambda ns, name: folder(items)):
            return toolset.outlook.list_inbox(**said)

    def test_no_match_says_how_far_it_looked(self):
        out = self._list([Mail("Quote"), Mail("Lunch")], subject_filter="fiber")
        self.assertEqual(out, "No matching emails among the 2 newest in Outlook Inbox. Older emails were not looked at.")

    def test_an_empty_folder_is_called_empty(self):
        self.assertEqual(self._list([]), "Outlook Inbox is empty.")


class DraftTests(unittest.TestCase):
    def _draft(self, mail, to="dana@example.com"):
        app = type("App", (), {"CreateItem": lambda self, kind: mail})()
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval), mock.patch.object(toolset.outlook, "_get_outlook_ns", lambda: (app, None)):
            return toolset.outlook.create_draft_email("Status", "All on track.", to_hint=to), approval.calls[0][1]

    def test_a_draft_is_saved_before_it_is_shown_and_never_sent(self):
        did = []

        class Draft:
            def Save(self):
                did.append("save")

            def Display(self):
                did.append("show")

            def Send(self):
                did.append("send")
        mail = Draft()
        result, asked = self._draft(mail)
        self.assertEqual(did, ["save", "show"])
        self.assertEqual((mail.To, mail.Body), ("dana@example.com", "All on track."))
        self.assertIn("To: dana@example.com", asked)
        self.assertNotIn("add in Outlook", asked)
        self.assertIn("The To line is filled in. It is saved in the Drafts folder.", result)

    def test_a_refused_to_line_and_a_refused_save_are_both_said(self):
        class Draft:
            def __setattr__(self, name, value):
                if name == "To":
                    raise PermissionError("blocked")
                object.__setattr__(self, name, value)

            def Save(self):
                raise RuntimeError("no")

            def Display(self):
                pass
        mail = Draft()
        result, _ = self._draft(mail)
        self.assertTrue(mail.Body.startswith("[Suggested To: dana@example.com]"))
        self.assertIn("named at the top of the body", result)
        self.assertIn("not in the Drafts folder until the user saves it", result)

    def test_no_recipient_says_nothing_about_the_to_line(self):
        class Draft:
            Save = Display = lambda self: None
        result, asked = self._draft(Draft(), to="")
        self.assertNotIn("To", asked.replace("Status", ""))
        self.assertNotIn("To line", result)


class SaveEmailToolTests(unittest.TestCase):
    """save_email: the model's way to get an email as a file, behind a yes."""
    ID = "00" + "AB" * 20

    def _run(self, approval, saved=None, why="", folder=""):
        calls = []

        def save(entry_id, where, same=None):
            calls.append((entry_id, where))
            return (saved or "", why)
        item = type("Item", (), {"Subject": "Quote PRC-2026-0417 \x1b[2J"})()
        ns = type("NS", (), {"GetItemFromID": lambda self, entry_id: item})()
        with mock.patch.object(toolset.outlook, "_get_outlook_ns", lambda: (None, ns)), mock.patch.object(toolset.emailpdf, "save_email_file", save):
            return toolset.emailpdf.save_email(f" {self.ID} ", folder), calls

    def test_it_asks_with_the_subject_and_the_folder_then_saves(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval) as (ws, _):
            result, calls = self._run(approval, saved="Quote.msg")
            self.assertEqual(calls, [(self.ID, calls[0][1])])
            self.assertTrue(os.path.samefile(calls[0][1], ws))
        title, detail, _ = approval.calls[0]
        self.assertIn("Save Outlook email as a file: Quote PRC-2026-0417", title)
        self.assertNotIn("\x1b", title)
        self.assertIn("Nothing in Outlook is changed", detail)
        self.assertIn("Success: saved the email as 'Quote.msg'. Call `read_file`", result)

    def test_a_no_saves_nothing(self):
        approval = RecordingApproval(default=False)
        with sandbox(approval=approval):
            result, calls = self._run(approval, saved="Quote.msg")
        self.assertEqual((calls, result), ([], "Operation aborted: User did NOT approve saving the Outlook email."))

    def test_a_failed_save_names_the_other_way(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval):
            result, _ = self._run(approval, why="Outlook has no window open.")
        self.assertIn("Error saving the email: Outlook has no window open. The other way: the user drags the email", result)

    def test_bad_input_is_refused_before_anything_is_asked(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval) as (ws, _):
            self.assertIn("needs the EntryID", toolset.emailpdf.save_email("the one about the quote"))
            self.assertIn("is not a folder", self._run(approval, folder="nowhere")[0])
            self.assertTrue(self._run(approval, folder=os.path.join("..", "..", "elsewhere"))[0].startswith(("Error", "Security", "Operation aborted")))
        self.assertEqual(approval.calls, [])

    def test_the_model_is_offered_it_with_the_outlook_tools_and_told_of_it(self):
        self.assertIn("save_email", agent.groups.TOOL_GROUPS["outlook"]["tools"])
        self.assertIn("save_email", agent.groups.load_tools.__doc__)
        self.assertEqual(security.permissions.UNTRUSTED_TOOLS["save_email"], "email subject lines")
        self.assertIn("save it as a .msg file (the outlook tools have one for that; in a project the file is kept as the project's record)", toolset.plan.PLAN_GUIDANCE)


class ClipboardTests(unittest.TestCase):
    def test_only_a_clipboard_of_text_or_nothing_may_be_borrowed(self):
        holds = toolset.desktop._clipboard_holds_other
        with mock.patch.object(toolset.desktop, "_user32") as user32:
            user32.CountClipboardFormats.return_value = 3
            self.assertTrue(holds(None))            # could not be read: not known to be safe
            self.assertFalse(holds("some text"))    # text is put back afterwards
            self.assertTrue(holds(""))              # a picture or copied files: nothing to put back
            user32.CountClipboardFormats.return_value = 0
            self.assertFalse(holds(""))             # empty
            user32.CountClipboardFormats.side_effect = OSError()
            self.assertFalse(holds(""))

    def test_an_empty_clipboard_that_was_borrowed_is_empty_again_and_can_be_borrowed_twice(self):
        # The copy route once put "" back on a clipboard that had held nothing. Windows keeps that as a text entry
        # with no characters, which the check above takes for a picture or copied files, so the second email (and
        # every one after it) was refused until the user copied some text. This runs on the real clipboard.
        desk, mail = toolset.desktop, toolset.emailpdf

        read = desk._clipboard_text_raw

        def held():     # Windows' own clipboard history opens the clipboard for a moment after each change
            for _ in range(40):
                text = read()
                if text is not None:
                    return text
                time.sleep(0.05)

        was = held()
        if desk._clipboard_holds_other(was):
            self.skipTest("the clipboard is in use, or holds something that is not text")

        class Window:
            """As much of Outlook's window as the copy route asks of it. Its Copy command puts something on the clipboard."""
            class Selection:
                Count = 1

                @staticmethod
                def Item(_):
                    return mock.Mock(EntryID="AB12")

            class CommandBars:
                @staticmethod
                def ExecuteMso(_):
                    desk._set_clipboard_text("the email, as Outlook copies it")

            IsItemSelectableInView = ClearSelection = AddToSelection = staticmethod(lambda *_: True)

        try:
            if desk._set_clipboard_text("something"):
                self.skipTest("this session has no clipboard to write to")
            desk._give_clipboard_back("")                           # start from a clipboard that holds nothing
            self.assertEqual(held(), "")
            with mock.patch.object(toolset.outlook, "_outlook_window", lambda app: Window), \
                    mock.patch.object(toolset.outlook, "_com_items", lambda found: []), \
                    mock.patch.object(mail, "_clipboard_email_to", lambda path: None), \
                    mock.patch.object(desk, "_clipboard_text_raw", held):
                for _ in range(2):      # the second one is the one that was refused
                    mail._msg_by_copying(None, None, mock.Mock(EntryID="AB12"), "email.msg")
                    self.assertEqual(held(), "")
                    self.assertFalse(desk._clipboard_holds_other(""))
                desk._set_clipboard_text("the user's own text")
                mail._msg_by_copying(None, None, mock.Mock(EntryID="AB12"), "email.msg")
                self.assertEqual(held(), "the user's own text")     # text is still put back
        finally:
            desk._give_clipboard_back(was)


if __name__ == "__main__":
    unittest.main()
