"""Mail folders, categories, and rules in Outlook (2.1.0), against a stand-in for Outlook's COM objects."""
import types
import unittest

from _harness import RecordingApproval, sandbox, output
from eustace import core, security, toolset


class Coll:
    """A 1-based Outlook COM collection."""

    def __init__(self, *members):
        self.members = list(members)

    @property
    def Count(self):
        return len(self.members)

    def Item(self, i):
        return self.members[i - 1]


class Mail:
    MessageClass, Categories = "IPM.Note", ""

    def __init__(self, subject, unread=False):
        self.Subject, self.UnRead, self.ReceivedTime, self.EntryID = subject, unread, "2026-11-30 09:00:00", "ID-" + subject


class Items:
    def __init__(self, mails):
        self._mails, self._at = list(mails), 0

    def Sort(self, prop, descending=False):
        pass

    def GetFirst(self):
        self._at = 0
        return self.GetNext()

    def GetNext(self):
        self._at += 1
        return self._mails[self._at - 1] if self._at <= len(self._mails) else None


class Folder:
    def __init__(self, name, *subfolders, mails=()):
        self.Name, self.Parent, self.Items = name, None, Items(mails)
        self.Folders = Coll(*subfolders)
        self.Folders.Add = self._add
        for sub in subfolders:
            sub.Parent = self

    def _add(self, name):
        new = Folder(name)
        new.Parent = self
        self.Folders.members.append(new)
        return new

    @property
    def FolderPath(self):
        return (self.Parent.FolderPath if self.Parent else "\\") + "\\" + self.Name


class Part:
    """One condition or action of a rule."""

    def __init__(self, people=False):
        self.Enabled, self._people = False, people
        self.Text = self.Address = self.Categories = self.Folder = None

    @property
    def Recipients(self):
        raise AssertionError("a part that holds people was opened")


class Parts:
    """RuleConditions or RuleActions: a fixed set, each member switched off until a rule uses it."""

    def __init__(self):
        object.__setattr__(self, "_parts", {})

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return self._parts.setdefault(name, Part(people=name in ("From", "SentTo", "Forward", "Redirect")))

    @property
    def Count(self):
        return len(self._parts)

    def Item(self, i):
        return list(self._parts.values())[i - 1]


class Rule:
    RuleType, IsLocalRule = 0, False

    def __init__(self, name, enabled=True):
        self.Name, self.Enabled = name, enabled
        self.Conditions, self.Actions, self.Exceptions = Parts(), Parts(), Parts()


class Rules(Coll):
    def __init__(self, store):
        super().__init__(*store.saved)
        self._store = store

    def Create(self, name, kind):
        rule = Rule(name, enabled=False)
        rule.kind = kind
        self.members.append(rule)
        return rule

    def Remove(self, name):
        self.members = [r for r in self.members if r.Name != name]

    def Save(self, show_progress=False):
        if self._store.save_error:
            raise self._store.save_error
        self._store.saved = list(self.members)
        self._store.saves += 1


class Store:
    def __init__(self, *rules):
        self.saved, self.saves, self.save_error, self.rules_error = list(rules), 0, None, None

    def GetRules(self):
        if self.rules_error:
            raise self.rules_error
        return Rules(self)


class NS:
    def __init__(self):
        self.acas = Folder("ACAS", mails=[Mail("ACAS scan results"), Mail("ACAS plugin update", unread=True)])
        self.inbox = Folder("Inbox", Folder("Projects", self.acas), Folder("Alerts"), mails=[Mail("Staff meeting")])
        self.sent = Folder("Sent Items", mails=[Mail("RE: Staff meeting")])
        self.deleted = Folder("Deleted Items", Folder("Alerts"))
        self.archive = Folder("Archive", Folder("2025"))
        self.root = Folder("cole@example.mil", self.inbox, self.sent, self.deleted, self.archive)
        self.Categories = Coll(types.SimpleNamespace(Name="PM-Montiel", Color=8), types.SimpleNamespace(Name="Old", Color=-1))
        self.Categories.Add = lambda name, color=None: self.Categories.members.append(
            types.SimpleNamespace(Name=name, Color=color))
        existing = Rule("Leave requests")
        existing.Conditions.Subject.Enabled, existing.Conditions.Subject.Text = True, ("leave", "pass")
        existing.Conditions.From.Enabled = True
        existing.Actions.MoveToFolder.Enabled, existing.Actions.MoveToFolder.Folder = True, self.acas
        existing.Actions.Forward.Enabled = True
        self.DefaultStore = Store(existing, Rule("Old newsletter", enabled=False))

    def GetDefaultFolder(self, kind):
        return {6: self.inbox, 5: self.sent, 3: self.deleted}[kind]


class OutlookCase(unittest.TestCase):
    def setUp(self):
        self.ns = NS()
        self.saved = toolset.outlook._get_outlook_ns, core.env.DEV_MODE
        toolset.outlook._get_outlook_ns = lambda: (None, self.ns)

    def tearDown(self):
        toolset.outlook._get_outlook_ns, core.env.DEV_MODE = self.saved

    def rule(self, name):
        return next((r for r in self.ns.DefaultStore.saved if r.Name == name), None)


class MailFolderTests(OutlookCase):
    def test_no_folder_is_still_the_inbox(self):
        with sandbox():
            out = toolset.outlook.list_inbox()
        self.assertIn("Outlook Inbox (1 shown", out)
        self.assertIn("Staff meeting", out)

    def test_a_well_known_name_a_path_and_a_bare_folder_name(self):
        with sandbox():
            self.assertIn("RE: Staff meeting", toolset.outlook.list_inbox(folder="sent items"))
            for wanted in ("Inbox/Projects/ACAS", "inbox\\projects\\acas", "Projects/ACAS", "ACAS",
                           "cole@example.mil/Inbox/Projects/ACAS"):
                with self.subTest(wanted=wanted):
                    out = toolset.outlook.list_inbox(folder=wanted)
                    self.assertIn("Outlook Inbox/Projects/ACAS (2 shown", out)
                    self.assertIn("ACAS scan results", out)
            self.assertIn("ACAS plugin update", toolset.outlook.list_inbox(folder="ACAS", unread_only=True))
            self.assertNotIn("scan results", toolset.outlook.list_inbox(folder="ACAS", unread_only=True))

    def test_a_name_that_fits_two_folders_or_none_says_what_exists(self):
        with sandbox():
            none = toolset.outlook.list_inbox(folder="Finance")
            missing_part = toolset.outlook.list_inbox(folder="Inbox/Projects/Tanium")
            self.ns.archive.Folders.members.append(Folder("ACAS"))
            self.ns.archive.Folders.members[-1].Parent = self.ns.archive
            two = toolset.outlook.list_inbox(folder="ACAS")
        self.assertIn("no mail folder is named 'Finance'", none)
        self.assertIn("Inbox, Sent Items, Deleted Items, Archive", none)
        self.assertIn("Inbox/Projects", none)
        self.assertIn("has no folder named 'Tanium'. Folders there: ACAS", missing_part)
        self.assertIn("more than one folder is named 'ACAS'", two)
        self.assertIn("Archive/ACAS", two)

    def test_dev_mode_asks_before_any_folder(self):
        core.env.DEV_MODE = True
        toolset.outlook._get_outlook_ns = lambda: self.fail("Outlook was contacted without approval")
        with sandbox(approval=RecordingApproval(default=False)):
            for call in (lambda: toolset.outlook.list_inbox(folder="Sent Items"), toolset.mailsetup.manage_outlook_categories, toolset.mailsetup.manage_outlook_rules):
                self.assertIn("Operation aborted", call())


class CategoryTests(OutlookCase):
    def test_list_names_each_with_its_color(self):
        with sandbox():
            out = toolset.mailsetup.manage_outlook_categories()
        self.assertIn("- PM-Montiel (blue)", out)
        self.assertIn("- Old (no color)", out)

    def test_add_asks_once_skips_what_exists_and_reads_colors_in_words(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval):
            out = toolset.mailsetup.manage_outlook_categories("add", [
                {"name": "Auto-Alert", "color": "Dark Grey"}, {"name": "pm-montiel", "color": "red"},
                {"name": "Tasker", "color": "darkblue"}, {"name": "FYI"}, "Suspense"])
        added = {c.Name: c.Color for c in self.ns.Categories.members[2:]}
        self.assertEqual(added, {"Auto-Alert": 14, "Tasker": 23, "FYI": None, "Suspense": None})
        self.assertEqual(len(approval.calls), 1)
        self.assertEqual(approval.always_ask, [True])          # "approve all this turn" never covers it
        self.assertIn("Add 4 Outlook categories", approval.calls[0][0])
        self.assertIn("Auto-Alert", approval.calls[0][1])
        self.assertIn("added 4 Outlook categories", out)
        self.assertIn("Already existed, left as they are: pm-montiel", out)

    def test_nothing_is_added_without_a_yes_or_in_auto_mode_without_asking(self):
        approval = RecordingApproval(default=False)
        with sandbox(approval=approval):
            security.permissions.PERMISSION_MODE = "auto"
            out = toolset.mailsetup.manage_outlook_categories("add", [{"name": "Tasker"}])
        self.assertIn("Operation aborted", out)
        self.assertEqual(len(approval.calls), 1)
        self.assertEqual(len(self.ns.Categories.members), 2)

    def test_bad_input_is_refused_before_anything_is_asked(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval):
            for bad, said in (([{"name": "Tasker", "color": "mauve"}], "not a category color"),
                              ([{"name": "a, b"}], "cannot be a category name"), ([{"color": "red"}], "needs a name"),
                              ([], "needs categories"), ([{"name": "PM-Montiel"}], "Nothing to add")):
                with self.subTest(bad=bad):
                    self.assertIn(said, toolset.mailsetup.manage_outlook_categories("add", bad))
            self.assertIn("action must be", toolset.mailsetup.manage_outlook_categories("delete"))
        self.assertEqual(approval.calls, [])
        self.assertEqual(len(self.ns.Categories.members), 2)


class RuleListTests(OutlookCase):
    def test_rules_are_described_in_words_and_people_are_never_opened(self):
        with sandbox():
            out = toolset.mailsetup.manage_outlook_rules()
        self.assertIn("1. Leave requests\n", out)
        self.assertIn("the subject contains 'leave' or 'pass'", out)
        self.assertIn("it is from set people (Outlook does not let Eustace read who)", out)
        self.assertIn("move it to Inbox/Projects/ACAS", out)
        self.assertIn("FORWARD it", out)                       # a rule that sends mail away stands out
        self.assertIn("2. Old newsletter [OFF]", out)

    def test_no_rules_and_a_mailbox_that_is_offline(self):
        with sandbox():
            self.ns.DefaultStore.saved = []
            self.assertIn("no Outlook rules", toolset.mailsetup.manage_outlook_rules())
            self.ns.DefaultStore.rules_error = OSError("the server is unavailable")
            out = toolset.mailsetup.manage_outlook_rules()
        self.assertIn("could not open the rules", out)
        self.assertIn("the server is unavailable", out)


class RuleCreateTests(OutlookCase):
    def test_a_rule_that_tags_and_moves(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval):
            out = toolset.mailsetup.manage_outlook_rules("create", "Auto alerts", subject_contains=["ALERT", "alert", " Outage "],
                                           sender_address_contains="noreply@", to_me=True,
                                           assign_categories=["pm-montiel"], move_to_folder="Inbox/Alerts",
                                           stop_processing=True)
        rule = self.rule("Auto alerts")
        self.assertIsNotNone(rule, out)
        self.assertEqual((rule.kind, rule.Enabled), (0, True))
        self.assertEqual((rule.Conditions.Subject.Enabled, rule.Conditions.Subject.Text), (True, ["ALERT", "Outage"]))
        self.assertEqual((rule.Conditions.SenderAddress.Enabled, rule.Conditions.SenderAddress.Address), (True, ["noreply@"]))
        self.assertTrue(rule.Conditions.ToMe.Enabled)
        self.assertFalse(rule.Conditions.CC.Enabled)
        self.assertEqual(rule.Actions.AssignToCategory.Categories, ["PM-Montiel"])   # the name as Outlook has it
        self.assertIs(rule.Actions.MoveToFolder.Folder, self.ns.inbox.Folders.members[1])
        self.assertTrue(rule.Actions.Stop.Enabled)
        self.assertEqual(self.ns.DefaultStore.saves, 1)
        title, detail, _ = approval.calls[0]
        self.assertEqual(approval.always_ask, [True])
        self.assertIn("Create the Outlook rule 'Auto alerts'", title)
        for said in ("your name is in the To box", "the subject contains 'ALERT' or 'Outage'",
                     "the sender's address contains 'noreply@'", "tag it PM-Montiel", "move it to Inbox/Alerts",
                     "stop processing more rules", "/undo cannot put it back"):
            self.assertIn(said, detail)
        self.assertIn("Success", out)
        self.assertIn("mail already in the Inbox is not touched", out)
        self.assertEqual(len(self.ns.DefaultStore.saved), 3)   # the rules that were there are still there

    def test_a_folder_that_does_not_exist_yet_is_named_in_the_question_and_made_only_after_a_yes(self):
        approval = RecordingApproval(False, True)
        with sandbox(approval=approval):
            no = toolset.mailsetup.manage_outlook_rules("create", "Taskers", cc_me=True, move_to_folder="Inbox/Projects/Taskers")
            self.assertEqual([f.Name for f in self.ns.inbox.Folders.members[0].Folders.members], ["ACAS"])
            self.assertIsNone(self.rule("Taskers"))
            yes = toolset.mailsetup.manage_outlook_rules("create", "Taskers", cc_me=True, move_to_folder="Inbox/Projects/Taskers")
        self.assertIn("Operation aborted", no)
        self.assertIn("The folder 'Taskers' does not exist yet. It will be made inside Inbox/Projects", approval.calls[0][1])
        made = self.ns.inbox.Folders.members[0].Folders.members[1]
        self.assertEqual(made.Name, "Taskers")
        self.assertIs(self.rule("Taskers").Actions.MoveToFolder.Folder, made)
        self.assertIn("The folder 'Inbox/Projects/Taskers' was made", yes)

    def test_a_new_folder_given_by_name_alone_goes_in_the_inbox_and_a_missing_parent_is_an_error(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval):
            toolset.mailsetup.manage_outlook_rules("create", "Suspenses", to_me=True, move_to_folder="Suspenses")
            bad = toolset.mailsetup.manage_outlook_rules("create", "Other", to_me=True, move_to_folder="Nowhere/Deep/Leaf")
        self.assertEqual(self.ns.inbox.Folders.members[-1].Name, "Suspenses")
        self.assertIn("no mail folder is named 'Nowhere'", bad)
        self.assertIsNone(self.rule("Other"))
        self.assertEqual(len(approval.calls), 1)

    def test_what_cannot_be_a_rule_is_refused_before_anything_is_asked(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval):
            cases = (
                (dict(name="Everything", assign_categories=["PM-Montiel"]), "needs at least one condition"),
                (dict(name="Nothing to do", to_me=True), "needs something to do"),
                (dict(name="", to_me=True, move_to_folder="Inbox"), "needs the rule's name"),
                (dict(name="leave requests", to_me=True, move_to_folder="Inbox/Alerts"), "already exists"),
                (dict(name="Tagged", to_me=True, assign_categories=["Tasker"]), "no category named 'Tasker'"),
                (dict(name="Words", subject_contains=[1, 2], move_to_folder="Inbox/Alerts"), "must be a list of words"),
                (dict(name="Many", subject_contains=[f"w{i}" for i in range(21)], move_to_folder="Inbox/Alerts"), "at most 20"),
                (dict(name="Blank", subject_contains=["  ", ""], move_to_folder="Inbox/Alerts"), "needs at least one condition"),
            )
            for kwargs, said in cases:
                with self.subTest(said=said):
                    self.assertIn(said, toolset.mailsetup.manage_outlook_rules("create", **kwargs))
            self.assertIn("action must be", toolset.mailsetup.manage_outlook_rules("forward", "x"))
        self.assertEqual(approval.calls, [])
        self.assertEqual(self.ns.DefaultStore.saves, 0)

    def test_the_tool_cannot_make_a_rule_that_sends_or_deletes_mail(self):
        import inspect
        params = set(inspect.signature(toolset.mailsetup.manage_outlook_rules).parameters)
        self.assertEqual(params, {"action", "name", "to_me", "cc_me", "subject_contains", "body_or_subject_contains",
                                  "sender_address_contains", "assign_categories", "move_to_folder", "stop_processing"})
        with sandbox(approval=RecordingApproval(default=True)):
            toolset.mailsetup.manage_outlook_rules("create", "Alerts", body_or_subject_contains=["alert"], move_to_folder="Inbox/Alerts")
        rule = self.rule("Alerts")
        on = {name for name, part in rule.Actions._parts.items() if part.Enabled}
        self.assertEqual(on, {"MoveToFolder"})
        self.assertEqual({n for n, p in rule.Conditions._parts.items() if p.Enabled}, {"BodyOrSubject"})

    def test_a_refused_save_leaves_no_rule_and_says_how_to_make_it_by_hand(self):
        with sandbox(approval=RecordingApproval(default=True)):
            self.ns.DefaultStore.save_error = OSError("The operation failed")
            out = toolset.mailsetup.manage_outlook_rules("create", "Alerts", subject_contains=["alert"], move_to_folder="Inbox/Alerts")
        self.assertIn("did not accept the rule 'Alerts' (The operation failed). No rule was saved.", out)
        self.assertIn("Manage Rules & Alerts", out)
        self.assertIn("the subject contains 'alert'", out)
        self.assertIsNone(self.rule("Alerts"))

    def test_a_save_that_did_not_stick_is_not_called_a_success(self):
        with sandbox(approval=RecordingApproval(default=True)):
            real = Rules.Save
            Rules.Save = lambda self, show_progress=False: None
            try:
                out = toolset.mailsetup.manage_outlook_rules("create", "Alerts", subject_contains=["alert"], move_to_folder="Inbox/Alerts")
            finally:
                Rules.Save = real
        self.assertTrue(out.startswith("Error"), out)
        self.assertIn("is not in the mailbox's rules", out)

    def test_auto_mode_and_a_no_never_create_a_rule(self):
        approval = RecordingApproval(default=False)
        with sandbox(approval=approval):
            security.permissions.PERMISSION_MODE = "auto"
            out = toolset.mailsetup.manage_outlook_rules("create", "Alerts", subject_contains=["alert"], move_to_folder="Inbox/Alerts")
        self.assertIn("Operation aborted", out)
        self.assertEqual(len(approval.calls), 1)
        self.assertEqual(self.ns.DefaultStore.saves, 0)

    def test_phi_words_are_refused(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval):
            out = toolset.mailsetup.manage_outlook_rules("create", "Medical", subject_contains=["patient diagnosis MRN 12345"],
                                           move_to_folder="Inbox/Alerts")
        if security.guard.PHI_CONTENT_REGEX.search("patient diagnosis MRN 12345"):
            self.assertIn("Security Policy Block", out)
            self.assertEqual(approval.calls, [])


class RuleSwitchTests(OutlookCase):
    def test_switching_off_on_and_removing_each_ask_and_save(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval):
            off = toolset.mailsetup.manage_outlook_rules("disable", "leave requests")
            self.assertFalse(self.rule("Leave requests").Enabled)
            again = toolset.mailsetup.manage_outlook_rules("disable", "Leave requests")
            on = toolset.mailsetup.manage_outlook_rules("enable", "Leave requests")
            self.assertTrue(self.rule("Leave requests").Enabled)
            gone = toolset.mailsetup.manage_outlook_rules("remove", "Old newsletter")
        self.assertIn("switched off", off)
        self.assertIn("already off", again)
        self.assertIn("switched on", on)
        self.assertIn("removed", gone)
        self.assertEqual([r.Name for r in self.ns.DefaultStore.saved], ["Leave requests"])
        self.assertEqual(self.ns.DefaultStore.saves, 3)
        self.assertEqual(approval.always_ask, [True, True, True])
        self.assertIn("Switch off the Outlook rule 'Leave requests'", approval.calls[0][0])
        self.assertIn("the subject contains 'leave' or 'pass'", approval.calls[0][1])   # what the rule does is shown

    def test_a_no_changes_nothing_and_an_unknown_name_lists_the_rules(self):
        approval = RecordingApproval(default=False)
        with sandbox(approval=approval):
            no = toolset.mailsetup.manage_outlook_rules("remove", "Leave requests")
            unknown = toolset.mailsetup.manage_outlook_rules("remove", "Leave")
        self.assertIn("Operation aborted", no)
        self.assertIn("no Outlook rule is named 'Leave'. Rules: 'Leave requests', 'Old newsletter'", unknown)
        self.assertEqual(len(self.ns.DefaultStore.saved), 2)
        self.assertEqual(self.ns.DefaultStore.saves, 0)


class ToolListTests(unittest.TestCase):
    def test_the_new_tools_are_offered_to_the_model_with_their_parameters(self):
        by_name = {t["function"]["name"]: t["function"] for t in toolset.registry.TOOLS}
        self.assertIn("folder", by_name["list_inbox"]["parameters"]["properties"])
        self.assertEqual(by_name["manage_outlook_rules"]["parameters"]["properties"]["subject_contains"]["type"], "array")
        self.assertEqual(by_name["manage_outlook_categories"]["parameters"]["properties"]["categories"]["items"]["required"], ["name"])
        self.assertEqual(by_name["manage_outlook_rules"]["parameters"]["required"], [])


class AskingTests(unittest.TestCase):
    """A question asked without any other words used to appear with no name over it."""

    def test_a_bare_question_is_named_and_one_after_a_reply_is_not_named_twice(self):
        saved = toolset.web._ROUND["named"]
        try:
            with sandbox():
                toolset.web._ROUND["named"] = False
                from _harness import typed
                with typed("1", "1"):
                    toolset.web.ask_user("Use the list as it is?", ["Yes", "No"])
                    first = output()
                    toolset.web.ask_user("And the colors?", ["Yes", "No"])       # same reply: the name is already there
                    both = output()
                self.assertEqual(first.count("Eustace"), 1)
                self.assertLess(first.index("Eustace"), first.index("Use the list as it is?"))
                self.assertEqual(both.count("Eustace"), 1)
                toolset.web._ROUND["named"] = True                                # the model said something first
                with typed("1"):
                    toolset.web.ask_user("One more?", ["Yes", "No"])
                self.assertEqual(output().count("Eustace"), 1)
        finally:
            toolset.web._ROUND["named"] = saved
