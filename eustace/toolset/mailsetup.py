"""Outlook's mail folders, categories and rules."""

import re
from rich.markup import escape

import eustace.toolset.outlook  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, security, toolset

# ---------------------------------------------------------------------
# MAIL FOLDERS, CATEGORIES AND RULES. Folder names, the Master Category List and the rules collection are not on
# the Object Model Guard's protected list. Rule conditions that hold people (From, SentTo) and actions that send
# mail (Forward, Redirect) are: Eustace never reads who is in them and never creates them.
# ---------------------------------------------------------------------

_OL_FOLDER_INBOX = 6
_OL_MAIL_FOLDERS = {"inbox": 6, "sent items": 5, "sent": 5, "deleted items": 3, "deleted": 3, "trash": 3,
                    "drafts": 16, "outbox": 4, "junk email": 23, "junk": 23}   # OlDefaultFolders
_MAX_FOLDER_DEPTH = 4
_MAX_FOLDERS_SEARCHED = 500   # a name looked for across the mailbox stops here, so a huge mailbox cannot stall a call
_OL_RULE_RECEIVE = 0          # OlRuleType.olRuleReceive
_OL_CATEGORY_COLORS = {       # OlCategoryColor
    "red": 1, "orange": 2, "peach": 3, "yellow": 4, "green": 5, "teal": 6, "olive": 7, "blue": 8, "purple": 9,
    "maroon": 10, "steel": 11, "dark steel": 12, "gray": 13, "dark gray": 14, "black": 15, "dark red": 16,
    "dark orange": 17, "dark peach": 18, "dark yellow": 19, "dark green": 20, "dark teal": 21, "dark olive": 22,
    "dark blue": 23, "dark purple": 24, "dark maroon": 25,
}
_MAX_NEW_CATEGORIES = 25
_MAX_RULE_WORDS = 20
_MAX_RULE_WORD_CHARS = 100
OUTLOOK_SETUP_NOTE = ("[dim]This is saved in your mailbox, not in a file, so /undo cannot put it back. "
                      "You can change it in Outlook at any time.[/dim]")


def _folder_label(folder) -> str:
    """A mail folder the way a person would say it: "Inbox/Projects/ACAS" (the mailbox name is left off)."""
    parts = [p for p in str(toolset.outlook._safe_prop(folder, "FolderPath", "")).split("\\") if p]
    return "/".join(parts[1:]) or str(toolset.outlook._safe_prop(folder, "Name", "")).strip() or "(unnamed folder)"


def _subfolder(parent, name: str):
    wanted = name.casefold()
    try:
        subfolders = parent.Folders
    except Exception:
        return None
    return next((f for f in toolset.outlook._com_items(subfolders) if str(toolset.outlook._safe_prop(f, "Name", "")).strip().casefold() == wanted), None)


def _subfolder_names(parent) -> list[str]:
    try:
        return [str(toolset.outlook._safe_prop(f, "Name", "")).strip() for f in toolset.outlook._com_items(parent.Folders)]
    except Exception:
        return []


def _folder_parts(wanted: str) -> list[str]:
    return [p.strip() for p in re.split(r"[\\/]+", wanted or "") if p.strip()]


def _mail_folder(ns, wanted: str):
    """The mail folder a name refers to, in the user's own mailbox: a well-known name ("Sent Items"), a path
    ("Inbox/Projects/ACAS"), or the name of one folder anywhere in the mailbox ("ACAS"). No name means the Inbox.
    Raises LookupError, saying what does exist, when nothing or more than one folder fits."""
    inbox = ns.GetDefaultFolder(_OL_FOLDER_INBOX)
    parts = _folder_parts(wanted)
    if not parts:
        return inbox
    try:
        root = inbox.Parent
    except Exception:
        root = None
    if root is not None and len(parts) > 1 and parts[0].casefold() == str(toolset.outlook._safe_prop(root, "Name", "")).strip().casefold():
        parts = parts[1:]   # a path that starts with the mailbox's own name
    first, rest = parts[0], parts[1:]
    if first.casefold() in _OL_MAIL_FOLDERS:
        current = ns.GetDefaultFolder(_OL_MAIL_FOLDERS[first.casefold()])
    else:
        current = (_subfolder(root, first) if root is not None else None) or _subfolder(inbox, first)
        if current is None and not rest and root is not None:
            found, searched, level = [], 0, [root]
            for _ in range(_MAX_FOLDER_DEPTH):
                below = []
                for parent in level:
                    try:
                        subfolders = list(toolset.outlook._com_items(parent.Folders))
                    except Exception:
                        continue
                    for sub in subfolders:
                        searched += 1
                        if searched > _MAX_FOLDERS_SEARCHED:
                            break
                        if str(toolset.outlook._safe_prop(sub, "Name", "")).strip().casefold() == first.casefold():
                            found.append(sub)
                        below.append(sub)
                level = below
            if len(found) > 1:
                raise LookupError(f"more than one folder is named '{first}': "
                                  + ", ".join(_folder_label(f) for f in found[:10]) + ". Give the full path.")
            current = found[0] if found else None
        if current is None:
            top = ", ".join(n for n in (_subfolder_names(root) if root is not None else []) if n) or "(none found)"
            inside = ", ".join("Inbox/" + n for n in _subfolder_names(inbox) if n)
            raise LookupError(f"no mail folder is named '{first}'. Folders in this mailbox: {top}"
                              + (f". Inside the Inbox: {inside}" if inside else "") + ".")
    for name in rest:
        nxt = _subfolder(current, name)
        if nxt is None:
            there = ", ".join(n for n in _subfolder_names(current) if n) or "(no folders)"
            raise LookupError(f"'{_folder_label(current)}' has no folder named '{name}'. Folders there: {there}.")
        current = nxt
    return current


def _strings(value) -> list[str]:
    """A COM string array (or one string, or nothing) as a list of non-empty strings."""
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    try:
        return [str(v).strip() for v in value if str(v).strip()]
    except TypeError:
        return []


def _word_list(raw, what: str) -> tuple[list[str], str | None]:
    """The words or phrases of one rule condition, cleaned: (words, error)."""
    if raw is None or raw == "":
        return [], None
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)) or not all(isinstance(w, str) for w in raw):
        return [], f"Error: {what} must be a list of words or phrases."
    words: list[str] = []
    for word in (security.paths._sanitize_for_display(w).strip() for w in raw):
        if word and word.casefold() not in (w.casefold() for w in words):
            words.append(word)
    if len(words) > _MAX_RULE_WORDS:
        return [], f"Error: {what} takes at most {_MAX_RULE_WORDS} words or phrases."
    if any(len(w) > _MAX_RULE_WORD_CHARS for w in words):
        return [], f"Error: each entry of {what} must be {_MAX_RULE_WORD_CHARS} characters or fewer."
    return words, None


def _category_color(raw) -> tuple[int | None, str, str | None]:
    """(OlCategoryColor or None for Outlook's own pick, the color's name, error) for a color given in words."""
    name = " ".join(str(raw or "").replace("-", " ").replace("_", " ").casefold().replace("grey", "gray").split())
    if not name or name in ("none", "default", "any"):
        return None, "", None
    for known, number in _OL_CATEGORY_COLORS.items():
        if name == known or name.replace(" ", "") == known.replace(" ", ""):
            return number, known, None
    return None, "", f"Error: '{raw}' is not a category color. Colors: {', '.join(_OL_CATEGORY_COLORS)}."


def _master_categories(ns) -> list[tuple[str, str]]:
    """(name, color name) for every category in the user's Master Category List."""
    by_number = {number: name for name, number in _OL_CATEGORY_COLORS.items()}
    return [(str(toolset.outlook._safe_prop(c, "Name", "")).strip(), by_number.get(toolset.outlook._safe_prop(c, "Color", None), "no color"))
            for c in toolset.outlook._com_items(ns.Categories) if str(toolset.outlook._safe_prop(c, "Name", "")).strip()]


_CATEGORIES_SCHEMA = {
    "type": "array",
    "description": "For action 'add': the categories to create, each {\"name\": ..., \"color\": ...}. Color is optional.",
    "items": {"type": "object", "properties": {
        "name": {"type": "string", "description": "The category's name, as it will show in Outlook."},
        "color": {"type": "string", "description": "One of: " + ", ".join(_OL_CATEGORY_COLORS) + ". Leave out to let Outlook pick."},
    }, "required": ["name"]},
}


toolset.registry.OWN_SHAPES.add("manage_outlook_categories.categories")   # a category sent as its name alone is read
@toolset.registry.tool(
    "Checking Outlook categories",
    action="'list' (default) shows the categories that exist; 'add' creates new ones.",
    categories=_CATEGORIES_SCHEMA,
)
def manage_outlook_categories(action: str = "list", categories: list[dict] | None = None) -> str:
    """List the color categories (tags) in the user's Classic Outlook, or add new ones to the list. Adding a
    category does not tag any email: a rule from `manage_outlook_rules` does that for arriving mail. List first
    so you use the names that already exist."""
    try:
        action = str(action or "list").strip().lower()
        if action not in ("list", "add"):
            return "Error: action must be 'list' or 'add'."
        if action == "list":
            gate = toolset.outlook._dev_mode_gate("Outlook category names")
            if gate:
                return gate
            _, ns = toolset.outlook._get_outlook_ns()
            existing = _master_categories(ns)
            if not existing:
                return "Outlook has no categories yet."
            return f"Outlook categories ({len(existing)}):\n" + "\n".join(f"- {name} ({color})" for name, color in existing)

        if not isinstance(categories, list) or not categories:
            return "Error: 'add' needs categories: a list of {\"name\": ..., \"color\": ...}."
        if len(categories) > _MAX_NEW_CATEGORIES:
            return f"Error: add at most {_MAX_NEW_CATEGORIES} categories in one call."
        wanted: list[tuple[str, int | None, str]] = []
        for entry in categories:
            if isinstance(entry, str):
                entry = {"name": entry}
            if not isinstance(entry, dict):
                return "Error: each category must be {\"name\": ..., \"color\": ...}."
            name = " ".join(security.paths._sanitize_for_display(str(entry.get("name") or "")).split())
            if not name:
                return "Error: every category needs a name."
            if len(name) > 100 or "," in name or ";" in name:
                return f"Error: '{name[:40]}' cannot be a category name (100 characters at most, no commas or semicolons)."
            number, color, err = _category_color(entry.get("color"))
            if err:
                return err
            if name.casefold() not in (w[0].casefold() for w in wanted):
                wanted.append((name, number, color))
        phi_err = security.paths._check_phi_guardrail("Outlook categories", "\n".join(w[0] for w in wanted))
        if phi_err:
            return phi_err

        _, ns = toolset.outlook._get_outlook_ns()
        have = {name.casefold() for name, _ in _master_categories(ns)}
        new = [w for w in wanted if w[0].casefold() not in have]
        skipped = [w[0] for w in wanted if w[0].casefold() in have]
        if not new:
            return "Nothing to add: " + ", ".join(skipped) + " already exist" + ("s." if len(skipped) == 1 else ".")
        lines = "\n".join(f"  {escape(name)}" + (f" [dim]({color})[/dim]" if color else "") for name, _, color in new)
        plural = "y" if len(new) == 1 else "ies"
        if not security.permissions._permission("outlook_setup", f"Add {len(new)} Outlook categor{plural}", f"{lines}\n{OUTLOOK_SETUP_NOTE}"):
            return "Operation aborted: User did NOT approve adding the Outlook categories."
        added, failed = [], []
        for name, number, _ in new:
            try:
                ns.Categories.Add(name, number) if number is not None else ns.Categories.Add(name)
                added.append(name)
            except Exception as e:
                failed.append(f"{name} ({e})")
        if added:
            core.term.console.print(f"  [bold green]✓ Added to Outlook's categories: {escape(', '.join(added))}[/bold green]")
        parts = ([f"Success: added {len(added)} Outlook categor{'y' if len(added) == 1 else 'ies'}: {', '.join(added)}."] if added else []) \
            + ([f"Already existed, left as they are: {', '.join(skipped)}."] if skipped else []) \
            + ([f"Error: Outlook refused: {'; '.join(failed)}."] if failed else [])
        return " ".join(parts)
    except Exception as e:
        return f"Error with Outlook categories: {e}"


# (member of RuleConditions, how to say it, what it holds). People conditions are named but never opened.
_RULE_CONDITIONS = (
    ("ToMe", "your name is in the To box", ""), ("CC", "your name is in the Cc box", ""),
    ("ToOrCc", "your name is in the To or Cc box", ""), ("OnlyToMe", "it is sent only to you", ""),
    ("NotTo", "your name is not in the To box", ""),
    ("Subject", "the subject contains", "Text"), ("Body", "the body contains", "Text"),
    ("BodyOrSubject", "the subject or body contains", "Text"), ("MessageHeader", "the message header contains", "Text"),
    ("SenderAddress", "the sender's address contains", "Address"),
    ("RecipientAddress", "a recipient's address contains", "Address"),
    ("Category", "it has the category", "Categories"), ("AnyCategory", "it has any category", ""),
    ("HasAttachment", "it has an attachment", ""), ("MeetingInviteOrUpdate", "it is a meeting invitation or update", ""),
    ("Importance", "it has a set importance", ""), ("Account", "it came through a set account", ""),
    ("FormName", "it uses a set form", ""), ("SenderInAddressList", "the sender is in a set address list", ""),
    ("From", "it is from set people (Outlook does not let Eustace read who)", ""),
    ("SentTo", "it is sent to set people (Outlook does not let Eustace read who)", ""),
    ("FromAnyRSSFeed", "it is from any RSS feed", ""), ("FromRssFeed", "it is from a set RSS feed", ""),
    ("OnLocalMachine", "on this computer only", ""), ("OnOtherMachine", "on another computer only", ""),
)
_RULE_ACTIONS = (
    ("AssignToCategory", "tag it", "Categories"), ("ClearCategories", "clear its categories", ""),
    ("MoveToFolder", "move it to", "Folder"), ("CopyToFolder", "copy it to", "Folder"),
    ("Delete", "delete it", ""), ("DeletePermanently", "delete it permanently", ""),
    ("MarkAsTask", "flag it for follow-up", ""),
    ("Forward", "FORWARD it (Outlook does not let Eustace read to whom)", ""),
    ("ForwardAsAttachment", "FORWARD it as an attachment (Outlook does not let Eustace read to whom)", ""),
    ("Redirect", "REDIRECT it (Outlook does not let Eustace read to whom)", ""),
    ("CC", "Cc it to set people", ""),
    ("DesktopAlert", "show a desktop alert", ""), ("NewItemAlert", "show a new-item alert", ""),
    ("PlaySound", "play a sound", ""), ("NotifyDelivery", "ask for a delivery receipt", ""),
    ("NotifyRead", "ask for a read receipt", ""), ("Stop", "stop processing more rules", ""),
)


def _rule_parts(collection, known) -> list[str]:
    """The switched-on conditions (or actions) of one rule, in words. Members that hold people are never opened."""
    said, recognized = [], 0
    for member, words, holds in known:
        try:
            part = getattr(collection, member)
        except Exception:
            continue
        if part is None or not toolset.outlook._safe_prop(part, "Enabled", False):
            continue
        recognized += 1
        if holds == "Folder":
            try:
                words += " " + _folder_label(part.Folder)
            except Exception:
                words += " a folder"
        elif holds:
            values = _strings(toolset.outlook._safe_prop(part, holds, None))
            if values:
                words += " " + " or ".join(f"'{v}'" for v in values)
        said.append(words)
    other = sum(1 for part in toolset.outlook._com_items(collection) if toolset.outlook._safe_prop(part, "Enabled", False)) - recognized
    if other > 0:
        said.append(f"{other} more that Eustace cannot describe")
    return said


def _outlook_rules(ns):
    try:
        return ns.DefaultStore.GetRules()
    except Exception as e:
        raise RuntimeError(f"Outlook could not open the rules of this mailbox ({e}). Rules need the mailbox to be "
                           "connected; check that Outlook shows it is online and try again.")


def _rule_does(rule) -> str:
    """What one rule looks for and does, a line each."""
    rows = []
    for label, member, known in (("When", "Conditions", _RULE_CONDITIONS), ("Then", "Actions", _RULE_ACTIONS),
                                 ("Except when", "Exceptions", _RULE_CONDITIONS)):
        try:
            parts = _rule_parts(getattr(rule, member), known)
        except Exception:
            parts = []
        if parts or label != "Except when":
            rows.append(f"{label}: " + ("; ".join(parts) if parts else "(nothing Eustace can read)"))
    return "\n".join(rows)


def _describe_rules(rules) -> str:
    rows = []
    for i, rule in enumerate(toolset.outlook._com_items(rules), 1):
        name = str(toolset.outlook._safe_prop(rule, "Name", "")).strip() or "(unnamed rule)"
        marks = "" if toolset.outlook._safe_prop(rule, "Enabled", False) else " [OFF]"
        if toolset.outlook._safe_prop(rule, "RuleType", _OL_RULE_RECEIVE) != _OL_RULE_RECEIVE:
            marks += " [runs on mail you send]"
        if toolset.outlook._safe_prop(rule, "IsLocalRule", False):
            marks += " [runs only while Outlook is open on this PC]"
        rows.append(f"{i}. {name}{marks}\n   " + _rule_does(rule).replace("\n", "\n   "))
    return "\n".join(rows)


def _find_rule(rules, name: str):
    """(rule, error) for the one rule with this name (capital letters do not matter)."""
    every = list(toolset.outlook._com_items(rules))
    matches = [r for r in every if str(toolset.outlook._safe_prop(r, "Name", "")).strip().casefold() == name.casefold()]
    if len(matches) == 1:
        return matches[0], None
    names = ", ".join(f"'{str(toolset.outlook._safe_prop(r, 'Name', '')).strip()}'" for r in every) or "(there are no rules)"
    if not matches:
        return None, f"Error: no Outlook rule is named '{name}'. Rules: {names}."
    return None, f"Error: {len(matches)} Outlook rules are named '{name}'. Rename one in Outlook first."


# _word_list reads one word or phrase sent bare
toolset.registry.OWN_SHAPES.update("manage_outlook_rules." + name for name in ("subject_contains", "body_or_subject_contains",
                                                                              "sender_address_contains", "assign_categories"))
@toolset.registry.tool(
    "Checking Outlook rules",
    action="'list' (default), 'create', 'enable', 'disable', or 'remove'.",
    name="The rule's name. Needed for every action except 'list'.",
    to_me="create: only mail with the user's name in the To box.",
    cc_me="create: only mail with the user's name in the Cc box.",
    subject_contains="create: words or phrases; the rule fits when the subject contains any one of them.",
    body_or_subject_contains="create: words or phrases; fits when the subject or the body contains any one of them.",
    sender_address_contains="create: text found in the sender's email address, such as 'noreply@' or a domain name; fits on any one.",
    assign_categories="create: names of existing categories to tag the mail with (see `manage_outlook_categories`).",
    move_to_folder="create: a mail folder to move the mail to, such as 'Inbox/Alerts'. A last part that does not exist yet is created.",
    stop_processing="create: if true, no later rule runs on mail this rule handled.",
)
def manage_outlook_rules(
    action: str = "list",
    name: str = "",
    to_me: bool = False,
    cc_me: bool = False,
    subject_contains: list[str] | None = None,
    body_or_subject_contains: list[str] | None = None,
    sender_address_contains: list[str] | None = None,
    assign_categories: list[str] | None = None,
    move_to_folder: str = "",
    stop_processing: bool = False,
) -> str:
    """List the user's Classic Outlook mail rules, create a rule for arriving mail, switch a rule on or off, or
    remove one. A new rule needs at least one condition (when several are given, all must fit) and can tag the mail
    with categories, move it to a folder, or both. List first: a rule whose name is taken is refused. Rules that
    forward, redirect, or delete mail, and rules about specific people, cannot be made here."""
    try:
        action = str(action or "list").strip().lower()
        if action not in ("list", "create", "enable", "disable", "remove"):
            return "Error: action must be 'list', 'create', 'enable', 'disable', or 'remove'."
        if action == "list":
            gate = toolset.outlook._dev_mode_gate("Outlook rule names and keywords")
            if gate:
                return gate
            _, ns = toolset.outlook._get_outlook_ns()
            listing = _describe_rules(_outlook_rules(ns))
            return ("Outlook rules, in the order they run:\n" + listing) if listing else "This mailbox has no Outlook rules."

        name = " ".join(security.paths._sanitize_for_display(str(name or "")).split())
        if not name:
            return f"Error: '{action}' needs the rule's name."

        if action != "create":
            _, ns = toolset.outlook._get_outlook_ns()
            rules = _outlook_rules(ns)
            rule, err = _find_rule(rules, name)
            if err:
                return err
            real_name = str(toolset.outlook._safe_prop(rule, "Name", name)).strip()
            if action == "remove":
                title, done = f"Remove the Outlook rule '{real_name}'", "removed"
            else:
                if bool(toolset.outlook._safe_prop(rule, "Enabled", False)) == (action == "enable"):
                    return f"The Outlook rule '{real_name}' is already {'on' if action == 'enable' else 'off'}."
                title, done = f"Switch {'on' if action == 'enable' else 'off'} the Outlook rule '{real_name}'", \
                    "switched on" if action == "enable" else "switched off"
            detail = "[cyan]" + escape(security.paths._visible_controls(_rule_does(rule))) + "[/cyan]\n" + OUTLOOK_SETUP_NOTE
            if not security.permissions._permission("outlook_setup", title, detail):
                return f"Operation aborted: User did NOT approve changing the Outlook rule '{real_name}'."
            if action == "remove":
                rules.Remove(real_name)
            else:
                rule.Enabled = action == "enable"
            rules.Save()
            core.term.console.print(f"  [bold green]✓ Outlook rule {done}: {escape(real_name)}[/bold green]")
            return f"Success: the Outlook rule '{real_name}' was {done}."

        # -- create
        if len(name) > 100:
            return "Error: a rule's name must be 100 characters or fewer."
        conditions: list[tuple[str, str, list[str]]] = []   # (member of RuleConditions, the array it holds, words)
        for member, holds, raw, what in (("Subject", "Text", subject_contains, "subject_contains"),
                                         ("BodyOrSubject", "Text", body_or_subject_contains, "body_or_subject_contains"),
                                         ("SenderAddress", "Address", sender_address_contains, "sender_address_contains")):
            words, err = _word_list(raw, what)
            if err:
                return err
            if words:
                conditions.append((member, holds, words))
        flags = [m for m, on in (("ToMe", to_me), ("CC", cc_me)) if on is True]
        if not conditions and not flags:
            return ("Error: a rule needs at least one condition (to_me, cc_me, subject_contains, body_or_subject_contains, "
                    "or sender_address_contains). A rule with none would act on every email.")
        tags, err = _word_list(assign_categories, "assign_categories")
        if err:
            return err
        move_to_folder = str(move_to_folder or "").strip()
        if not tags and not move_to_folder:
            return "Error: a rule needs something to do: assign_categories, move_to_folder, or both."
        phi_err = security.paths._check_phi_guardrail("Outlook rule", "\n".join([name] + [w for _, _, ws in conditions for w in ws]))
        if phi_err:
            return phi_err

        _, ns = toolset.outlook._get_outlook_ns()
        rules = _outlook_rules(ns)
        if any(str(toolset.outlook._safe_prop(r, "Name", "")).strip().casefold() == name.casefold() for r in toolset.outlook._com_items(rules)):
            return f"Error: an Outlook rule named '{name}' already exists. List the rules, then pick another name or remove the old one."
        if tags:
            known = {n.casefold(): n for n, _ in _master_categories(ns)}
            missing = [t for t in tags if t.casefold() not in known]
            if missing:
                return (f"Error: Outlook has no category named {', '.join(repr(m) for m in missing)}. "
                        "Add it with manage_outlook_categories first, or use one that exists: "
                        + (", ".join(known.values()) or "(none yet)") + ".")
            tags = [known[t.casefold()] for t in tags]
        folder, new_folder = None, None   # new_folder: (the folder it goes in, its name)
        if move_to_folder:
            try:
                folder = _mail_folder(ns, move_to_folder)
            except LookupError as missing_folder:
                parts = _folder_parts(move_to_folder)
                try:
                    parent = _mail_folder(ns, "/".join(parts[:-1])) if len(parts) > 1 else ns.GetDefaultFolder(_OL_FOLDER_INBOX)
                except LookupError:
                    return f"Error: {missing_folder}"
                if len(parts) == 1 and "more than one" in str(missing_folder):
                    return f"Error: {missing_folder}"
                new_folder = (parent, parts[-1])
        folder_label = _folder_label(folder) if folder is not None else \
            f"{_folder_label(new_folder[0])}/{new_folder[1]}" if new_folder else ""

        said = {"ToMe": "your name is in the To box", "CC": "your name is in the Cc box", "Subject": "the subject contains",
                "BodyOrSubject": "the subject or body contains", "SenderAddress": "the sender's address contains"}
        when = [said[m] for m in flags] + [f"{said[m]} " + " or ".join(f"'{w}'" for w in ws) for m, _, ws in conditions]
        then = ([f"tag it {', '.join(tags)}"] if tags else []) + ([f"move it to {folder_label}"] if folder_label else []) \
            + (["stop processing more rules"] if stop_processing is True else [])
        summary = f"When an email arrives and {' and '.join(when)}: {', then '.join(then)}."
        detail = "[cyan]" + escape(security.paths._visible_controls(summary)) + "[/cyan]"
        if new_folder:
            detail += f"\n[yellow]The folder '{escape(new_folder[1])}' does not exist yet. It will be made inside {escape(_folder_label(new_folder[0]))}.[/yellow]"
        if not security.permissions._permission("outlook_setup", f"Create the Outlook rule '{name}'", f"{detail}\n{OUTLOOK_SETUP_NOTE}"):
            return f"Operation aborted: User did NOT approve creating the Outlook rule '{name}'."

        made_folder = ""
        if new_folder:
            try:
                folder = new_folder[0].Folders.Add(new_folder[1])
                made_folder = f" The folder '{folder_label}' was made."
            except Exception as e:
                return f"Error: Outlook could not make the folder '{folder_label}' ({e}). No rule was created."
        try:
            rule = rules.Create(name, _OL_RULE_RECEIVE)
            for member in flags:
                getattr(rule.Conditions, member).Enabled = True
            for member, holds, words in conditions:
                condition = getattr(rule.Conditions, member)
                setattr(condition, holds, words)
                condition.Enabled = True
            if tags:
                rule.Actions.AssignToCategory.Categories = tags
                rule.Actions.AssignToCategory.Enabled = True
            if folder is not None:
                rule.Actions.MoveToFolder.Folder = folder
                rule.Actions.MoveToFolder.Enabled = True
            if stop_processing is True:
                rule.Actions.Stop.Enabled = True
            rule.Enabled = True
            rules.Save()
        except Exception as e:
            try:
                rules.Remove(name)   # the unsaved rule, so a later save in this session cannot bring it along
            except Exception:
                pass
            return (f"Error: Outlook did not accept the rule '{name}' ({e}). No rule was saved.{made_folder} "
                    "If this keeps happening, tell the user the rule can be made by hand in Outlook: Home > Rules > "
                    f"Manage Rules & Alerts. What it should do: {summary}")
        saved = any(str(toolset.outlook._safe_prop(r, "Name", "")).strip().casefold() == name.casefold() for r in toolset.outlook._com_items(_outlook_rules(ns)))
        if not saved:
            return (f"Error: Outlook reported no problem, but the rule '{name}' is not in the mailbox's rules.{made_folder} "
                    "Ask the user to check Home > Rules > Manage Rules & Alerts.")
        core.term.console.print(f"  [bold green]✓ Outlook rule created: {escape(name)}[/bold green]")
        return (f"Success: the Outlook rule '{name}' is saved and switched on. {summary}{made_folder} "
                "It runs on mail that arrives from now on; mail already in the Inbox is not touched.")
    except Exception as e:
        return f"Error with Outlook rules: {e}"
