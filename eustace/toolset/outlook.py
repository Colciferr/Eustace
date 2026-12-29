"""Classic Outlook over COM: inbox, calendar, drafts."""

from datetime import datetime, timedelta
from rich.markup import escape

import eustace.toolset.search  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, security, toolset

# =====================================================================
# CLASSIC OUTLOOK COM TOOLS (inbox triage, calendar, drafts)
# =====================================================================

_DEV_FILES = {"ok": False}   # dev mode: the user has agreed, for this conversation, that files go to the public API


def _dev_mode_file_gate() -> str | None:
    """Dev mode: asks once per conversation before the text of any file from this PC goes to the public API.
    Emails and Outlook data keep their own question for every read (_dev_mode_gate)."""
    if not core.env.DEV_MODE or _DEV_FILES["ok"]:
        return None
    gate = _dev_mode_gate("the contents of files on this PC")
    _DEV_FILES["ok"] = gate is None
    return gate


def _dev_mode_gate(what: str) -> str | None:
    """Dev mode talks to the public Gemini API, and mailbox data is real operational data. Returns an abort
    message unless the user explicitly allows this one read (always None outside dev mode)."""
    if not core.env.DEV_MODE:
        return None
    ok = security.permissions._permission(
        "dev_data",
        f"DEV MODE: send {what} to the public Gemini API",
        "[bold yellow]This session is NOT GenAI.mil.[/bold yellow] "
        f"Approving sends {escape(what)} from this machine's Outlook profile to Google's public API. "
        "Approve only on a machine with test data.",
    )
    return None if ok else f"Operation aborted: User did NOT approve sending {what} to the public API in dev mode."


def _plain(e: BaseException) -> str:
    """What went wrong, in the words Outlook or Windows gave for it, and not as a tuple of numbers."""
    info = getattr(e, "excepinfo", None)
    said = info[2] if isinstance(info, (tuple, list)) and len(info) > 2 and info[2] else getattr(e, "strerror", None)
    return str(said or e).strip() or type(e).__name__


def _get_outlook_ns():
    """Returns (Outlook.Application, MAPI Namespace) or raises RuntimeError."""
    try:
        app = toolset.com.client("Outlook support").Dispatch("Outlook.Application")
        ns = app.GetNamespace("MAPI")
        return app, ns
    except Exception as e:
        raise RuntimeError(f"Outlook could not be reached ({_plain(e)}). Open classic Outlook, then try again.")


def _outlook_is_open() -> bool:
    """Whether Classic Outlook's main window is open, asked of Windows and not of Outlook: asking Outlook would
    start it."""
    try:
        import ctypes
        return bool(ctypes.WinDLL("user32").FindWindowW("rctrl_renwnd32", None))
    except Exception:
        return False


def _safe_prop(item, prop: str, default=""):
    """Reads a COM property safely without crashing if Outlook STIG blocks it."""
    try:
        val = getattr(item, prop)
        return val if val is not None else default
    except Exception:
        return default


def _recent_mail(folder, limit: int, unread_only: bool = False, subject_filter: str = "", scan: int = 400, by: str = "ReceivedTime") -> tuple[list[dict], int]:
    """(the newest emails of a mail folder that fit, how many were looked at): each with its subject, when it
    was received, whether it is unread, its categories, class and EntryID. Only what Outlook gives a program
    without asking the user: never the sender or the body. `by` is the date they are ordered and dated by:
    an email that was never sent has no time of receipt, so drafts go by "LastModificationTime"."""
    items = folder.Items
    items.Sort(f"[{by}]", True)
    subj_q = subject_filter.strip().lower()
    found, scanned = [], 0
    item = items.GetFirst()
    while item is not None and len(found) < limit and scanned < scan:
        scanned += 1
        is_unread = bool(_safe_prop(item, "UnRead", False))
        subj = str(_safe_prop(item, "Subject", "(No Subject)")).strip()
        if not (unread_only and not is_unread) and not (subj_q and subj_q not in subj.lower()):
            found.append({"subject": subj, "received": str(_safe_prop(item, by, ""))[:19], "unread": is_unread,
                          "class": str(_safe_prop(item, "MessageClass", "IPM.Note")), "categories": str(_safe_prop(item, "Categories", "")).strip(),
                          "entry_id": str(_safe_prop(item, "EntryID", ""))})
        item = items.GetNext()
    return found, scanned


@toolset.registry.tool(
    "Checking Outlook Inbox",
    max_items="Maximum number of emails to return (default 25, max 100).",
    unread_only="If true, only return unread emails (default false).",
    subject_filter="Optional case-insensitive substring to filter email subjects.",
    folder="Optional mail folder to list instead of the Inbox: 'Sent Items', 'Deleted Items', 'Drafts', a path such as 'Inbox/Projects/ACAS', or the name of a folder.",
)
def list_inbox(
    max_items: int = 25,
    unread_only: bool = False,
    subject_filter: str = "",
    folder: str = "",
) -> str:
    """List recent emails in the user's Classic Outlook Inbox, or in another mail folder (returns Subject,
    ReceivedTime, Unread status, Categories, and EntryID). Supports filtering by unread status or subject keywords.
    Use it only when the user asks about their email."""
    where = "Inbox"
    try:
        gate = _dev_mode_gate("inbox subject lines" if not str(folder or "").strip() else "email subject lines")
        if gate:
            return gate
        _, ns = _get_outlook_ns()
        try:
            inbox = toolset.mailsetup._mail_folder(ns, str(folder or ""))
        except LookupError as e:
            return f"Error listing Outlook mail: {e}"
        if str(folder or "").strip():
            where = toolset.mailsetup._folder_label(inbox)
        max_items = max(1, min(max_items, 100))
        mail, scanned = _recent_mail(inbox, max_items, unread_only, subject_filter)
        rows = []
        for m in mail:
            status_tag = "[UNREAD]" if m["unread"] else "[READ]  "
            cat_tag = f" [Cat: {m['categories']}]" if m["categories"] else ""
            rows.append(
                f"{len(rows) + 1}. {status_tag} {m['received']} | {m['subject']}{cat_tag}\n"
                f"   Class: {m['class']} | EntryID: {m['entry_id']}"
            )

        if not rows:
            if not scanned:
                return f"Outlook {where} is empty."
            return f"No matching emails among the {scanned} newest in Outlook {where}. Older emails were not looked at."

        header = (
            f"Outlook {where} ({len(rows)} shown, scanned {scanned} recent items):\n"
            "Note: DoW Outlook STIG blocks programmatic reading of email bodies/senders via COM. "
            "To read an email's body, call `save_email(entry_id)` and then `read_file` on the .msg file it makes "
            "(this also gives the sender and recipients). If that fails, the user can drag the email from Outlook "
            "into the working folder, or call `open_email(entry_id)` so the user can Ctrl+A/Ctrl+C it and then call "
            "`read_clipboard()`.\n\n"
        )
        return header + "\n".join(rows)
    except Exception as e:
        return f"Error listing Outlook {where}: {e}"


_OL_FOLDER_CALENDAR = 9   # OlDefaultFolders.olFolderCalendar
_OL_APPOINTMENT_ITEM = 1  # OlItemType.olAppointmentItem
_OL_MODULE_CALENDAR = 1   # OlNavigationModuleType.olModuleCalendar
_MAX_CALENDARS = 50       # discovery stops here, so a huge profile cannot stall a call
_MAX_CALENDAR_EVENTS = 100
_ALL_CALENDARS = {"all", "*"}
_BUSY_MAP = {0: "Free", 1: "Tentative", 2: "Busy", 3: "Out of Office", 4: "Working Elsewhere"}


def _com_items(collection):
    """The members of a 1-based Outlook COM collection. A member that cannot be fetched is skipped."""
    try:
        count = int(collection.Count)
    except Exception:
        return
    for i in range(1, count + 1):
        try:
            item = collection.Item(i)
        except Exception:
            continue
        if item is not None:
            yield item


def _outlook_window(app):
    """An open Outlook window (Explorer), or None. Never creates one: Folder.GetExplorer() would."""
    try:
        explorer = app.ActiveExplorer()
        if explorer is not None:
            return explorer
    except Exception:
        pass
    try:
        return next(_com_items(app.Explorers), None)
    except Exception:
        return None


def _calendar_folders(app, ns) -> tuple[list[dict], list[str]]:
    """Every calendar this Outlook profile can reach, the default calendar first, plus notes on what could not
    be searched.

    NameSpace.GetDefaultFolder(9) is only the calendar of the default mailbox. The others are found in two
    places: the Calendar navigation pane (what the user sees in Outlook, including shared calendars), and each
    store's own default calendar with its sub-calendars (shared and additional mailboxes). Only folder names,
    paths and IDs are read here, none of which the Outlook Object Model Guard protects."""
    cals: list[dict] = []
    notes: list[str] = []

    def same_folder(cal: dict, entry_id: str, path: str) -> bool:
        if entry_id and cal["entry_id"]:
            if cal["entry_id"] == entry_id:
                return True
            try:  # one folder can have a short-term and a long-term EntryID, which differ as strings
                return bool(ns.CompareEntryIDs(cal["entry_id"], entry_id))
            except Exception:
                return False
        return bool(path) and cal["path"] == path

    def add(folder, source: str, nav_name: str = "", shown=None, error: str = "", is_default: bool = False):
        entry_id = str(_safe_prop(folder, "EntryID", "")) if folder is not None else ""
        path = str(_safe_prop(folder, "FolderPath", "")) if folder is not None else ""
        if folder is not None and (entry_id or path):
            for cal in cals:
                if cal["folder"] is not None and same_folder(cal, entry_id, path):
                    if source not in cal["sources"]:
                        cal["sources"].append(source)
                    cal["nav_name"] = cal["nav_name"] or nav_name
                    if shown is not None:
                        cal["shown"] = shown
                    return
        if len(cals) >= _MAX_CALENDARS:
            if not any("more were not listed" in n for n in notes):
                notes.append(f"Stopped at {_MAX_CALENDARS} calendars; more were not listed.")
            return
        folder_name = str(_safe_prop(folder, "Name", "")).strip() if folder is not None else ""
        store_name = ""
        if folder is not None:
            try:
                store_name = str(_safe_prop(folder.Store, "DisplayName", "")).strip()
            except Exception:
                pass
        cals.append({"folder": folder, "nav_name": nav_name, "folder_name": folder_name, "store": store_name,
                     "path": path, "entry_id": entry_id, "sources": [source], "shown": shown, "error": error,
                     "default": is_default})

    try:
        add(ns.GetDefaultFolder(_OL_FOLDER_CALENDAR), "default", is_default=True)
    except Exception as e:
        notes.append(f"The default calendar could not be opened ({e}).")

    window = _outlook_window(app) if app is not None else None
    if window is None:
        notes.append("No Outlook window is open, so the Calendar navigation pane (where calendars shared by other "
                     "people are listed) could not be searched. Open Classic Outlook's main window and try again.")
    else:
        try:
            module = window.NavigationPane.Modules.GetNavigationModule(_OL_MODULE_CALENDAR)
            for group in _com_items(module.NavigationGroups):
                for nav in _com_items(group.NavigationFolders):
                    nav_name = str(_safe_prop(nav, "DisplayName", "")).strip()
                    shown = _safe_prop(nav, "IsSelected", None)  # checked in the navigation pane
                    shown = bool(shown) if isinstance(shown, (bool, int)) else None
                    try:
                        folder = nav.Folder
                        if folder is None:
                            raise RuntimeError("Outlook returned no folder")
                    except Exception as e:  # a shared calendar whose owner or server cannot be reached right now
                        add(None, "navigation pane", nav_name or "(unnamed calendar)", shown, error=str(e))
                        continue
                    add(folder, "navigation pane", nav_name, shown)
        except Exception as e:
            notes.append(f"The Calendar navigation pane could not be read ({e}).")

    def walk(folder, depth: int):
        if depth > 3:
            return
        try:
            subfolders = folder.Folders
        except Exception:
            return
        for sub in _com_items(subfolders):
            if _safe_prop(sub, "DefaultItemType", None) == _OL_APPOINTMENT_ITEM:
                add(sub, "mailbox")
                walk(sub, depth + 1)

    try:
        stores = list(_com_items(ns.Stores))
    except Exception as e:
        stores = []
        notes.append(f"The list of mailboxes could not be read ({e}).")
    for store in stores:
        try:
            # Store.GetDefaultFolder returns None when the store has no calendar. (The NameSpace method of the
            # same name can create a missing folder; this one does not.)
            root = store.GetDefaultFolder(_OL_FOLDER_CALENDAR)
        except Exception:
            continue
        if root is None:
            continue
        add(root, "mailbox")
        walk(root, 1)

    # One label per calendar, unique, which is what get_calendar(calendar=...) and the event tags use
    used: set[str] = set()
    default_store = next((c["store"] for c in cals if c["default"]), "")
    for cal in cals:
        label = cal["nav_name"] or cal["folder_name"] or "(unnamed calendar)"
        if not cal["nav_name"] and cal["store"] and cal["store"] != default_store:
            label = f"{cal['store']} / {label}"
        base, n = label, 2
        while label.casefold() in used:
            label, n = f"{base} ({n})", n + 1
        used.add(label.casefold())
        cal["label"] = label
    return cals, notes


def _match_calendars(cals: list[dict], wanted: str) -> list[dict]:
    """Calendars a name refers to. An exact name wins over a partial one; a mailbox name selects its calendars."""
    q = " ".join(wanted.split()).casefold()
    if not q:
        return []

    def names(cal):
        return [n.casefold() for n in (cal["label"], cal["nav_name"], cal["folder_name"], cal["path"]) if n]

    exact = [c for c in cals if q in names(c)]
    if exact:
        return exact
    return [c for c in cals if any(q in n for n in names(c) + [c["store"].casefold()])]


def _describe_calendars(cals: list[dict]) -> str:
    rows = []
    for i, cal in enumerate(cals, 1):
        marks = "".join([" [default]" if cal["default"] else "",
                         " [checked in Outlook]" if cal["shown"] else "",
                         f" [UNREACHABLE: {cal['error']}]" if cal["folder"] is None else ""])
        where = " | ".join(part for part in (f"mailbox: {cal['store']}" if cal["store"] else "",
                                             f"path: {cal['path']}" if cal["path"] else "",
                                             "found via: " + ", ".join(cal["sources"])) if part)
        rows.append(f"{i}. {cal['label']}{marks}\n   {where}")
    return "\n".join(rows)


def _calendar_window(days_ahead: int, days_back: int):
    now = datetime.now()
    start_dt = (now - timedelta(days=max(0, min(days_back, 60)))).replace(hour=0, minute=0, second=0)
    end_dt = (now + timedelta(days=max(1, min(days_ahead, 60)))).replace(hour=23, minute=59, second=59)
    return start_dt, end_dt


def _when(start: str, end: str, all_day: bool) -> str:
    """When an appointment is, said once: "2026-12-07 09:00 to 09:30", "2026-12-07 [ALL DAY]", and both days
    in full only when it runs past midnight. An all-day event ends at the midnight after its last day."""
    if all_day:
        try:
            last = (datetime.strptime(end[:10], "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
        except ValueError:
            last = start[:10]
        return f"{start[:10]} [ALL DAY]" if last <= start[:10] else f"{start[:10]} to {last} [ALL DAY]"
    return f"{start} to {end[11:] if end[:10] == start[:10] else end}"


def _calendar_events(folder, start_dt, end_dt, limit: int) -> tuple[list[tuple[str, str]], int]:
    """(start, line) for each appointment of one calendar folder that overlaps the window, and how many subjects
    were withheld by the PHI guardrail. Raises if Outlook rejects the date filter."""
    # Outlook only expands recurring meetings when the collection is sorted by Start *before*
    # IncludeRecurrences is set, and the filter is applied last.
    items = folder.Items
    items.Sort("[Start]")
    items.IncludeRecurrences = True

    # Outlook Restrict filter uses US date format MM/DD/YYYY HH:MM AM/PM
    start_str = start_dt.strftime("%m/%d/%Y %I:%M %p")
    end_str = end_dt.strftime("%m/%d/%Y %I:%M %p")
    # Overlap test, so a meeting already in progress at the start of the window is included
    restriction = f"[End] >= '{start_str}' AND [Start] <= '{end_str}'"
    try:
        filtered = items.Restrict(restriction)
    except Exception as e:
        # Never fall back to the unfiltered collection: with recurrences expanded it has no end, and its
        # first entries would be reported under the requested date range.
        raise RuntimeError(f"the date filter was rejected ({e})")

    events, withheld, opens = [], 0, start_dt.strftime("%Y-%m-%d %H:%M")
    ev = filtered.GetFirst()
    while ev is not None and len(events) < limit:
        subj = str(_safe_prop(ev, "Subject", "(Untitled Event)")).strip()
        start_val = str(_safe_prop(ev, "Start", ""))[:16]
        end_val = str(_safe_prop(ev, "End", ""))[:16]
        if start_val < end_val == opens:    # over at the minute the window opens (yesterday's all-day event ends at midnight); Outlook's filter takes it
            ev = filtered.GetNext()
            continue
        loc = str(_safe_prop(ev, "Location", "")).strip()
        all_day = bool(_safe_prop(ev, "AllDayEvent", False))
        busy_str = _BUSY_MAP.get(_safe_prop(ev, "BusyStatus", 2), "Busy")

        # A shared calendar holds other people's entries; one that names PHI keeps its time and loses its text
        if security.paths._check_phi_guardrail("calendar entry", f"{subj}\n{loc}"):
            subj, loc, withheld = "[withheld: PHI marker in this entry]", "", withheld + 1

        loc_str = f" @ {loc}" if loc else ""
        events.append((start_val, f"- {_when(start_val, end_val, all_day)} ({busy_str}): **{subj}**{loc_str}"))
        ev = filtered.GetNext()
    return events, withheld


@toolset.registry.tool("Listing Outlook calendars")
def list_calendars() -> str:
    """List every calendar in the user's Classic Outlook profile: their own, sub-calendars, shared mailboxes'
    calendars, and calendars other people shared (for example a unit leave or plans calendar). Returns the
    names to pass to `get_calendar(calendar=...)`. Names and locations only, no appointments."""
    try:
        gate = _dev_mode_gate("calendar names")
        if gate:
            return gate
        app, ns = _get_outlook_ns()
        cals, notes = _calendar_folders(app, ns)
        if not cals:
            return "Error listing Outlook calendars: none were found. " + " ".join(notes)
        out = f"Outlook calendars ({len(cals)}):\n" + _describe_calendars(cals)
        out += "\n\nPass a name (or part of one) as `calendar` to `get_calendar`, or \"all\" for every calendar."
        if notes:
            out += "\n\nNotes:\n" + "\n".join(f"- {n}" for n in notes)
        return out
    except Exception as e:
        return f"Error listing Outlook calendars: {e}"


@toolset.registry.tool(
    "Checking Outlook Calendar",
    days_ahead="Number of days ahead from today to include (default 7).",
    days_back="Number of days in the past to include (default 0).",
    calendar="Which calendar to read. Empty (default) is the user's own calendar. Otherwise a calendar or "
             "mailbox name or part of one (for example \"SCXP Plans\"), or \"all\" for every calendar. "
             "`list_calendars` shows the names.",
)
def get_calendar(days_ahead: int = 7, days_back: int = 0, calendar: str = "") -> str:
    """Read appointments and meetings from the user's Classic Outlook calendars for today and upcoming/past days
    (returns Subject, Start, End, Location, AllDayEvent, and BusyStatus). Reads the user's own calendar unless
    `calendar` names a shared or additional one. Use it only when the user asks about their schedule or a calendar."""
    try:
        gate = _dev_mode_gate("calendar entries")
        if gate:
            return gate
        app, ns = _get_outlook_ns()
        start_dt, end_dt = _calendar_window(days_ahead, days_back)
        span = f"{start_dt.strftime('%Y-%m-%d')} to {end_dt.strftime('%Y-%m-%d')}"
        wanted = str(calendar or "").strip()

        notes: list[str] = []  # what discovery could not search; reported only when nothing matches
        if not wanted:
            # The user's own calendar, without looking for any other: the common case stays one folder lookup
            chosen = [{"folder": ns.GetDefaultFolder(_OL_FOLDER_CALENDAR), "label": "", "error": ""}]
        else:
            cals, notes = _calendar_folders(app, ns)
            chosen = cals if wanted.casefold() in _ALL_CALENDARS else _match_calendars(cals, wanted)
            if not chosen:
                listing = _describe_calendars(cals) if cals else "(none found)"
                return (f"Error reading Outlook Calendar: no calendar matches '{wanted}'. Available calendars:\n"
                        f"{listing}" + ("\n\nNotes:\n" + "\n".join(f"- {n}" for n in notes) if notes else ""))

        tagged = len(chosen) > 1
        events: list[tuple[str, str]] = []
        failures: list[str] = []
        withheld = 0
        for cal in chosen:
            name = cal["label"] or "Outlook Calendar"
            if cal["folder"] is None:
                failures.append(f"{name}: unreachable ({cal['error']})")
                continue
            try:
                # one more than is shown, so a cut-off list can say that it was cut off
                found, hidden = _calendar_events(cal["folder"], start_dt, end_dt, _MAX_CALENDAR_EVENTS + 1)
            except Exception as e:  # one calendar that cannot be read must not hide the others
                failures.append(f"{name}: {e}")
                continue
            withheld += hidden
            events += [(start, f"{line} [{name}]" if tagged else line) for start, line in found]

        if failures and len(failures) == len(chosen):
            return "Error reading Outlook Calendar: " + "; ".join(failures) + "."

        events.sort(key=lambda pair: pair[0])  # stable, so each calendar's own order survives ties
        truncated = len(events) > _MAX_CALENDAR_EVENTS
        shown = events[:_MAX_CALENDAR_EVENTS]

        which = ""
        if tagged:
            which = f" from {len(chosen)} calendars"
        elif chosen[0]["label"]:
            which = f" '{chosen[0]['label']}'"
        tail = ""
        if truncated:
            tail += (f"\n[Showing the first {_MAX_CALENDAR_EVENTS} events. Use a shorter date range or a single "
                     "calendar for the rest.]")
        if withheld:
            tail += f"\n[{withheld} entr{'y' if withheld == 1 else 'ies'} had the subject withheld: PHI is not processed.]"
        if failures:
            tail += "\nCould not read: " + "; ".join(failures) + "."
        if not shown:
            return (f"No calendar events found{which} between {start_dt.strftime('%Y-%m-%d')} and "
                    f"{end_dt.strftime('%Y-%m-%d')}.") + tail
        header = f"Outlook Calendar{which} ({span}, {len(shown)} events):\n"
        return header + "\n".join(line for _, line in shown) + tail
    except Exception as e:
        return f"Error reading Outlook Calendar: {e}"


@toolset.registry.tool(
    "Opening Outlook email",
    entry_id="The exact EntryID string of the email from `list_inbox`.",
    open_reply_window="If true, opens a Reply draft window for the email instead of just viewing it (default false).",
)
def open_email(entry_id: str, open_reply_window: bool = False) -> str:
    """Pop open a specific Outlook email (or a Reply window for it) on the user's screen using its EntryID from
    `list_inbox`."""
    try:
        _, ns = _get_outlook_ns()
        item = ns.GetItemFromID(entry_id.strip())
        subj = str(_safe_prop(item, "Subject", "(Email)"))

        action = f"Open Outlook Reply window for: {subj}" if open_reply_window else f"Display Outlook email on screen: {subj}"
        if not security.permissions._permission("outlook", action):
            return "Operation aborted: User declined to open the Outlook item."

        if open_reply_window:
            reply = item.Reply()
            reply.Display()
            core.term.console.print(f"[bold green]✓ Opened Reply window in Outlook: {escape(subj)}[/bold green]")
            return f"Success: Opened Reply window in Outlook for '{subj}'."
        else:
            item.Display()
            core.term.console.print(f"[bold green]✓ Displayed email in Outlook: {escape(subj)}[/bold green]")
            return (
                f"Success: Displayed '{subj}' on the user's screen in Outlook. "
                "(Tip: If you need to read its body, call `save_email` with this EntryID and then `read_file` on the .msg file it makes.)"
            )
    except Exception as e:
        return f"Error opening Outlook email '{entry_id}': {e}"


@toolset.registry.tool(
    "Creating Outlook draft",
    subject="Subject line for the draft email.",
    body="Plaintext body of the draft email.",
    to_hint="Optional recipient email address or name.",
)
def create_draft_email(subject: str, body: str, to_hint: str = "") -> str:
    """Create a new draft email in Classic Outlook and pop it open on the user's screen ready for review and
    manual sending. Never auto-sends."""
    try:
        app, _ = _get_outlook_ns()
        preview_lines = [f"Subject: {subject}"]
        if to_hint.strip():
            preview_lines.append(f"To: {to_hint.strip()}")
        preview_lines.append("--- Draft Body ---")
        preview_lines.append(security.paths._head_lines(body, 40))

        if not security.permissions._permission(
            "outlook",
            f"Create Outlook Draft: {subject}",
            "[cyan]" + escape(security.paths._visible_controls("\n".join(preview_lines))) + "[/cyan]",
        ):
            return "Operation aborted: User did NOT approve creating the Outlook draft."

        mail = app.CreateItem(0)  # olMailItem = 0
        mail.Subject = subject
        # Try setting To if STIG permits on new items; if blocked by Object Model Guard, prepend recipient hint to body
        to = ""
        if to_hint.strip():
            try:
                mail.To = to_hint.strip()
                mail.Body = body
                to = " The To line is filled in."
            except Exception:
                mail.Body = f"[Suggested To: {to_hint.strip()}]\n\n{body}"
                to = " Outlook did not let the To line be filled in, so the recipient is named at the top of the body: the user adds it."
        else:
            mail.Body = body

        kept = " It is saved in the Drafts folder."
        try:
            mail.Save()      # so the draft is still there (and in /drafts) when its window is closed without a save
        except Exception:
            kept = " It is not in the Drafts folder until the user saves it."
        mail.Display()
        core.term.console.print(f"[bold green]✓ Outlook draft opened on screen: {escape(subject)}[/bold green]\n")
        return f"Success: Draft email '{subject}' opened in Outlook for user review.{to}{kept} (Never auto-sent)."
    except Exception as e:
        return f"Error creating Outlook draft: {e}"
