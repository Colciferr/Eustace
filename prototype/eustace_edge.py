"""A trial of Eustace as its own window: a page that Edge opens in app mode, served from this PC only.

Nothing here talks to the model or changes a file (--check-embeddings is the one exception, and only when asked).
The conversation is a recorded one about a made-up project, played back so the window can be judged in motion. The package is not imported and not changed, and only
Python's standard library is used: no pip install, nothing compiled, nothing fetched from the internet.

    python prototype/eustace_edge.py --check     run this first on a new PC: tests the port, Edge, the clipboard
                                                 and drag and drop, and prints a short result
    python prototype/eustace_edge.py --check-embeddings
                                                 separate, and the only part that leaves the PC: asks the model service
                                                 Eustace already uses for one embedding, to see whether the connections
                                                 screen could get real ones. Needs Eustace installed and set up
    python prototype/eustace_edge.py             the trial: a conversation screen and a connections screen
    python prototype/eustace_edge.py --fast      the trial without the pauses
    python prototype/eustace_edge.py --tab       open in the default browser as an ordinary tab instead
    python prototype/eustace_edge.py --no-window only serve, and print the address
    python prototype/eustace_edge.py --port N    listen on port N instead of any free one

How it is put together, because the real thing would be put together the same way:

- A server on 127.0.0.1 (this PC only, never the network) and a random key in the address, so another program
  on the PC that finds the port still cannot read the page or send it anything. Requests whose Host or Origin
  is not this server are refused.
- The page is a drawing of the events the server has sent (GET .../events, a stream that stays open). It asks
  for things with small POSTs. Reloading the page plays the same events again, so nothing is lost.
- The recorded conversation runs in a thread and only publishes events and waits for answers, which is the
  place Eustace's own loop would take.
- Closing the window ends the program: the stream drops and nothing reconnects.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import socketserver
import subprocess
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

STARTED = time.perf_counter()
UPLOAD_LIMIT = 30 * 1024 * 1024
POST_LIMIT = 64 * 1024
WINDOW_SIZE = "1320,880"


# ------------------------------------------------------------------------------------------------ finding and opening Edge

def find_edge() -> str | None:
    """The path of msedge.exe, or of a Chromium browser on a PC that is not Windows (for working on this file)."""
    if sys.platform == "win32":
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe") as key:
                    path = winreg.QueryValueEx(key, None)[0]
                if path and os.path.isfile(path):
                    return path
            except OSError:
                pass
        for root in ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData"):
            path = os.path.join(os.environ.get(root, ""), "Microsoft", "Edge", "Application", "msedge.exe")
            if os.path.isfile(path):
                return path
        return None
    for name in ("microsoft-edge", "microsoft-edge-stable", "google-chrome", "chromium", "chromium-browser"):
        path = shutil.which(name)
        if path:
            return path
    return None


def open_app_window(edge: str, url: str) -> None:
    """Edge with one page and no tabs or address bar. When Edge is already running this hands the page to it and
    returns at once, so the process is not something to wait on."""
    subprocess.Popen([edge, f"--app={url}", f"--window-size={WINDOW_SIZE}"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def open_tab(url: str) -> None:
    if sys.platform == "win32":
        os.startfile(url)  # noqa: S606 - our own address
    else:
        import webbrowser
        webbrowser.open(url)


def edge_policies() -> list[str]:
    """Names of Edge policies set on this PC that could bear on a local page. Read only; values are not printed."""
    if sys.platform != "win32":
        return []
    import winreg
    wanted = ("URLBlocklist", "URLAllowlist", "ProxyMode", "ProxySettings", "DefaultClipboardSetting",
              "ClipboardBlockedForUrls", "DefaultFileSystemReadGuardSetting", "DefaultJavaScriptSetting",
              "JavaScriptBlockedForUrls", "DefaultLocalNetworkAccessSetting", "LocalNetworkAccessBlockedForUrls")
    found = []
    for hive, label in ((winreg.HKEY_LOCAL_MACHINE, "PC"), (winreg.HKEY_CURRENT_USER, "user")):
        try:
            with winreg.OpenKey(hive, r"SOFTWARE\Policies\Microsoft\Edge") as key:
                values, subkeys, n = set(), set(), 0
                while True:
                    try:
                        values.add(winreg.EnumValue(key, n)[0])
                        n += 1
                    except OSError:
                        break
                n = 0
                while True:
                    try:
                        subkeys.add(winreg.EnumKey(key, n))
                        n += 1
                    except OSError:
                        break
                for name in wanted:
                    if name not in values and name not in subkeys:
                        continue
                    note = ""
                    if name == "URLBlocklist":
                        try:
                            with winreg.OpenKey(key, name) as sub:
                                entries, i = [], 0
                                while True:
                                    try:
                                        entries.append(str(winreg.EnumValue(sub, i)[1]).lower())
                                        i += 1
                                    except OSError:
                                        break
                            hits = [e for e in entries if e in ("*", "http://*") or "127.0.0.1" in e or "localhost" in e]
                            note = f" ({len(entries)} entries, {'one could match a local page' if hits else 'none names a local page'})"
                        except OSError:
                            pass
                    found.append(f"{name} [{label}]{note}")
        except OSError:
            pass
    return found


# ------------------------------------------------------------------------------------------------ events

class Hub:
    """Every event the window has been sent, in order. A page that connects late, or again, gets what it missed."""

    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.log: list[dict] = []
        self.next_id = 1
        self.pages = 0            # streams open now
        self.ever = False         # a page has connected at some point
        self.empty_since = 0.0    # when the last stream closed
        self.said_bye = False     # the page told us it is going away

    def publish(self, t: str, **fields) -> None:
        with self.cond:
            self.log.append({"id": self.next_id, "t": t, **fields})
            self.next_id += 1
            self.cond.notify_all()

    def reset(self) -> None:
        with self.cond:
            self.log.clear()
        self.publish("reset")

    def after(self, last: int, timeout: float) -> list[dict]:
        with self.cond:
            if not self.log or self.log[-1]["id"] <= last:
                self.cond.wait(timeout)
            return [e for e in self.log if e["id"] > last]

    def join(self) -> None:
        with self.cond:
            self.pages += 1
            self.ever, self.said_bye = True, False

    def leave(self) -> None:
        with self.cond:
            self.pages -= 1
            self.empty_since = time.monotonic()

    def window_closed(self) -> bool:
        """True once the page has been gone long enough that it is not a reload."""
        with self.cond:
            if not self.ever or self.pages > 0:
                return False
            return time.monotonic() - self.empty_since > (1.5 if self.said_bye else 6.0)


# ------------------------------------------------------------------------------------------------ what a dropped file is

def describe_file(name: str, data: bytes) -> str:
    """One plain line on what arrived, from the bytes alone. Nothing is kept or written."""
    kind = ""
    if data[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                names = z.namelist()
                if "xl/workbook.xml" in names and z.getinfo("xl/workbook.xml").file_size < 2_000_000:
                    sheets = re.findall(r'<sheet\b[^>]*\bname="([^"]*)"', z.read("xl/workbook.xml").decode("utf-8", "replace"))
                    shown = ", ".join(sheets[:4]) + (" and more" if len(sheets) > 4 else "")
                    kind = f"Excel workbook, {len(sheets)} sheet{'s' if len(sheets) != 1 else ''}" + (f": {shown}" if sheets else "")
                elif any(n.startswith("ppt/slides/slide") for n in names):
                    count = sum(1 for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n))
                    kind = f"PowerPoint file, {count} slide{'s' if count != 1 else ''}"
                elif "word/document.xml" in names:
                    kind = "Word document"
                else:
                    kind = f"zip archive, {len(names)} files"
        except (zipfile.BadZipFile, KeyError, OSError):
            kind = "zip archive"
    elif data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        kind = "Outlook message" if name.lower().endswith(".msg") else "older Office file"
    elif data[:5] == b"%PDF-":
        kind = "PDF"
    elif data[:8] == b"\x89PNG\r\n\x1a\n":
        kind = "picture (PNG)"
    elif data[:3] == b"\xff\xd8\xff":
        kind = "picture (JPEG)"
    elif data and b"\x00" not in data[:4096]:
        lines = data.count(b"\n") + 1
        kind = f"text, {lines} line{'s' if lines != 1 else ''}"
    return kind or "file"


def human_size(n: int) -> str:
    for unit in ("bytes", "KB", "MB"):
        if n < 1024 or unit == "MB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


# ------------------------------------------------------------------------------------------------ the recorded conversation

PROJECT = "Bldg 1220 cabling upgrade"
FOLDER = "Test Project"
TRACKER = "Bldg1220_Cabling_Upgrade_Project_Tracker.xlsx"
SLIDE_FILE = "Bldg1220_Status.pptx"
ASK = "Where does the Bldg 1220 cabling upgrade stand, and what is holding it up?"

STARTERS = [
    {"title": "Where does a project stand?", "hint": "Reads the tracker and the mail, and says what is holding it up", "text": ASK},
    {"title": "Update a tracker from an email", "hint": "Finds what changed and shows you each cell before it writes",
     "text": "Update the Bldg 1220 tracker from the latest emails."},
    {"title": "Draft a reply", "hint": "Writes it for you to copy into Outlook. Nothing is sent",
     "text": "Draft the answer to the vendor's question about closet 2B."},
    {"title": "Make a status slide", "hint": "One slide from the tracker, shown beside the conversation",
     "text": "Make a one-slide status update for the Bldg 1220 upgrade."},
]

STEPS = ["Read the project record and the tracker", "Read the emails since the funding request",
         "Work out what blocks the award", "Update the tracker", "Sum it up"]

SHEET_ACTIONS = {
    "name": "Action Tracker", "widths": [7, 12, 34, 20, 9, 26, 46],
    "rows": [
        ["ID", "Who has it", "Task", "Contact", "Due", "Status", "Next step"],
        ["A-01", "Closed", "Site survey of closets 1A, 2A, 2B", "Wes Holt", "25 Sep", "Complete", "Done 21 Sep. 144 drops. Closet 2B needs its own 20A circuit."],
        ["A-02", "Closed", "Get the vendor quote", "Elliot Brandt", "23 Oct", "Complete", "Quote PRC-2026-0417 received 19 Oct."],
        ["A-03", "Facilities", "Dedicated 20A circuit in closet 2B", "Tomas Greer", "13 Nov", "Open - no response", "Asked 5 Nov whether this is a work request or a service call. No answer yet."],
        ["A-04", "Finance", "Funding approval by the finance board", "Dana Okafor", "9 Dec", "Open", "Board slipped from 12 Nov to 9 Dec. Funds to purchasing by 11 Dec if approved."],
        ["A-05", "Purchasing", "Contract award", "Elliot Brandt", "18 Dec", "Blocked", "Needs approved funds and the signed scope of work. Award takes 5 working days."],
        ["A-06", "Vendor", "On-site installation, 10 working days", "Prairie Ridge Cabling", "11 Jan", "Blocked", "Cannot start until the award. 21-day material lead time."],
        ["A-07", "Me", "Send the signed scope of work", "Mara Lindqvist", "20 Nov", "Open", "Version 1.2 is still a draft. Finalize, get it signed, send to Elliot Brandt."],
        ["A-08", "Me", "Give the building manager 10 working days notice", "Priya Nand", "24 Dec", "Open", "Send once the start date is firm."],
    ],
}
SHEET_TIMELINE = {
    "name": "Timeline", "widths": [9, 26, 58],
    "rows": [
        ["Date", "Event", "Detail"],
        ["14 Sep", "Project kickoff", "Completion wanted by 26 Feb."],
        ["21 Sep", "Site survey", "144 drops, 3 closets. Closet 2B has no circuit of its own."],
        ["19 Oct", "Quote received", "PRC-2026-0417. Valid 60 days, 21-day lead time, 10 working days on site."],
        ["28 Oct", "Funding package submitted", "Finance board set for 12 Nov. Approval not guaranteed."],
        ["5 Nov", "Circuit requested", "Asked facilities about closet 2B, answer wanted by 13 Nov."],
        ["17 Nov", "Finance board slipped", "Moved from 12 Nov to 9 Dec."],
        ["24 Nov", "Outage windows received", "No work 14 to 18 Dec or 24 Dec to 4 Jan. Best window 11 to 25 Jan."],
    ],
}
# cell -> (now, will be); all on the Action Tracker sheet
CHANGES = [
    ("F4", "Open - no response", "Open - work request needed"),
    ("G4", "Asked 5 Nov whether this is a work request or a service call. No answer yet.",
     "Phone call 3 Dec: needs a work request signed by Priya Nand. About 2 weeks to schedule, then 1 day of work."),
    ("G6", "Needs approved funds and the signed scope of work. Award takes 5 working days.",
     "Quote expires 18 Dec with no days to spare. Needs approved funds and the signed scope of work."),
    ("F8", "Open", "Overdue since 20 Nov"),
]

ANSWER_PLAN = "I have the record, the tracker, and the mail. Three things in the folder are not in the tracker yet: two emails and a phone note. Here is what I would do next."

ANSWER_STATUS = """\
## Where it stands

The upgrade is **quoted but not funded or awarded**, and the dates leave no room. Four things sit between today and a start date.

| Item | Owner | Due | State |
|---|---|---|---|
| Funding request, $48,750 | Finance board | 9 Dec | Board slipped from 12 Nov; not decided |
| Quote PRC-2026-0417 | Prairie Ridge Cabling | **18 Dec** | Expires; their prices go up on 1 Jan |
| Signed scope of work | You | 20 Nov | **Overdue.** No award without it |
| Dedicated 20A circuit, closet 2B | Facilities | 11 Jan | Needs a signed work request first |

### What is holding it up

1. **There are no spare days before the quote expires.** The board meets 9 December, funds reach purchasing on the 11th, and the award takes 5 working days. That lands on 18 December, the day the quote runs out.
2. **The signed scope of work is two weeks late.** Purchasing cannot award without it, even with the funds.
3. **The circuit was never requested properly.** The 5 November email went to an old inbox. Per the phone call on 3 December, it needs a work request signed by the building manager, about 2 weeks to schedule, and Tomas Greer is away from 21 December.
"""

ANSWER_BEFORE_WRITE = "The tracker is behind the phone note and the mail in four cells. I would like to bring it up to date."

ANSWER_CHANGED = """\
The tracker is updated: four cells changed. A copy of the old file is kept, so **Undo** at the top takes it back.

**One thing for you today:** purchasing asked for an answer on the closet 2B power by 4 December, so they can reply to the vendor. That is today, and it has had no reply.
"""

ANSWER_NOT_CHANGED = """\
I left the tracker as it was. The four cells it is behind on are listed in the card above if you want to change them yourself.

**One thing for you today:** purchasing asked for an answer on the closet 2B power by 4 December, so they can reply to the vendor. That is today, and it has had no reply.
"""

ANSWER_DRAFT = "Elliot Brandt in purchasing is the only one who talks to the vendor, so the answer goes to him. Here is a draft."

DRAFT = {
    "to": "Elliot Brandt",
    "subject": "RE: Vendor Question - Quote PRC-2026-0417 Expiration and Start Date",
    "body": ("Elliot,\n\nOn the closet 2B power: I cannot promise it for 11 January yet. Facilities needs a work request signed "
             "by the building manager, then about two weeks to schedule and one day of work, and their electrical "
             "supervisor is away from 21 December to 1 January. I am getting the request signed this week.\n\n"
             "Please ask Prairie Ridge to plan on closets 1A and 2A first. I will confirm closet 2B by 18 December, "
             "so a return trip can be priced before the award if it is needed.\n\n"
             "You will have the signed final scope of work by Monday.\n\nThanks,\nJordan"),
}
ANSWER_DRAFT_END = "Nothing is sent from here. Copy it into Outlook, or tell me what to change."

ANSWER_SLIDE = "I can build one slide from the tracker: the state in a sentence, the three open items, and the dates."
ANSWER_SLIDE_DONE = f"The slide is in **{FOLDER}** as `{SLIDE_FILE}`, and it is showing on the right. Tell me what to change, or open it in PowerPoint."
ANSWER_SLIDE_NO = "No file was made. The slide on the right is only a picture of what I would have written."

SLIDE = {
    "kind": "slide", "file": SLIDE_FILE, "title": "Bldg 1220 Cabling Upgrade", "subtitle": "Status as of 4 December",
    "state": "At risk", "line": "Quoted, not funded. The quote expires 18 Dec with no days to spare.",
    "bullets": ["Funding of $48,750 goes to the finance board on 9 Dec", "Signed scope of work is overdue since 20 Nov",
                "Closet 2B power needs a signed work request"],
    "dates": [["9 Dec", "Finance board", "due"], ["18 Dec", "Quote expires", "risk"], ["11 Jan", "Install can start", "open"],
              ["25 Jan", "Building's window ends", "open"], ["26 Feb", "Completion wanted", "open"]],
}

ANSWER_OFFLINE = """\
That is where the recording ends. This window is a trial of the look and feel, so nothing I say comes from the model.

Two more recorded turns are below. **New** at the top plays it all again.
"""


# ------------------------------------------------------------------------------------------------ the connections screen
#
# 35 items from three made-up projects. Project A is the test project's own emails, documents, tracker rows and
# loose files, retold without its letterhead. B and C are small invented projects that touch the same people and
# rooms. Each item carries what the model would be asked to pull out of it: people, places, references, and
# "claims" (an amount, a time someone or somewhere is unavailable, a need, a deadline, an earliest date, a due
# date, news about an action). The page finds the links from these claims by rule; none is listed here by hand.
# TODAY is the day the trial pretends it is.

TODAY = "2026-12-04"
DOT_PROJECTS = {"A": "Bldg 1220 cabling upgrade", "B": "Conference room AV refresh", "C": "Second floor wireless"}
QUOTE = "quote PRC-2026-0417"
AWARD = "the award on quote PRC-2026-0417"
INSTALL_DONE = "the Bldg 1220 install being finished"


def _item(id, proj, kind, date, title, who, text, people=(), places=(), refs=(), claims=(), loose=False):
    return {"id": id, "proj": proj, "kind": kind, "date": date, "title": title, "from": who, "text": text,
            "people": list(people), "places": list(places), "refs": list(refs), "claims": list(claims), "loose": loose}


DOT_ITEMS = [
    _item("a1", "A", "email", "2026-09-14", "Project kickoff", "Mara Lindqvist",
          "You are the project manager for the Building 1220 cabling upgrade: replace the old Cat 5e cable with Cat 6A and tidy "
          "comm closets 1A, 2A and 2B. Completion is wanted by 26 February. Survey by 25 September, draft scope of work by 9 October. "
          "Wes Holt is the technical lead. Anything the vendor needs to hear goes through Elliot Brandt.",
          ["Mara Lindqvist", "Wes Holt", "Elliot Brandt", "Dana Okafor"], ["Bldg 1220"], [],
          [{"k": "deadline", "of": "the Bldg 1220 upgrade being complete", "by": "2027-02-26", "why": "completion is wanted by then"}]),
    _item("a2", "A", "email", "2026-09-22", "Site survey results", "Jordan Avery",
          "Survey done 21 September. 144 drops: 52 from closet 1A, 48 from 2A, 44 from 2B. Closets 1A and 2A are ready. Closet 2B "
          "shares an outlet with the hallway and needs its own 20-amp circuit before the new rack goes in. About 10 working "
          "days of installation, evenings after 5 pm.",
          ["Wes Holt", "Priya Nand"], ["Bldg 1220", "Closet 2B"]),
    _item("a3", "A", "email", "2026-10-19", "FW: Quote PRC-2026-0417", "Elliot Brandt",
          "Quote from Prairie Ridge Cabling. Fixed price $48,750. Valid 60 days, so it expires 18 December. Material lead time "
          "21 days after award, 10 working days on site. Nothing is awarded. Do not contact the vendor directly. I need "
          "certified funding before I can do anything else.",
          ["Elliot Brandt"], ["Bldg 1220"], ["PRC-2026-0417"],
          [{"k": "amount", "of": QUOTE, "v": 48750},
           {"k": "deadline", "of": AWARD, "by": "2026-12-18", "why": "the quote expires that day"}]),
    _item("a4", "A", "email", "2026-10-21", "Funding request ($48,750)", "Jordan Avery",
          "Requesting funding of $48,750 for the Building 1220 cabling upgrade, against quote PRC-2026-0417 from Prairie Ridge "
          "Cabling, which expires 18 December. The scope of work and the quote are in the project folder.",
          ["Dana Okafor", "Elliot Brandt"], ["Bldg 1220"], ["PRC-2026-0417"], [{"k": "amount", "of": QUOTE, "v": 48750}]),
    _item("a5", "A", "email", "2026-10-28", "RE: Funding request, package submitted", "Dana Okafor",
          "The package is complete and went to the finance board today. The board meets 12 November. I cannot commit funds "
          "until it approves. This request competes with 11 others this quarter, so approval is not guaranteed.",
          ["Dana Okafor", "Elliot Brandt"], [], ["Finance board"]),
    _item("a6", "A", "email", "2026-11-03", "Award timeline and scope of work", "Elliot Brandt",
          "I cannot award until funding is approved and I have certified funds. The contractor cannot order materials or "
          "install until the award. Once I have funds, award takes me about 5 working days. I also need the final scope of "
          "work, signed, by 20 November. Version 1.2 is a draft.",
          ["Elliot Brandt", "Mara Lindqvist"], [], ["Scope of work"]),
    _item("a7", "A", "email", "2026-11-05", "Work request: 20A circuit, closet 2B", "Jordan Avery",
          "Closet 2B needs one dedicated 20-amp circuit before the new rack can be installed. Does this need a formal work "
          "request or a service call, and what are the cost and duration? An answer by 13 November, please. The contractor "
          "could be on site in January.",
          ["Tomas Greer", "Wes Holt"], ["Bldg 1220", "Closet 2B"], ["A-03"]),
    _item("a8", "A", "email", "2026-11-17", "RE: Funding request, board moved to 9 Dec", "Dana Okafor",
          "The 12 November board did not meet. It moved to 9 December. The request is still on the agenda. If the board "
          "approves on 9 December I can have certified funds to Elliot Brandt by 11 December, which leaves him the 5 working "
          "days he needs before the quote expires. It is tight but it works. If the board slips again we need a quote extension.",
          ["Dana Okafor", "Elliot Brandt"], [], ["Finance board", "PRC-2026-0417"],
          [{"k": "earliest", "of": AWARD, "on": "2026-12-18",
            "why": "the board meets 9 Dec, funds reach purchasing 11 Dec, and the award takes 5 working days",
            "fix": "Ask Elliot Brandt to request a quote extension from Prairie Ridge now, before the 9 Dec board."},
           {"k": "need", "who": "Elliot Brandt", "from": "2026-12-11", "to": "2026-12-18",
            "why": "the cabling award needs his 5 working days between the funds arriving and the quote expiring",
            "fix": "Ask Elliot Brandt where the cabling award sits in his queue for the week of 14 Dec."}]),
    _item("a9", "A", "email", "2026-11-24", "Outage windows for the cabling work", "Priya Nand",
          "No work 14 to 18 December, inspection week. No work 24 December to 4 January, minimum staffing. Best window is 11 "
          "to 25 January, evenings: with the 18 January holiday that is 10 working days. After 1 February the second floor "
          "starts a furniture replacement of about 3 weeks. I need 10 working days of notice before a crew arrives. I have "
          "heard nothing from facilities about the electrical work in closet 2B.",
          ["Priya Nand"], ["Bldg 1220", "Bldg 1220 second floor", "Closet 2B"], [],
          [{"k": "away", "who": "Bldg 1220", "from": "2026-12-14", "to": "2026-12-18", "why": "inspection week, no work"},
           {"k": "away", "who": "Bldg 1220", "from": "2026-12-24", "to": "2027-01-04", "why": "minimum staffing, no work"},
           {"k": "away", "who": "Bldg 1220 second floor", "from": "2027-02-01", "to": "2027-02-19", "why": "furniture replacement"},
           {"k": "deadline", "of": INSTALL_DONE, "by": "2027-01-25", "why": "the building's window ends then"}]),
    _item("a10", "A", "email", "2026-11-30", "FW: Vendor question, quote expiry and start date", "Elliot Brandt",
          "Prairie Ridge will hold the price until 18 December and not after. Their cable pricing goes up 1 January. If I "
          "award by 18 December, materials are on hand 8 January and they start Monday 11 January. Their question: will the "
          "power in closet 2B be ready by 11 January? If not they do closets 1A and 2A first and come back for 2B, and a "
          "return trip is a change to the quote. I need your answer by 4 December. I still do not have the signed scope of work.",
          ["Elliot Brandt"], ["Bldg 1220", "Closet 2B", "Bldg 1220 second floor"], ["PRC-2026-0417", "Scope of work"],
          [{"k": "due", "of": "The answer to purchasing on closet 2B power", "by": "2026-12-04",
            "fix": "Answer Elliot Brandt today on whether closet 2B will have power by 11 Jan."},
           {"k": "earliest", "of": INSTALL_DONE, "on": "2027-01-25",
            "why": "work starts 11 Jan and takes 10 working days, with the 18 Jan holiday in between",
            "fix": "Tell Priya Nand the install fills her whole window, and ask what happens if it runs one day over."},
           {"k": "need", "who": "Bldg 1220 second floor", "from": "2027-01-26", "to": "2027-02-26",
            "why": "a return trip for closet 2B would fall after the main install and before the 26 Feb completion date",
            "fix": "Ask Priya Nand whether a crew can work in closet 2B during the furniture replacement, before agreeing to a return trip."},
           ], loose=True),
    _item("a11", "A", "email", "2026-12-01", "RE: Work request: 20A circuit (follow-up)", "Jordan Avery",
          "Following up on my 5 November email. No reply, and I left a voicemail on 19 November. The contractor may start 11 "
          "January and has asked whether closet 2B will have power by then. Can the circuit be in place before 11 January, "
          "and what do you need from me to get it scheduled?",
          ["Tomas Greer"], ["Closet 2B"], ["A-03"],
          [{"k": "news", "of": "A-03", "on": "2026-12-01", "says": "a follow-up was sent after a voicemail on 19 Nov"}], loose=True),
    _item("a12", "A", "note", "2026-12-03", "Phone note: call with Tomas Greer", "Jordan Avery",
          "He never saw the 5 November email; it went to an old shop inbox. The closet 2B circuit is not a service call. It "
          "needs a formal work request signed by the building manager, Priya Nand. Once he has it: about 2 weeks to get on "
          "the schedule, then 1 day of work. Rough cost $1,800 from facilities' own funds. He is on leave 21 December to 1 "
          "January. I need to get the work request to Priya Nand this week.",
          ["Tomas Greer", "Priya Nand"], ["Closet 2B"], ["A-03"],
          [{"k": "news", "of": "A-03", "on": "2026-12-03", "says": "it needs a work request signed by Priya Nand, then about 2 weeks to schedule and 1 day of work"},
           {"k": "away", "who": "Tomas Greer", "from": "2026-12-21", "to": "2027-01-01", "why": "on leave"},
           {"k": "need", "who": "Tomas Greer", "from": "2026-12-07", "to": "2027-01-08",
            "why": "the closet 2B circuit needs about 2 weeks on his schedule and a day of work before the 11 Jan start",
            "fix": "Get the work request signed by Priya Nand and to Tomas Greer by Monday 7 Dec, and ask for a date before his leave."}],
          loose=True),
    _item("a13", "A", "document", "2026-10-19", "Quote PRC-2026-0417 (PDF)", "Prairie Ridge Cabling",
          "Cat 6A cable for 144 drops, patch panels, cable management for 3 closets, removal of old cable, testing and "
          "labeling. Total $48,750, fixed price. Expires 18 December. Price assumes one trip; a return trip for a closet "
          "that is not ready is priced separately. Price assumes the dedicated 20-amp circuit in closet 2B is there before "
          "installation starts.",
          ["Elliot Brandt"], ["Bldg 1220", "Closet 2B"], ["PRC-2026-0417"], [{"k": "amount", "of": QUOTE, "v": 48750}]),
    _item("a14", "A", "document", "2026-10-05", "Scope of work v1.2 DRAFT (PDF)", "Jordan Avery",
          "Not signed. Replace Cat 5e with Cat 6A for 144 drops in closets 1A, 2A and 2B. Materials on site within 21 days "
          "of award. Installation no more than 10 working days, weekdays 5 pm to 11 pm. 10 working days of notice before the "
          "first day on site. The customer provides the 20-amp circuit in closet 2B before equipment goes in there.",
          [], ["Bldg 1220", "Closet 2B"], ["Scope of work"]),
    _item("a15", "A", "tracker", "2026-09-21", "A-01 Site survey of the three closets", "Tracker",
          "Closed. Complete. Done 21 September. 144 drops. Closet 2B needs its own 20-amp circuit.", ["Wes Holt"], ["Bldg 1220"], ["A-01"]),
    _item("a16", "A", "tracker", "2026-10-19", "A-02 Get the vendor quote", "Tracker",
          "Closed. Complete. Quote PRC-2026-0417 received 19 October.", ["Elliot Brandt"], [], ["A-02", "PRC-2026-0417"]),
    _item("a17", "A", "tracker", "2026-11-05", "A-03 Dedicated 20A circuit in closet 2B", "Tracker",
          "With facilities. Due 13 November. Open, no response. Asked 5 November whether this is a work request or a "
          "service call, plus cost and duration. No answer yet.",
          ["Tomas Greer"], ["Closet 2B"], ["A-03"],
          [{"k": "due", "of": "A-03, the answer on the closet 2B circuit", "by": "2026-11-13"},
           {"k": "state", "of": "A-03", "as_of": "2026-11-05", "says": "no answer yet"}]),
    _item("a18", "A", "tracker", "2026-11-17", "A-04 Funding approval by the finance board", "Tracker",
          "With finance. Due 9 December. Open. Board slipped from 12 November to 9 December. Certified funds to purchasing "
          "by 11 December if approved.", ["Dana Okafor"], [], ["A-04", "Finance board"]),
    _item("a19", "A", "tracker", "2026-11-03", "A-05 Contract award", "Tracker",
          "With purchasing. Due 18 December. Blocked. Cannot award until funding is approved and the signed scope of work "
          "is delivered. Award takes 5 working days. Quote expires 18 December.", ["Elliot Brandt"], [], ["A-05", "PRC-2026-0417"]),
    _item("a20", "A", "tracker", "2026-11-03", "A-06 On-site installation, 10 working days", "Tracker",
          "With the vendor. Planned start 11 January. Blocked. Cannot install until the award. Closet 2B also needs the "
          "circuit. 21-day material lead time. Wes Holt is the technical lead on site.",
          ["Wes Holt"], ["Bldg 1220"], ["A-06"],
          [{"k": "need", "who": "Wes Holt", "from": "2027-01-11", "to": "2027-01-25",
            "why": "he is the technical lead for the 10 days the crew is on site",
            "fix": "Ask Wes Holt who covers the cabling install while he is at his course, or move one of the two."}]),
    _item("a21", "A", "tracker", "2026-11-03", "A-07 Send the signed scope of work", "Tracker",
          "Mine. Due 20 November. Open. Version 1.2 is still a draft. Finalize, get Mara Lindqvist's signature, send to "
          "Elliot Brandt.", ["Mara Lindqvist", "Elliot Brandt"], [], ["A-07", "Scope of work"],
          [{"k": "due", "of": "A-07, the signed scope of work", "by": "2026-11-20",
            "fix": "Finalize scope of work v1.2 and get Mara Lindqvist's signature. The award cannot happen without it."}]),
    _item("a22", "A", "tracker", "2026-11-24", "A-08 Give the building manager 10 working days notice", "Tracker",
          "Mine. Due 24 December. Open. Notice is due 10 working days before the first day on site. Send once the start "
          "date is firm.", ["Priya Nand"], ["Bldg 1220"], ["A-08"]),
    _item("a23", "A", "tracker", "2026-10-19", "Tracker facts: the quote", "Tracker",
          "Vendor Prairie Ridge Cabling. Quote number PRC-2026-0417. Quote amount $46,750.00. Quote expires 18 December. "
          "Material lead time 21 days after award.", [], [], ["PRC-2026-0417"], [{"k": "amount", "of": QUOTE, "v": 46750}]),

    _item("b1", "B", "email", "2026-11-18", "AV refresh: on the 9 Dec board too", "Dana Okafor",
          "Your $31,200 request for the conference room AV refresh goes to the same finance board on 9 December. The board "
          "funds in priority order and you now have two requests in front of it. Tell me by 7 December which one matters "
          "more if only one is funded.", ["Dana Okafor"], ["Bldg 1310 conference room"], ["Finance board", "NAV-2291"],
          [{"k": "due", "of": "Ranking your two funding requests for the board", "by": "2026-12-07",
            "fix": "Tell Dana Okafor by 7 Dec that the cabling upgrade ranks first: its quote expires 18 Dec and the AV quote holds until 31 Jan."}]),
    _item("b2", "B", "email", "2026-12-01", "Awards queued for December", "Elliot Brandt",
          "For your planning on the AV contract: I have three awards queued for the week of 14 December. Each takes about 5 "
          "working days and I work them in the order the certified funds arrive.", ["Elliot Brandt"], [], ["NAV-2291"],
          [{"k": "away", "who": "Elliot Brandt", "from": "2026-12-14", "to": "2026-12-18",
            "why": "three other awards are queued, worked in the order funds arrive"}]),
    _item("b3", "B", "document", "2026-11-10", "Quote NAV-2291, Northfield AV", "Northfield AV",
          "Two displays, a ceiling microphone array, a camera and a control panel for the conference room. Total $31,200. "
          "Valid until 31 January. Two floor boxes need power before installation.", [], ["Bldg 1310 conference room"], ["NAV-2291"],
          [{"k": "amount", "of": "quote NAV-2291", "v": 31200}]),
    _item("b4", "B", "email", "2026-11-25", "RE: Floor box power, conference room", "Tomas Greer",
          "The shop is booked through 18 December and I am on leave 21 December to 1 January. The earliest I can look at new "
          "work is the week of 4 January. Send a signed work request and I will put it in line.",
          ["Tomas Greer"], ["Bldg 1310 conference room"], [],
          [{"k": "away", "who": "Tomas Greer", "from": "2026-12-07", "to": "2026-12-18", "why": "his shop is booked"},
           {"k": "away", "who": "Tomas Greer", "from": "2026-12-21", "to": "2027-01-01", "why": "on leave"}]),
    _item("b5", "B", "tracker", "2026-11-25", "B-03 AV install, conference room", "Tracker",
          "With the vendor. Wanted by 30 January. Open. Needs the award and power to two floor boxes first.",
          [], ["Bldg 1310 conference room"], ["B-03", "NAV-2291"]),
    _item("b6", "B", "note", "2026-11-20", "Room bookings in January", "Jordan Avery",
          "The conference room is booked 12 and 13 January for an offsite. No installers in the room on those days.",
          [], ["Bldg 1310 conference room"], [],
          [{"k": "away", "who": "Bldg 1310 conference room", "from": "2027-01-12", "to": "2027-01-13", "why": "booked for an offsite"}]),

    _item("c1", "C", "email", "2026-11-12", "Access points need the new cable", "Wes Holt",
          "The 12 new wireless access points on the second floor draw more power than the old Cat 5e cable can carry. They "
          "need the Cat 6A drops from the cabling upgrade. 8 of the 12 are fed from closet 2B.",
          ["Wes Holt"], ["Bldg 1220 second floor", "Closet 2B"]),
    _item("c2", "C", "document", "2026-11-19", "Order confirmation: 12 access points", "Supplier",
          "12 access points ordered. Delivery 20 January. The licences start 1 February whether or not the access points "
          "are mounted.", [], ["Bldg 1220 second floor"]),
    _item("c3", "C", "tracker", "2026-11-19", "C-02 Mount access points, second floor", "Tracker",
          "Mine. Planned 1 to 5 February. Open. Ceiling work on the second floor, two people, about a week.",
          ["Wes Holt"], ["Bldg 1220 second floor"], ["C-02"],
          [{"k": "need", "who": "Bldg 1220 second floor", "from": "2027-02-01", "to": "2027-02-05",
            "why": "mounting 12 access points is a week of ceiling work on that floor",
            "fix": "Ask Priya Nand whether the access points can go up in the last week of January, before the furniture work starts."}]),
    _item("c4", "C", "email", "2026-11-27", "Ceiling access, second floor, early February", "Jordan Avery",
          "Could we have ceiling access on the second floor of Building 1220 for the week of 1 February, to mount wireless "
          "access points? An answer by 11 December would help me book the lift.", ["Priya Nand"], ["Bldg 1220 second floor", "Bldg 1220"]),
    _item("c5", "C", "email", "2026-11-26", "Out for training in January", "Wes Holt",
          "Heads up for the wireless schedule: I am at a training course from 11 to 22 January and will not be reachable "
          "during the day.", ["Wes Holt"], [], [],
          [{"k": "away", "who": "Wes Holt", "from": "2027-01-11", "to": "2027-01-22", "why": "at a training course"}]),
    _item("c6", "C", "note", "2026-11-13", "Wireless survey notes", "Jordan Avery",
          "Coverage is weak in the east wing of the second floor and in both stairwells. 12 access points cover it, 4 fed "
          "from closet 2A and 8 from closet 2B.", [], ["Bldg 1220 second floor", "Closet 2B"]),
]

# One 300-number vector for each item above, in order, as signed bytes. They were made once with spaCy's
# en_core_web_md word vectors (the mean over an item's content words, then centered), as a stand-in for the
# vectors a model service's embeddings endpoint would return. The page turns them into the map.
DOT_VECTORS = (
    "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"
)


class Stopped(Exception):
    pass


class Recording:
    """Plays the recorded conversation. It only publishes events and waits for answers."""

    def __init__(self, hub: Hub, pace: float) -> None:
        self.hub, self.pace = hub, pace
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.cancel = threading.Event()
        self.answer: tuple[int, str] | None = None
        self.answered = threading.Event()
        self.pending = 0          # the card waiting for an answer
        self.serial = 0           # ids for replies, actions and cards
        self.uploads: dict[str, dict] = {}
        self.fresh()

    def fresh(self) -> None:
        self.stage = 0            # 0 nothing asked yet, 1 the status turn has run
        self.tracker_changed = False
        self.added: dict[str, str] = {}      # tasks taken from the connections screen: finding -> where it went
        self.extra_rows: list[list[str]] = []
        self.files: list[list[str]] = []
        self.tokens = 0
        self.hub.publish("hello", project=PROJECT, folder=FOLDER, model="Gemini 3.1 Pro", starters=STARTERS, credits=62,
                         todo=["Get the work request to Priya Nand for signature", "Send the scope of work for signature"])

    # ---- called from request threads

    def busy(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def send(self, text: str, file_ids: list[str]) -> None:
        with self.lock:
            if self.busy():
                return
            files = [self.uploads[i] for i in file_ids if i in self.uploads]
            self.hub.publish("user", text=text, files=files)
            low = text.lower()
            if files:
                turn, args = self.turn_file, (files,)
            elif self.stage == 0 and re.search(r"\b(draft|reply)\b", low):
                turn, args = self.turn_draft, ()
            elif self.stage == 0 and "slide" in low:
                turn, args = self.turn_slide, ()
            elif self.stage == 0:
                turn, args = self.turn_status, ()
            elif re.search(r"\b(draft|reply|vendor|email)\b", low):
                turn, args = self.turn_draft, ()
            elif re.search(r"\b(slide|powerpoint|deck|brief)", low):
                turn, args = self.turn_slide, ()
            else:
                turn, args = self.turn_offline, ()
            self.cancel.clear()
            self.thread = threading.Thread(target=self.run, args=(turn, args), daemon=True)
            self.thread.start()

    def give(self, card: int, choice: str) -> None:
        if card == self.pending:
            self.answer = (card, choice)
            self.answered.set()

    def stop(self) -> None:
        self.cancel.set()

    def new(self) -> None:
        with self.lock:
            self.cancel.set()
            if self.thread:
                self.thread.join(3)
            self.hub.reset()
            self.fresh()

    def undo(self) -> None:
        with self.lock:
            if self.busy():
                self.hub.publish("toast", text="Undo waits until Eustace has finished this step.")
            elif not self.tracker_changed:
                self.hub.publish("toast", text="Nothing to undo: no file has been changed.")
            else:
                self.tracker_changed = False
                self.show_tracker(show=True)
                self.file("put back", TRACKER)
                self.hub.publish("undone", text=f"Undo: {TRACKER} is back the way it was before the four cells changed.")

    def add_task(self, key: str, text: str, proj: str) -> None:
        with self.lock:
            if not key or not text or key in self.added:
                return
            if proj == "A":
                ref = f"A-{len(SHEET_ACTIONS['rows']) + len(self.extra_rows):02d}"
                self.extra_rows.append([ref, "Me", text, "", "", "Open", "Proposed on the connections screen."])
                self.added[key] = f"{ref} in the tracker"
                self.show_tracker(show=False)
                self.file("changed", TRACKER)
            else:
                self.added[key] = f"a new row in the tracker of {DOT_PROJECTS.get(proj, 'that project')} (not shown in this trial)"
            self.hub.publish("task_added", key=key, where=self.added[key])

    # ---- the turns

    def run(self, turn, args) -> None:
        try:
            turn(*args)
        except Stopped:
            self.hub.publish("stopped")
        finally:
            self.pending = 0
            self.hub.publish("idle")

    def turn_status(self) -> None:
        steps = [{"text": s, "state": "todo"} for s in STEPS]

        def step(n: int, label: str) -> None:
            for i, s in enumerate(steps):
                s["state"] = "done" if i < n else "now" if i == n else s["state"] if s["state"] == "skipped" else "todo"
            self.hub.publish("steps", items=[dict(s) for s in steps])
            if n < len(steps):
                self.hub.publish("busy", label=label)

        step(0, "Reading the project record")
        self.act("Read the project record", "_project.md, 41 lines\nGoal, people, decisions so far, and the open questions.", 0.7)
        self.file("read", "_project.md")
        self.act("Opened the tracker", f"{TRACKER}\n2 sheets: Action Tracker (8 actions), Timeline (7 events).", 0.9)
        self.file("read", TRACKER)
        self.show_tracker(show=True)
        step(1, "Reading the mail and the loose files")
        self.act("Read 5 emails since the funding request, and 3 files not yet in the tracker",
                 "28 Oct  RE: Funding Request - Bldg 1220 Cabling Upgrade\n03 Nov  Award Timeline and Scope of Work\n"
                 "05 Nov  Work Request - Dedicated 20A Circuit, Closet 2B\n17 Nov  RE: Funding Request - Bldg 1220 Cabling Upgrade\n"
                 "24 Nov  Outage Windows for Cabling Work\n\nNot in the tracker yet:\n"
                 "FW: Vendor Question - Quote PRC-2026-0417 Expiration and Start Date\n"
                 "RE: Work Request - Dedicated 20A Circuit, Closet 2B\nphone note greer.txt (3 Dec)", 1.3)
        for name in ("RE Funding Request (28 Oct).msg", "Award Timeline and SOW.msg", "Work Request 20A Circuit.msg",
                     "RE Funding Request (17 Nov).msg", "Outage Windows.msg", "FW Vendor Question.msg",
                     "RE Work Request 20A Circuit.msg", "phone note greer.txt"):
            self.file("read", name)
        self.note("Funding", "$48,750 asked 21 Oct. Board moved from 12 Nov to 9 Dec. Not decided.")
        self.say(ANSWER_PLAN)
        choice = self.ask("plan", title="The plan", steps=["Compare the dates in the mail with the tracker",
                          "Bring the tracker up to date (I will show you each cell first)", "Sum up where it stands"],
                          options=[["go", "Go ahead", "main"], ["skip", "Skip the tracker update", ""], ["stop", "Stop", ""]])
        if choice == "stop":
            raise Stopped
        if choice == "skip":
            steps[3]["state"] = "skipped"
        step(2, "Comparing dates")
        self.pause(0.9)
        self.note("Deadlines", " 4 Dec  answer the vendor's question\n 9 Dec  finance board\n18 Dec  quote expires\n11 Jan  install can start")
        self.say(ANSWER_STATUS)
        self.hub.publish("chart", title="Days late so far", unit=" d",
                         rows=[["Funding decision", 27], ["Contract award", 28], ["Answer on the circuit", 21], ["Signed scope of work", 14]])
        self.pause(0.5)
        changed = False
        if choice != "skip":
            step(3, "Waiting for your answer")
            self.say(ANSWER_BEFORE_WRITE)
            answer = self.ask("approval", title="Eustace wants to change 4 cells in", file=TRACKER, where=f"in {FOLDER}",
                              sheet="Action Tracker", changes=[list(c) for c in CHANGES],
                              safety="A copy of the file is kept first, so Undo brings it back.",
                              detail=("edit_excel(\n  path=\"" + TRACKER + "\",\n  sheet=\"Action Tracker\",\n  cells={\n"
                                      + "".join(f"    \"{c}\": \"{new}\",\n" for c, _, new in CHANGES) + "  }\n)"),
                              options=[["yes", "Allow", "main"], ["always", "Always allow for this file", ""], ["no", "Don't allow", ""]])
            if answer in ("yes", "always"):
                self.hub.publish("busy", label="Updating the tracker")
                self.pause(0.7)
                self.tracker_changed = changed = True
                self.show_tracker(show=True)
                self.file("changed", TRACKER)
                self.act("Changed 4 cells in the tracker", "\n".join(f"{c}: {old}  ->  {new}" for c, old, new in CHANGES), 0.2)
            else:
                steps[3]["state"] = "skipped"
        step(4, "Writing it up")
        self.say(ANSWER_CHANGED if changed else ANSWER_NOT_CHANGED)
        step(5, "")
        self.stage = 1
        self.suggest()

    def turn_draft(self) -> None:
        self.hub.publish("busy", label="Reading the vendor's question")
        self.act("Read the vendor's question (19 Oct)", "FW: Vendor Question - Quote PRC-2026-0417 Expiration and Start Date\n"
                 "Asks whether closet 2B will have power by 11 Jan. Answer wanted by 4 Dec.", 1.0)
        self.file("read", "FW Vendor Question.msg")
        self.say(ANSWER_DRAFT)
        self.hub.publish("draft", **DRAFT)
        self.pause(0.3)
        self.say(ANSWER_DRAFT_END)
        self.suggest()

    def turn_slide(self) -> None:
        self.hub.publish("busy", label="Reading the tracker")
        self.act("Read the tracker", f"{TRACKER}\nAction Tracker: 8 actions, 6 open.", 0.8)
        self.file("read", TRACKER)
        self.say(ANSWER_SLIDE)
        answer = self.ask("approval", title="Eustace wants to make a new file:", file=SLIDE_FILE, where=f"in {FOLDER}",
                          changes=[], safety="Nothing is replaced. Undo removes the new file.",
                          detail=f"write_pptx(\n  path=\"{SLIDE_FILE}\",\n  slides=1,\n  layout=\"Title and Content\"\n)",
                          options=[["yes", "Allow", "main"], ["no", "Don't allow", ""]])
        self.hub.publish("busy", label="Building the slide")
        self.pause(0.9)
        self.hub.publish("preview", doc=dict(SLIDE, written=answer == "yes"), show=True)
        if answer == "yes":
            self.file("made", SLIDE_FILE)
        self.say(ANSWER_SLIDE_DONE if answer == "yes" else ANSWER_SLIDE_NO)
        self.suggest()

    def turn_file(self, files: list[dict]) -> None:
        self.hub.publish("busy", label="Looking at what you gave me")
        self.pause(0.6)
        for f in files:
            self.act(f"Received {f['name']}", f"{f['size']}, {f['what']}\nfingerprint {f['sha']}", 0.3)
            self.file("given", f["name"])
        listed = "\n".join(f"- **{f['name']}**: {f['what']}, {f['size']}" for f in files)
        self.say(f"I have {'it' if len(files) == 1 else 'them'}:\n\n{listed}\n\nThe real Eustace would open "
                 f"{'it' if len(files) == 1 else 'each one'} and work on it where it sits. This trial only plays a recording, "
                 "so I looked at the size and the kind and kept no copy.")
        self.suggest()

    def turn_offline(self) -> None:
        self.hub.publish("busy", label="Thinking")
        self.pause(0.5)
        self.say(ANSWER_OFFLINE)
        self.suggest()

    # ---- the pieces a turn is made of

    def suggest(self) -> None:
        items = [STARTERS[2]["text"], STARTERS[3]["text"]]
        if self.stage == 0:
            items.insert(0, ASK)
        self.hub.publish("suggest", items=items)

    def pause(self, seconds: float) -> None:
        if self.cancel.wait(seconds * self.pace) or self.cancel.is_set():
            raise Stopped

    def uid(self) -> int:
        self.serial += 1
        return self.serial

    def say(self, text: str) -> None:
        n = self.uid()
        self.hub.publish("reply", n=n)
        try:
            for piece in re.findall(r"\S+\s*", text):
                self.pause(0.035)
                self.hub.publish("delta", n=n, text=piece)
        except Stopped:
            self.hub.publish("reply_end", n=n, stopped=True)
            raise
        self.tokens += len(text) // 4 + 2600
        self.hub.publish("reply_end", n=n)
        self.hub.publish("meter", tokens=self.tokens)

    def act(self, text: str, detail: str, seconds: float) -> None:
        n = self.uid()
        self.hub.publish("act", n=n, text=text, detail=detail, state="run")
        try:
            self.pause(seconds)
        finally:
            self.hub.publish("act_done", n=n, stopped=self.cancel.is_set())

    def ask(self, kind: str, **card) -> str:
        n = self.uid()
        self.answered.clear()
        self.answer, self.pending = None, n
        self.hub.publish("card", n=n, kind=kind, **card)
        self.hub.publish("busy", label="Waiting for your answer", waiting=True)
        while not self.answered.wait(0.1):
            if self.cancel.is_set():
                self.hub.publish("card_done", n=n, choice="", label="Stopped")
                raise Stopped
        choice = self.answer[1] if self.answer else ""
        label = next((o[1] for o in card["options"] if o[0] == choice), choice)
        self.pending = 0
        self.hub.publish("card_done", n=n, choice=choice, label=label)
        return choice

    def note(self, title: str, body: str) -> None:
        self.hub.publish("note", title=title, body=body)

    def file(self, how: str, name: str) -> None:
        self.files = [f for f in self.files if f[1] != name or f[0] == "read" and how != "read"]
        if not any(f[1] == name and f[0] == how for f in self.files):
            self.files.append([how, name])
        self.hub.publish("files", items=[list(f) for f in self.files])

    def show_tracker(self, show: bool) -> None:
        actions = {"name": SHEET_ACTIONS["name"], "widths": SHEET_ACTIONS["widths"], "rows": [list(r) for r in SHEET_ACTIONS["rows"]]}
        changed = {}
        if self.tracker_changed:
            for cell, old, new in CHANGES:
                actions["rows"][int(cell[1:]) - 1][ord(cell[0]) - 65] = new
                changed[cell] = old
        for row in self.extra_rows:
            actions["rows"].append(list(row))
            changed.update({f"{chr(65 + c)}{len(actions['rows'])}": "(new row)" for c in range(len(row))})
        self.hub.publish("preview", show=show, doc={"kind": "workbook", "file": TRACKER, "sheets": [actions, SHEET_TIMELINE],
                                                     "changed": {"Action Tracker": changed}})


# ------------------------------------------------------------------------------------------------ the check

class Check:
    """What --check has found so far, and the lines printed at the end."""

    ORDER = [("listen", "Python listens on 127.0.0.1"), ("self", "Python reaches its own page"), ("edge", "Edge found"),
             ("app", "Edge opened the local page in app mode"), ("tab", "Edge opened the local page as a tab"),
             ("startup", "Start-up time"), ("chrome", "Window has no tabs or address bar"),
             ("firewall", "No firewall window appeared"), ("stream", "Replies can stream (not held back)"),
             ("post", "The page can send to Python"), ("copy", "Copy to the clipboard"), ("paste", "Paste from the clipboard"),
             ("drop", "Drag a file from a folder onto the window"), ("outlook", "Drag an email from Outlook (optional)"),
             ("close", "Closing the window ends the program")]

    def __init__(self) -> None:
        self.found: dict[str, tuple[bool | None, str]] = {}
        self.lock = threading.Lock()
        self.launched = 0.0
        self.first_hit = 0.0
        self.ready = threading.Event()
        self.info: list[str] = []

    def set(self, key: str, ok: bool | None, note: str = "") -> None:
        with self.lock:
            self.found[key] = (ok, note)

    def lines(self) -> list[str]:
        out = []
        for key, label in self.ORDER:
            if key == "tab" and key not in self.found:
                continue
            ok, note = self.found.get(key, (None, "not tried"))
            mark = "[ok]" if ok else "[NO]" if ok is False else "[--]"
            out.append(f"  {mark} {label}" + (f": {note}" if note else ""))
        return out + [f"       {line}" for line in self.info]


# ------------------------------------------------------------------------------------------------ the server

class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False   # on Windows this option would let another program take the port over

    def __init__(self, port: int) -> None:
        super().__init__(("127.0.0.1", port), Handler)
        self.key = secrets.token_urlsafe(18)
        self.hub = Hub()
        self.recording: Recording | None = None
        self.check: Check | None = None

    def server_bind(self) -> None:
        # HTTPServer.server_bind looks the PC's full name up, which can take seconds on some networks
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"

    @property
    def url(self) -> str:
        return f"{self.origin}/{self.key}/"


class Handler(BaseHTTPRequestHandler):
    server: Server
    server_version, sys_version = "Eustace", ""

    def log_message(self, *args) -> None:
        pass

    def route(self) -> str | None:
        """The part of the path after the key, or None when the request is not from our own page."""
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            return None
        origin = self.headers.get("Origin")
        if origin is not None and origin != self.server.origin:
            return None
        parts = self.path.split("?", 1)[0].split("/", 2)
        if len(parts) < 3 or not secrets.compare_digest(parts[1].encode(), self.server.key.encode()):
            return None
        return parts[2]

    def reply(self, status: int, body: bytes, kind: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def json(self, value, status: int = 200) -> None:
        self.reply(status, json.dumps(value).encode(), "application/json")

    def do_GET(self) -> None:
        try:
            where = self.route()
            check = self.server.check
            if check and not check.first_hit and where is not None:
                check.first_hit = time.perf_counter()
            if where == "":
                nonce = secrets.token_urlsafe(12)
                page = (CHECK_PAGE if check else PAGE).replace("__NONCE__", nonce)
                self.reply(200, page.encode(), "text/html; charset=utf-8", {
                    "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
                                               "img-src data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"})
            elif where == "dots" and self.server.recording:
                self.json({"today": TODAY, "projects": DOT_PROJECTS, "items": DOT_ITEMS, "vectors": "".join(DOT_VECTORS)})
            elif where == "events":
                self.events()
            elif where == "ticks" and check:
                self.ticks()
            else:
                self.reply(404, b"Not found", "text/plain")
        except OSError:
            pass

    def events(self) -> None:
        try:
            last = int(self.headers.get("Last-Event-ID") or 0)
        except ValueError:
            last = 0
        hub = self.server.hub
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        hub.join()
        try:
            self.wfile.write(b"retry: 400\n\n")
            self.wfile.flush()
            while True:
                batch = hub.after(last, 2.0)
                if batch:
                    last = batch[-1]["id"]
                    self.wfile.write("".join(f"id: {e['id']}\ndata: {json.dumps(e)}\n\n" for e in batch).encode())
                else:
                    self.wfile.write(b": still here\n\n")   # a write is the only way to learn the page has gone
                self.wfile.flush()
        except OSError:
            pass
        finally:
            hub.leave()

    def ticks(self) -> None:
        """Five lines a quarter second apart, for the check to see whether they arrive apart or all at once."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        for n in range(5):
            self.wfile.write(f"data: {n}\n\n".encode())
            self.wfile.flush()
            time.sleep(0.25)
        self.wfile.write(b"event: end\ndata: x\n\n")
        self.wfile.flush()

    def do_POST(self) -> None:
        try:
            where = self.route()
            if where is None or not where.startswith("api/"):
                return self.reply(404, b"Not found", "text/plain")
            name = where[4:]
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            limit = UPLOAD_LIMIT if name == "upload" else POST_LIMIT
            if length < 0 or length > limit:
                return self.json({"error": f"That is larger than this trial takes ({human_size(limit)})."}, 413)
            body = self.rfile.read(length) if length else b""
            if name == "upload":
                return self.upload(body)
            try:
                data = json.loads(body or b"{}")
                if not isinstance(data, dict):
                    raise ValueError
            except ValueError:
                return self.json({"error": "not understood"}, 400)
            hub, rec, check = self.server.hub, self.server.recording, self.server.check
            if name == "bye":
                with hub.cond:
                    hub.said_bye = True
            elif rec and name == "send":
                text = str(data.get("text", ""))[:4000].strip()
                files = [str(i) for i in data.get("files", [])][:20] if isinstance(data.get("files"), list) else []
                if text or files:
                    rec.send(text, files)
            elif rec and name == "answer":
                rec.give(int(data.get("card", 0)), str(data.get("choice", ""))[:20])
            elif rec and name == "stop":
                rec.stop()
            elif rec and name == "new":
                rec.new()
            elif rec and name == "undo":
                rec.undo()
            elif rec and name == "task":
                rec.add_task(str(data.get("key", ""))[:200], str(data.get("text", ""))[:400].strip(), str(data.get("proj", ""))[:1])
            elif check and name == "ready":
                check.ready.set()
                check.info = [str(line)[:160] for line in data.get("info", [])][:8]
                took = time.perf_counter() - check.launched
                check.set("startup", True, f"{took:.1f} s from asking Edge to the page being ready")
            elif check and name == "result":
                key = str(data.get("key", ""))
                if key in dict(Check.ORDER):
                    ok = data.get("ok")
                    check.set(key, ok if isinstance(ok, bool) else None, str(data.get("note", ""))[:160])
            elif check and name == "echo":
                return self.json({"echo": data.get("text")})
            else:
                return self.json({"error": "unknown"}, 404)
            self.json({"ok": True})
        except (OSError, ValueError):
            pass

    def upload(self, body: bytes) -> None:
        name = os.path.basename(unquote(self.headers.get("X-File-Name", "file")).replace("\\", "/"))[:200] or "file"
        entry = {"id": secrets.token_hex(6), "name": name, "size": human_size(len(body)), "bytes": len(body),
                 "what": describe_file(name, body), "sha": hashlib.sha256(body).hexdigest()[:12]}
        if self.server.recording:
            self.server.recording.uploads[entry["id"]] = entry
        self.json(entry)


# ------------------------------------------------------------------------------------------------ the pages

SHARED_STYLE = r"""
:root{--ground:#161618;--panel:#1f1f23;--raised:#26262b;--line:#3a3a41;--text:#d2d2d6;--strong:#ebebee;--dim:#93939b;
--blue:#74b4e4;--cyan:#6fc2cf;--green:#84c98e;--yellow:#dcc472;--red:#e88484;--magenta:#c9a0dc;--on-blue:#10202c;
--mark:rgba(132,201,142,.20);--shadow:0 6px 24px rgba(0,0,0,.45);color-scheme:dark}
:root[data-theme=light]{--ground:#f7f6f3;--panel:#eceae4;--raised:#ffffff;--line:#cdcac2;--text:#33333a;--strong:#111114;
--dim:#6b6b74;--blue:#1d6fb3;--cyan:#0f7684;--green:#2f7d3b;--yellow:#8a6a00;--red:#c0392b;--magenta:#7d4e9e;--on-blue:#ffffff;
--mark:rgba(47,125,59,.16);--shadow:0 6px 24px rgba(0,0,0,.14);color-scheme:light}
*{box-sizing:border-box}
html,body{height:100%;margin:0}
body{background:var(--ground);color:var(--text);font:15px/1.5 "Segoe UI Variable Text","Segoe UI",system-ui,-apple-system,sans-serif;overflow:hidden}
button{font:inherit;color:inherit;background:none;border:1px solid var(--line);border-radius:8px;padding:5px 12px;cursor:pointer}
button:hover{border-color:var(--dim);background:var(--raised)}
button:focus-visible,textarea:focus-visible,[tabindex]:focus-visible{outline:2px solid var(--blue);outline-offset:2px}
button.main{background:var(--blue);border-color:var(--blue);color:var(--on-blue);font-weight:600}
button.main:hover{filter:brightness(1.08);background:var(--blue)}
button[disabled]{opacity:.45;cursor:default}
code,pre,.mono{font-family:"Cascadia Mono","Cascadia Code",Consolas,ui-monospace,monospace;font-size:.9em}
::selection{background:color-mix(in srgb,var(--blue) 40%,transparent)}
::-webkit-scrollbar{width:11px;height:11px}::-webkit-scrollbar-thumb{background:var(--line);border-radius:6px;border:2px solid var(--ground)}
::-webkit-scrollbar-thumb:hover{background:var(--dim)}::-webkit-scrollbar-corner{background:transparent}
"""

PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Eustace</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Cpath fill='%2374b4e4' d='M12 1c1 6 4 9 11 11-7 2-10 5-11 11-1-6-4-9-11-11 7-2 10-5 11-11z'/%3E%3C/svg%3E">
<style>__SHARED_STYLE__
#app{display:grid;grid-template-rows:auto minmax(0,1fr);grid-template-columns:minmax(0,1fr);height:100%}
header{display:flex;align-items:center;gap:6px;padding:8px 14px;border-bottom:1px solid var(--line);background:var(--panel);white-space:nowrap;min-width:0;overflow:hidden}
.brand{display:flex;align-items:center;gap:8px;font-weight:700;color:var(--strong);font-size:16px;margin-right:6px}
.star{width:20px;height:20px;fill:var(--blue);flex:none}
.busy .star{animation:turn 2.4s ease-in-out infinite}
@keyframes turn{0%{transform:rotate(0) scale(1)}50%{transform:rotate(180deg) scale(.72)}100%{transform:rotate(360deg) scale(1)}}
@media (prefers-reduced-motion:reduce){.busy .star{animation:none}*{transition:none!important;animation-duration:.01s!important}}
.project{color:var(--dim);overflow:hidden;text-overflow:ellipsis;min-width:0;flex:0 1 auto}
header>button,header .views,header .brand,header .meter{flex:none}
.project b{color:var(--text);font-weight:600}
header .gap{flex:1}
header button{border-color:transparent;padding:5px 10px;display:flex;align-items:center;gap:6px}
header button svg{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.meter{display:flex;align-items:center;gap:8px;color:var(--dim);font-size:13px;margin-left:8px}
.meter i{display:block;width:70px;height:5px;border-radius:3px;background:var(--line);overflow:hidden}
.meter i b{display:block;height:100%;background:var(--green);border-radius:3px}
main{display:grid;grid-template-columns:minmax(360px,1fr) 7px var(--side,46%);min-height:0}
main.noside{grid-template-columns:1fr}
main.noside #divider,main.noside #side{display:none}
#talk{display:flex;flex-direction:column;min-width:0;min-height:0}
#scroll{flex:1;overflow-y:auto;padding:22px 26px 8px}
#convo{max-width:820px;margin:0 auto;display:flex;flex-direction:column;gap:12px}
#divider{cursor:col-resize;background:linear-gradient(to right,transparent 3px,var(--line) 3px,var(--line) 4px,transparent 4px)}
#divider:hover,#divider.drag{background:linear-gradient(to right,transparent 2px,var(--blue) 2px,var(--blue) 5px,transparent 5px)}
/* start */
#start{max-width:760px;margin:6vh auto 0;text-align:center}
#start .star{width:44px;height:44px}
#start h1{font-size:26px;color:var(--strong);margin:10px 0 4px;font-weight:650}
#start p{color:var(--dim);margin:0 0 22px}
.starters{display:grid;grid-template-columns:1fr 1fr;gap:12px;text-align:left}
.starters button{padding:14px 16px;border-radius:12px;background:var(--panel);display:block;text-align:left}
.starters button:hover{border-color:var(--blue)}
.starters b{display:block;color:var(--strong);font-weight:600}
.starters span{color:var(--dim);font-size:13.5px}
.trial{margin-top:22px;font-size:13px;color:var(--dim)}
/* conversation */
.you{align-self:flex-end;max-width:80%;background:var(--raised);border:1px solid var(--line);border-radius:14px 14px 4px 14px;padding:9px 14px;white-space:pre-wrap;color:var(--strong)}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.you .chips{margin-top:6px}
.chip{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);border-radius:8px;padding:3px 8px;font-size:13px;background:var(--panel);max-width:100%}
.chip b{font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.chip span{color:var(--dim);white-space:nowrap}
.chip button{border:0;padding:0 2px;color:var(--dim);line-height:1}
.act{align-self:flex-start;max-width:100%}
.act>button{border:0;padding:2px 6px;margin-left:-6px;color:var(--dim);display:flex;align-items:center;gap:8px;text-align:left}
.act>button:hover{color:var(--text);background:none}
.act .dot{width:14px;height:14px;flex:none;border-radius:50%;border:2px solid var(--line);border-top-color:var(--blue);animation:spin .8s linear infinite}
.act.done .dot{animation:none;border:0;background:no-repeat center/14px url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Cpath d='M3 8.5l3.2 3L13 4.5' fill='none' stroke='%2384c98e' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E")}
.act.halt .dot{animation:none;border-color:var(--line)}
.act .more{font-size:12px;opacity:.7}
.act pre{margin:4px 0 2px 22px;padding:8px 12px;background:var(--panel);border-radius:8px;white-space:pre-wrap;color:var(--text);border:1px solid var(--line)}
@keyframes spin{to{transform:rotate(360deg)}}
.reply{position:relative;color:var(--text)}
.reply>:first-child{margin-top:0}.reply p{margin:8px 0}
.reply h3{font-size:18px;color:var(--strong);margin:14px 0 6px}.reply h4{font-size:15.5px;color:var(--blue);margin:14px 0 4px}
.reply strong{color:var(--strong)}
.reply code{background:var(--panel);border:1px solid var(--line);border-radius:5px;padding:0 5px}
.reply ol,.reply ul{margin:6px 0;padding-left:24px}.reply li{margin:4px 0}
.reply .caret{display:inline-block;width:8px;height:1.05em;vertical-align:-2px;background:var(--blue);border-radius:2px;animation:blink 1s steps(2) infinite}
@keyframes blink{50%{opacity:0}}
.tablewrap{margin:10px 0;border:1px solid var(--line);border-radius:10px;overflow:auto}
.reply table{border-collapse:collapse;width:100%;font-size:14px}
.reply th{text-align:left;background:var(--panel);color:var(--strong);font-weight:600}
.reply th,.reply td{padding:7px 12px;border-bottom:1px solid var(--line)}
.reply tr:last-child td{border-bottom:0}
.tools{display:flex;gap:6px;margin-top:2px}
.tools button,.linkish{border:0;padding:2px 6px;margin-left:-6px;font-size:13px;color:var(--dim)}
.tools button:hover,.linkish:hover{color:var(--blue);background:none}
.stopped{color:var(--dim);font-size:13px}
.card{border:1px solid var(--line);border-radius:12px;background:var(--panel);padding:14px 16px;max-width:100%}
.card.ask{border-color:var(--yellow);box-shadow:0 0 0 3px color-mix(in srgb,var(--yellow) 14%,transparent)}
.card.ask.answered{border-color:var(--line);box-shadow:none}
.card h5{margin:0 0 8px;font-size:15px;color:var(--strong);font-weight:600;overflow-wrap:anywhere}
.card h5 .file{color:var(--blue)}
.card h5 small{color:var(--dim);font-weight:400;font-size:13px;margin-left:6px}
.card ol{margin:4px 0 10px;padding-left:22px}
.card .buttons{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}
.card .chose{margin-top:10px;color:var(--dim);font-size:13.5px}
.card .chose b{color:var(--green)}
.card .safety{color:var(--dim);font-size:13.5px;margin-top:8px}
.changes{width:100%;border-collapse:collapse;font-size:13.5px;margin-top:4px}
.changes th{text-align:left;color:var(--dim);font-weight:500;padding:3px 10px 3px 0}
.changes td{padding:5px 10px 5px 0;border-top:1px solid var(--line);vertical-align:top}
.changes td:first-child{white-space:nowrap;color:var(--dim)}
.changes .was{color:var(--dim);text-decoration:line-through;text-decoration-color:color-mix(in srgb,var(--red) 70%,transparent)}
.changes .now{color:var(--strong);background:var(--mark);border-radius:4px;padding:1px 4px}
.card details{margin-top:8px}.card summary{cursor:pointer;color:var(--dim);font-size:13.5px}
.card details pre{margin:6px 0 0;padding:8px 12px;background:var(--ground);border-radius:8px;border:1px solid var(--line);overflow:auto}
.chart .row{display:grid;grid-template-columns:130px 1fr 48px;gap:10px;align-items:center;font-size:13.5px;margin:5px 0}
.chart .row span:first-child{color:var(--dim)}
.chart .bar{height:14px;border-radius:4px;background:var(--blue);width:0;transition:width .9s cubic-bezier(.2,.8,.2,1)}
.draft .head{display:grid;grid-template-columns:auto 1fr;gap:2px 12px;font-size:14px;padding-bottom:8px;border-bottom:1px solid var(--line);margin-bottom:8px}
.draft .head span{color:var(--dim)}.draft .body{white-space:pre-wrap}
.suggest{display:flex;flex-wrap:wrap;gap:8px}
.suggest button{border-radius:16px;font-size:13.5px;color:var(--blue);border-color:color-mix(in srgb,var(--blue) 45%,var(--line))}
.undone{color:var(--dim);font-size:13.5px;border-left:3px solid var(--yellow);padding-left:10px}
/* composer */
#dock{padding:0 26px 14px}
#dock>div{max-width:820px;margin:0 auto}
#status{display:none;align-items:center;gap:10px;padding:6px 4px;color:var(--dim);font-size:13.5px}
.busy #status{display:flex}
#status .star{width:15px;height:15px}
#status .label{color:var(--text)}
#status .track{flex:1;height:4px;background:var(--line);border-radius:2px;overflow:hidden;max-width:220px}
#status .track b{display:block;height:100%;background:var(--blue);width:0;transition:width .5s}
#stepsbtn{border:0;padding:2px 6px;color:var(--dim);font-size:13px}
#steps{display:none;margin:0 0 8px;padding:10px 14px;border:1px solid var(--line);border-radius:10px;background:var(--panel);font-size:14px}
#steps.open{display:block}
#steps div{padding:2px 0 2px 24px;position:relative;color:var(--dim)}
#steps div::before{content:"";position:absolute;left:4px;top:9px;width:8px;height:8px;border-radius:50%;border:1.5px solid var(--line)}
#steps .now{color:var(--strong)}#steps .now::before{border-color:var(--blue);background:var(--blue)}
#steps .done::before{border-color:var(--green);background:var(--green)}
#steps .skipped{text-decoration:line-through}
#box{border:1px solid var(--line);border-radius:14px;background:var(--panel);padding:8px 8px 8px 14px;display:flex;flex-direction:column;gap:6px}
#box:focus-within{border-color:var(--blue)}
#box .rowx{display:flex;align-items:flex-end;gap:8px}
#input{flex:1;resize:none;border:0;outline:0;background:none;color:var(--strong);font:inherit;max-height:180px;padding:5px 0}
#input::placeholder{color:var(--dim)}
#attach{border:0;padding:6px;color:var(--dim)}#attach svg{width:18px;height:18px;display:block;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round}
#go{min-width:74px}
#hint{color:var(--dim);font-size:12.5px;padding:5px 6px 0;display:flex;gap:16px;flex-wrap:wrap}
/* side */
#side{display:flex;flex-direction:column;min-width:0;min-height:0;background:var(--ground)}
.tabs{display:flex;gap:2px;padding:8px 12px 0;border-bottom:1px solid var(--line)}
.tabs button{border:0;border-radius:8px 8px 0 0;padding:6px 12px;color:var(--dim);border-bottom:2px solid transparent}
.tabs button[aria-selected=true]{color:var(--strong);border-bottom-color:var(--blue)}
.tabs .count{font-size:12px;color:var(--dim);margin-left:4px}
.pane{flex:1;min-height:0;overflow:auto;padding:14px;display:none}
.pane.on{display:block}
#p-preview.on{display:flex;flex-direction:column;padding:0}
.empty{color:var(--dim);text-align:center;margin:18vh auto 0;max-width:300px}
.docs{display:flex;gap:6px;padding:10px 12px 0;flex-wrap:wrap}
.docs button{font-size:13px;padding:3px 10px;border-radius:14px;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.docs button[aria-selected=true]{border-color:var(--blue);color:var(--strong)}
.docbar{display:flex;align-items:center;gap:10px;padding:8px 14px;font-size:13px;color:var(--dim)}
.docbar b{color:var(--strong);font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pill{background:var(--mark);color:var(--green);border:0;border-radius:10px;padding:1px 9px;font-size:12.5px;white-space:nowrap}
.grid{flex:1;min-height:0;overflow:auto;border-top:1px solid var(--line);border-bottom:1px solid var(--line);background:var(--raised)}
.grid table{border-collapse:separate;border-spacing:0;font-size:13px;table-layout:fixed}
.grid th,.grid td{border-right:1px solid var(--line);border-bottom:1px solid var(--line);padding:4px 8px;vertical-align:top;overflow-wrap:anywhere}
.grid th{position:sticky;top:0;background:var(--panel);color:var(--dim);font-weight:500;text-align:center;z-index:2}
.grid th.rn,.grid td.rn{position:sticky;left:0;background:var(--panel);color:var(--dim);text-align:center;width:34px;z-index:1}
.grid th.rn{z-index:3}
.grid tr.head td:not(.rn){font-weight:650;color:var(--strong);background:color-mix(in srgb,var(--blue) 12%,var(--raised))}
.grid td.changed{background:var(--mark);box-shadow:inset 0 0 0 1.5px var(--green);color:var(--strong)}
.grid td.flash{animation:flash 1.6s ease-out}
@keyframes flash{0%{background:color-mix(in srgb,var(--green) 60%,transparent)}100%{background:var(--mark)}}
.sheets{display:flex;gap:2px;padding:6px 12px;background:var(--panel)}
.sheets button{border:0;font-size:13px;padding:3px 12px;border-radius:6px;color:var(--dim)}
.sheets button[aria-selected=true]{background:var(--raised);color:var(--green);font-weight:600;box-shadow:inset 0 -2px 0 var(--green)}
.stage{flex:1;min-height:0;overflow:auto;padding:16px;background:var(--panel);border-top:1px solid var(--line)}
.slide{container-type:inline-size;aspect-ratio:16/9;background:#fff;color:#1c2330;border-radius:4px;box-shadow:var(--shadow);max-width:1000px;margin:0 auto;overflow:hidden;position:relative;font-family:"Segoe UI",system-ui,sans-serif}
.slide .top{background:#1f3a5f;color:#fff;padding:3.2cqw 4.5cqw 2.4cqw}
.slide .top h2{margin:0;font-size:4.2cqw;font-weight:650;line-height:1.1}
.slide .top div{font-size:1.9cqw;opacity:.8;margin-top:.6cqw}
.slide .body{display:grid;grid-template-columns:1.1fr 1fr;gap:3.5cqw;padding:3cqw 4.5cqw}
.slide .state{display:inline-block;background:#f4c542;color:#3b2f00;font-weight:700;font-size:1.9cqw;border-radius:.6cqw;padding:.3cqw 1.3cqw}
.slide .line{font-size:2.5cqw;font-weight:600;margin:1.4cqw 0 1.6cqw;line-height:1.25}
.slide ul{margin:0;padding-left:2.6cqw;font-size:2.05cqw;line-height:1.4}
.slide li{margin:.9cqw 0}
.slide .dates{font-size:1.95cqw;border-left:.35cqw solid #c9d3e0;padding-left:2.2cqw}
.slide .dates div{position:relative;margin:0 0 1.75cqw;display:grid;grid-template-columns:8cqw 1fr}
.slide .dates div::before{content:"";position:absolute;left:-3.25cqw;top:.55cqw;width:1.6cqw;height:1.6cqw;border-radius:50%;background:#9fb0c6;border:.3cqw solid #fff}
.slide .dates .risk::before{background:#d64545}.slide .dates .due::before{background:#f4c542}
.slide .dates b{font-weight:650}.slide .dates .risk{color:#b42323;font-weight:600}
.slide .foot{position:absolute;left:4.5cqw;bottom:1.8cqw;font-size:1.4cqw;color:#7a8597}
.notfile{text-align:center;color:var(--dim);font-size:13px;margin-top:10px}
.note{margin-bottom:16px}.note h6{margin:0 0 2px;font-size:14px;color:var(--blue)}.note div{white-space:pre-wrap}
.filerow{display:grid;grid-template-columns:76px 1fr;gap:8px;padding:4px 0;font-size:14px;border-bottom:1px solid color-mix(in srgb,var(--line) 50%,transparent)}
.filerow span{color:var(--dim)}.filerow .changed,.filerow .made{color:var(--yellow)}.filerow .given{color:var(--cyan)}
.todo label{display:flex;gap:10px;padding:5px 0;cursor:pointer}.todo input{accent-color:var(--green);width:16px;height:16px;margin-top:3px}
.todo input:checked+span{text-decoration:line-through;color:var(--dim)}
/* connections */
.views{display:flex;gap:2px;background:var(--ground);border:1px solid var(--line);border-radius:9px;padding:2px;margin-right:8px}
header .views button{padding:3px 12px;border-radius:7px;color:var(--dim)}
header .views button[aria-selected=true]{background:var(--raised);color:var(--strong);font-weight:600}
.views .count{background:var(--red);color:var(--ground);border-radius:9px;padding:0 6px;font-size:12px;font-weight:700}
.views .count:empty{display:none}
#dots{display:grid;grid-template-columns:200px minmax(0,1fr) 390px;min-height:0}
#dots[hidden],main[hidden]{display:none}
#d-left{padding:14px;border-right:1px solid var(--line);overflow:auto;font-size:14px}
#d-search{width:100%;font:inherit;color:var(--strong);background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:6px 10px}
#d-count{color:var(--dim);font-size:12.5px;margin:4px 2px 14px}
#d-left h6,#d-panel h6{margin:14px 0 6px;font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:var(--dim);font-weight:600}
.legend button{display:flex;align-items:center;gap:8px;width:100%;text-align:left;border:0;padding:4px 6px;border-radius:6px}
.legend button[aria-pressed=false]{opacity:.45}
.legend i{width:11px;height:11px;border-radius:3px;flex:none;background:var(--c)}
#d-projects span:last-child{margin-left:auto;color:var(--dim);font-size:12.5px}
.legend .ln{width:18px;height:0;border-top:2.5px solid var(--c);border-radius:0;background:none}
.legend .ln.dash{border-top-style:dashed}
#d-left label{display:flex;gap:8px;align-items:flex-start;margin-top:10px;cursor:pointer}
#d-left .how{color:var(--dim);font-size:12.5px;margin-top:6px}
#d-mid{position:relative;min-width:0;min-height:0;padding:12px;overflow:hidden}
#d-grid{position:relative;width:100%;height:100%}
#d-grid svg{position:absolute;inset:0;width:100%;height:100%;pointer-events:none;z-index:3;overflow:visible}
#d-grid path{fill:none;stroke:var(--c);stroke-width:2;stroke-linecap:round;opacity:.42;transition:opacity .2s}
#d-grid circle{fill:var(--c);opacity:.7}
#d-grid .shared{stroke-dasharray:5 5;stroke-width:1.6}
#d-grid.focus path,#d-grid.focus circle{opacity:0}
#d-grid.focus path.on{opacity:1;stroke-width:3}
#d-grid.focus circle.on{opacity:1}
.cell{position:absolute;border:1px solid color-mix(in srgb,var(--c) 45%,var(--line));border-left:4px solid var(--c);border-radius:8px;padding:6px 8px;overflow:hidden;cursor:pointer;
 background:color-mix(in srgb,var(--c) 13%,var(--panel));transition:left .9s cubic-bezier(.2,.8,.2,1),top .9s cubic-bezier(.2,.8,.2,1),transform .9s,opacity .25s;font-size:12.5px;line-height:1.35;text-align:left;color:var(--text);z-index:1}
.cell:hover{z-index:2;border-color:var(--c);background:color-mix(in srgb,var(--c) 22%,var(--panel))}
.cell .k{font-size:10.5px;letter-spacing:.05em;text-transform:uppercase;color:var(--dim);display:flex;justify-content:space-between;gap:4px;white-space:nowrap}
.cell b{display:block;color:var(--strong);font-weight:600;font-size:13px;line-height:1.25;margin:2px 0}
.cell .flag{color:var(--ground);background:var(--red);border-radius:8px;padding:0 5px;font-weight:700;letter-spacing:0}
.cell .flag.soft{background:var(--yellow)}
.cell.cloud{transform:scale(.3)}
.cell.dim{opacity:.3}
.cell.sel{outline:2.5px solid var(--strong);outline-offset:1px;z-index:2}
.cell.ring{box-shadow:0 0 0 2px var(--c)}
#d-panel{border-left:1px solid var(--line);overflow:auto;padding:14px 16px}
#d-panel h4{margin:0 0 2px;font-size:16px;color:var(--strong)}
#d-panel .sub{color:var(--dim);font-size:13px;margin-bottom:10px}
.find{border:1px solid var(--line);border-left:4px solid var(--c);border-radius:10px;background:var(--panel);padding:10px 12px;margin-bottom:10px;cursor:pointer}
.find:hover,.find.on{border-color:var(--c)}
.find .tag{font-size:11px;letter-spacing:.06em;text-transform:uppercase;font-weight:700;color:var(--c)}
.find .tag span{color:var(--dim);font-weight:500;margin-left:6px}
.find h5{margin:2px 0 4px;font-size:14.5px;color:var(--strong);font-weight:600;line-height:1.3}
.find p{margin:0 0 6px;font-size:13.5px}
.find .chips{margin:6px 0}
.find .chip{cursor:pointer;border-left:3px solid var(--c);font-size:12.5px}
.find .task{border-top:1px dashed var(--line);margin-top:8px;padding-top:8px;font-size:13.5px}
.find .task i{display:block;font-style:normal;font-size:11px;letter-spacing:.06em;text-transform:uppercase;color:var(--dim);font-weight:600}
.find .task .buttons{display:flex;gap:8px;margin-top:8px;flex-wrap:wrap}
.find .task button{font-size:13px;padding:3px 10px}
.find .added{color:var(--green);font-size:13px;margin-top:6px}
.facts{display:grid;grid-template-columns:76px 1fr;gap:4px 10px;font-size:13.5px;margin:10px 0}
.facts>span{color:var(--dim)}
.near button{display:flex;justify-content:space-between;gap:10px;width:100%;text-align:left;border:0;border-left:3px solid var(--c);border-radius:4px;padding:4px 8px;margin:3px 0;font-size:13.5px}
.near span{color:var(--dim);white-space:nowrap}
@media (max-width:1100px){#dots{grid-template-columns:minmax(0,1fr) 340px}#d-left{display:none}}
/* overlays */
#drop{position:fixed;inset:0;display:none;align-items:center;justify-content:center;background:color-mix(in srgb,var(--ground) 82%,transparent);z-index:20;pointer-events:none}
#drop.on{display:flex}
#drop div{border:2px dashed var(--blue);border-radius:18px;padding:40px 60px;font-size:20px;color:var(--strong);background:var(--panel)}
.pop{position:fixed;top:50px;right:14px;width:340px;background:var(--raised);border:1px solid var(--line);border-radius:12px;box-shadow:var(--shadow);padding:14px 16px;z-index:15;display:none;white-space:normal}
.pop.on{display:block}.pop h5{margin:0 0 8px;color:var(--strong);font-size:15px}
.pop p{margin:6px 0;font-size:14px}.pop .item{display:block;width:100%;text-align:left;border:0;padding:7px 8px;border-radius:8px}
.pop .item small{display:block;color:var(--dim)}.pop kbd{font:inherit;border:1px solid var(--line);border-radius:4px;padding:0 5px;background:var(--panel)}
#toast{position:fixed;left:50%;bottom:96px;transform:translateX(-50%);background:var(--raised);border:1px solid var(--line);border-radius:10px;padding:8px 16px;box-shadow:var(--shadow);opacity:0;transition:opacity .25s;pointer-events:none;z-index:30}
#toast.on{opacity:1}
#lost{position:fixed;inset:0;display:none;align-items:center;justify-content:center;background:color-mix(in srgb,var(--ground) 88%,transparent);z-index:40}
#lost.on{display:flex}#lost div{max-width:420px;text-align:center;background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:26px 30px}
#lost h5{font-size:18px;color:var(--strong);margin:0 0 6px}
@media (max-width:900px){main{grid-template-columns:1fr}#divider,#side{display:none}.project,.meter span{display:none}}
</style></head>
<body><div id="app">
<header>
 <div class="brand"><svg class="star" viewBox="0 0 24 24"><path d="M12 1c1 6 4 9 11 11-7 2-10 5-11 11-1-6-4-9-11-11 7-2 10-5 11-11z"/></svg>Eustace</div>
 <div class="views"><button id="v-talk" aria-selected="true">Conversation</button><button id="v-dots" aria-selected="false">Connections <span class="count" id="c-dots"></span></button></div>
 <div class="project" id="project"></div>
 <div class="gap"></div>
 <button id="b-new" title="Start a new conversation"><svg viewBox="0 0 16 16"><path d="M8 3v10M3 8h10"/></svg>New</button>
 <button id="b-earlier" title="Go back to an earlier conversation"><svg viewBox="0 0 16 16"><path d="M8 4.5V8l2.5 1.5"/><circle cx="8" cy="8" r="5.5"/></svg>Earlier</button>
 <button id="b-undo" title="Take back the last change Eustace made to a file"><svg viewBox="0 0 16 16"><path d="M5.5 3L2.5 6l3 3"/><path d="M3 6h6.5a3.5 3.5 0 010 7H6"/></svg>Undo</button>
 <button id="b-side" title="Show or hide the panel on the right"><svg viewBox="0 0 16 16"><rect x="2" y="3" width="12" height="10" rx="1.5"/><path d="M10 3v10"/></svg>Panel</button>
 <button id="b-theme" title="Light or dark"><svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="3"/><path d="M8 1.5v1.5M8 13v1.5M1.5 8H3M13 8h1.5M3.4 3.4l1 1M11.6 11.6l1 1M3.4 12.6l1-1M11.6 4.4l1-1"/></svg></button>
 <button id="b-help" title="What Eustace can do"><svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="6"/><path d="M6.3 6.3a1.8 1.8 0 113 1.4c-.7.5-1.3.9-1.3 1.8M8 11.6v.1"/></svg>Help</button>
 <div class="meter" title="Model credits left today"><span id="tokens"></span><i><b id="credits"></b></i><span id="creditsn"></span></div>
</header>
<main id="main">
 <section id="talk">
  <div id="scroll"><div id="convo"></div></div>
  <div id="dock"><div>
   <div id="steps"></div>
   <div id="status"><svg class="star" viewBox="0 0 24 24"><path d="M12 1c1 6 4 9 11 11-7 2-10 5-11 11-1-6-4-9-11-11 7-2 10-5 11-11z"/></svg>
     <span class="label" id="label" role="status" aria-live="polite"></span><span class="track"><b id="track"></b></span>
     <button id="stepsbtn"></button></div>
   <div id="box">
    <div class="chips" id="chips"></div>
    <div class="rowx">
     <button id="attach" title="Add a file" aria-label="Add a file"><svg viewBox="0 0 18 18"><path d="M13.5 8.2l-5 5a3 3 0 01-4.2-4.2l5.6-5.6a2 2 0 012.8 2.8l-5.5 5.5a1 1 0 01-1.4-1.4l4.9-4.9"/></svg></button>
     <textarea id="input" rows="1" placeholder="Ask Eustace, or drop a file here" aria-label="Message to Eustace"></textarea>
     <button id="go" class="main">Send</button>
    </div>
   </div>
   <div id="hint"><span><b>Enter</b> sends</span><span><b>Shift+Enter</b> new line</span><span>Drop or paste a file to hand it over</span></div>
   <input type="file" id="pick" multiple hidden>
  </div></div>
 </section>
 <div id="divider" title="Drag to resize. Double click to put it back."></div>
 <aside id="side">
  <div class="tabs" role="tablist">
   <button role="tab" data-tab="preview">Preview</button><button role="tab" data-tab="notes">Notes<span class="count" id="c-notes"></span></button>
   <button role="tab" data-tab="files">Files<span class="count" id="c-files"></span></button><button role="tab" data-tab="todo">Your list<span class="count" id="c-todo"></span></button>
  </div>
  <div class="pane" id="p-preview"></div><div class="pane" id="p-notes"></div><div class="pane" id="p-files"></div><div class="pane todo" id="p-todo"></div>
 </aside>
</main>
<section id="dots" hidden>
 <div id="d-left">
  <input id="d-search" type="search" placeholder="Search the items" aria-label="Search the items">
  <div id="d-count"></div>
  <h6>Projects</h6><div class="legend" id="d-projects"></div>
  <h6>Lines</h6><div class="legend" id="d-lines"></div>
  <label><input type="checkbox" id="d-shared"><span>Also draw shared people and places</span></label>
  <h6>How the map is made</h6>
  <div class="how">Every email, document, note and tracker row is one cell. Items that are about similar things sit near each other, whichever project they belong to. The lines are a different thing: they join items whose facts collide or go together, however far apart they sit.</div>
  <div class="how"><button id="d-replay">Play the sorting again</button></div>
 </div>
 <div id="d-mid"><div id="d-grid"></div></div>
 <aside id="d-panel"></aside>
</section>
</div>
<div id="drop"><div>Drop to hand this to Eustace</div></div>
<div class="pop" id="pop-earlier"><h5>Earlier conversations</h5>
 <button class="item" data-now>Bldg 1220 cabling upgrade<small>Today. This one</small></button>
 <button class="item" data-other>Award package, first draft<small>Yesterday. Not part of this trial</small></button>
 <button class="item" data-other>Unread email, Monday morning<small>Monday. Not part of this trial</small></button></div>
<div class="pop" id="pop-help"><h5>What you can do here</h5>
 <p>Ask in plain words. Eustace reads your files and mail, and <b>asks before it changes anything</b>.</p>
 <p><b>Hand it a file:</b> drag it onto the window, paste it, or use the paperclip.</p>
 <p><b>Undo</b> takes back the last change to a file. <b>New</b> starts over. <b>Earlier</b> brings back a past conversation.</p>
 <p>Click a grey line such as "Read 5 emails" to see what Eustace did.</p>
 <p><kbd>Enter</kbd> send &nbsp; <kbd>Shift</kbd>+<kbd>Enter</kbd> new line &nbsp; <kbd>Esc</kbd> stop</p></div>
<div id="toast" role="status"></div>
<div id="lost"><div><h5>Eustace has closed</h5><p>The program behind this window is no longer running. Close this window and start Eustace again.</p></div></div>
<script nonce="__NONCE__">
"use strict";
const BASE = location.pathname.replace(/[^/]*$/, "");
const $ = (s, r) => (r || document).querySelector(s);
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
const esc = s => String(s).replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
const post = (name, body) => fetch(BASE + "api/" + name, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body || {})}).then(r => r.json()).catch(() => ({}));
const convo = $("#convo"), scroller = $("#scroll"), input = $("#input"), root = document.documentElement;

// ---- theme: the system's choice until the button is pressed
const systemDark = matchMedia("(prefers-color-scheme: dark)");
let themeChoice = null;
const applyTheme = () => root.dataset.theme = themeChoice || (systemDark.matches ? "dark" : "light");
systemDark.addEventListener("change", applyTheme); applyTheme();
$("#b-theme").onclick = () => { themeChoice = root.dataset.theme === "dark" ? "light" : "dark"; applyTheme(); };

// ---- Markdown, the small part of it replies use
function inline(s) {
  return esc(s).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>").replace(/(^|[\s(])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>");
}
function markdown(src) {
  const lines = src.split("\n"), out = []; let i = 0;
  const cells = l => l.trim().replace(/^\||\|$/g, "").split("|").map(c => c.trim());
  while (i < lines.length) {
    const line = lines[i]; let m;
    if (!line.trim()) { i++; continue; }
    if ((m = /^(#{1,4})\s+(.*)/.exec(line))) { out.push(`<h${m[1].length < 3 ? 3 : 4}>${inline(m[2])}</h${m[1].length < 3 ? 3 : 4}>`); i++; continue; }
    if (/^\s*\|/.test(line)) {
      const rows = []; while (i < lines.length && /^\s*\|/.test(lines[i])) rows.push(lines[i++]);
      const body = rows.slice(1).filter(r => !/^[\s|:-]+$/.test(r));
      out.push(`<div class="tablewrap"><table><thead><tr>${cells(rows[0]).map(c => `<th>${inline(c)}</th>`).join("")}</tr></thead><tbody>` +
        body.map(r => `<tr>${cells(r).map(c => `<td>${inline(c)}</td>`).join("")}</tr>`).join("") + "</tbody></table></div>");
      continue;
    }
    const list = /^\s*(\d+\.|[-*])\s+/;
    if ((m = list.exec(line))) {
      const tag = /\d/.test(m[1]) ? "ol" : "ul", items = [];
      while (i < lines.length && lines[i].trim() && (list.test(lines[i]) || /^\s+/.test(lines[i]))) {
        if (list.test(lines[i])) items.push(lines[i].replace(list, "")); else items[items.length - 1] += " " + lines[i].trim();
        i++;
      }
      out.push(`<${tag}>${items.map(t => `<li>${inline(t)}</li>`).join("")}</${tag}>`); continue;
    }
    const para = []; while (i < lines.length && lines[i].trim() && !/^(#{1,4}\s|\s*\||\s*(\d+\.|[-*])\s)/.test(lines[i])) para.push(lines[i++].trim());
    out.push(`<p>${inline(para.join(" "))}</p>`);
  }
  return out.join("");
}

// ---- small helpers
let toastTimer;
function toast(text) { const t = $("#toast"); t.textContent = text; t.classList.add("on"); clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove("on"), 2600); }
async function copy(text, html) {
  try {
    if (html && window.ClipboardItem) await navigator.clipboard.write([new ClipboardItem({"text/plain": new Blob([text], {type: "text/plain"}), "text/html": new Blob([html], {type: "text/html"})})]);
    else await navigator.clipboard.writeText(text);
    return true;
  } catch (e) {
    const t = el("textarea"); t.value = text; t.style.position = "fixed"; t.style.opacity = "0"; document.body.append(t); t.select();
    let ok = false; try { ok = document.execCommand("copy"); } catch (e2) { /* refused */ } t.remove(); return ok;
  }
}
const copied = ok => toast(ok ? "Copied" : "This PC did not allow copying. Select the text and press Ctrl+C.");
let pinned = true;
scroller.addEventListener("scroll", () => { pinned = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 60; });
function add(node) { convo.append(node); settle(); return node; }
function settle() { if (pinned) scroller.scrollTop = scroller.scrollHeight; }
const linkButton = (text, fn) => { const b = el("button", "linkish", text); b.onclick = fn; return b; };

// ---- state drawn from events
const state = {busy: false, waiting: false, replies: {}, acts: {}, cards: {}, docs: [], doc: null, sheet: {}, files: [], steps: []};
function showStart(e) {
  const s = el("div"); s.id = "start";
  s.innerHTML = `<svg class="star" viewBox="0 0 24 24"><path d="M12 1c1 6 4 9 11 11-7 2-10 5-11 11-1-6-4-9-11-11 7-2 10-5 11-11z"/></svg><h1>What do you need done?</h1><p>Type below, or pick one to start from.</p><div class="starters"></div><div class="trial">This is a trial. It plays a recorded conversation about a made-up project. No model is asked and no file is changed.</div>`;
  for (const item of e.starters) {
    const b = el("button"); b.append(el("b", "", item.title), el("span", "", item.hint));
    b.onclick = () => { input.value = item.text; grow(); input.focus(); };
    $(".starters", s).append(b);
  }
  convo.append(s);
}
function setBusy(on, label, waiting) {
  state.busy = on; state.waiting = !!waiting;
  document.body.classList.toggle("busy", on);
  if (label) $("#label").textContent = label;
  const go = $("#go"); go.textContent = on ? "Stop" : "Send"; go.classList.toggle("main", !on);
  input.placeholder = on ? (waiting ? "Answer with the buttons above" : "Eustace is working. Stop it to say something else") : "Ask Eustace, or drop a file here";
}
function drawSteps() {
  const box = $("#steps"); box.textContent = "";
  let done = 0, now = 0;
  state.steps.forEach((s, i) => { box.append(el("div", s.state, s.text)); if (s.state === "done" || s.state === "skipped") done++; if (s.state === "now") now = i + 1; });
  $("#track").style.width = state.steps.length ? (100 * done / state.steps.length) + "%" : "0";
  $("#stepsbtn").textContent = state.steps.length ? (now ? `step ${now} of ${state.steps.length}` : "all steps") : "";
}
$("#stepsbtn").onclick = () => $("#steps").classList.toggle("open");

const on = {
  reset() { convo.textContent = ""; Object.assign(state, {replies: {}, acts: {}, cards: {}, docs: [], doc: null, sheet: {}, files: [], steps: []});
    $("#p-notes").textContent = ""; $("#c-notes").textContent = ""; drawSteps(); $("#steps").classList.remove("open"); drawPreview(); drawFiles(); setBusy(false); $("#tokens").textContent = ""; dots.added = {}; if (dots.data) drawDotPanel(); },
  hello(e) {
    $("#project").innerHTML = `<b>${esc(e.project)}</b> &nbsp;·&nbsp; ${esc(e.folder)} &nbsp;·&nbsp; ${esc(e.model)}`;
    $("#credits").style.width = e.credits + "%"; $("#creditsn").textContent = e.credits + "% credits";
    const list = $("#p-todo"); list.textContent = "";
    e.todo.forEach(t => { const l = el("label"), c = el("input"); c.type = "checkbox"; c.onchange = countTodo; l.append(c, el("span", "", t)); list.append(l); });
    countTodo(); showStart(e); drawPreview(); drawFiles();
    if (!$("#p-notes").children.length) $("#p-notes").append(el("div", "empty", "What Eustace wants to keep in mind while it works shows here."));
  },
  user(e) {
    const s = $("#start"); if (s) s.remove(); for (const x of convo.querySelectorAll(".suggest")) x.remove();
    const b = el("div", "you", e.text);
    if (e.files.length) { const c = el("div", "chips"); e.files.forEach(f => c.append(chip(f))); b.append(c); }
    pinned = true; add(b); setBusy(true, "Starting");
  },
  busy(e) { setBusy(true, e.label, e.waiting); },
  idle() { setBusy(false); },
  stopped() { add(el("div", "stopped", "Stopped. Nothing else was done.")); },
  steps(e) { state.steps = e.items; drawSteps(); },
  act(e) {
    const box = el("div", "act"), b = el("button"), pre = el("pre", "mono", e.detail); pre.hidden = true;
    b.append(el("span", "dot"), el("span", "", e.text), el("span", "more", "details"));
    b.setAttribute("aria-expanded", "false");
    b.onclick = () => { pre.hidden = !pre.hidden; b.setAttribute("aria-expanded", String(!pre.hidden)); };
    box.append(b, pre); state.acts[e.n] = box; add(box);
  },
  act_done(e) { const a = state.acts[e.n]; if (a) a.classList.add(e.stopped ? "halt" : "done"); },
  reply(e) { state.replies[e.n] = {text: "", node: add(el("div", "reply"))}; },
  delta(e) { const r = state.replies[e.n]; if (!r) return; r.text += e.text; r.node.innerHTML = markdown(r.text) + '<span class="caret"></span>'; settle(); },
  reply_end(e) {
    const r = state.replies[e.n]; if (!r) return;
    r.node.innerHTML = markdown(r.text);
    for (const wrap of r.node.querySelectorAll(".tablewrap")) {
      const table = $("table", wrap), bar = el("div", "tools");
      bar.append(linkButton("Copy table (pastes into Excel)", async () => {
        const tsv = [...table.rows].map(row => [...row.cells].map(c => c.textContent).join("\t")).join("\n");
        copied(await copy(tsv, table.outerHTML));
      }));
      wrap.after(bar);
    }
    if (r.text.length > 200) { const bar = el("div", "tools"); bar.append(linkButton("Copy reply", async () => copied(await copy(r.node.innerText.replace(/\nCopy table \(pastes into Excel\)/g, ""))))); r.node.append(bar); }
    settle();
  },
  card(e) {
    const c = el("div", "card ask"), h = el("h5", "", e.title + " ");
    if (e.file) { h.append(el("span", "file", e.file)); if (e.where) h.append(el("small", "", e.where)); }
    c.append(h);
    if (e.kind === "plan") { const ol = el("ol"); e.steps.forEach(s => ol.append(el("li", "", s))); c.append(ol); }
    if (e.kind === "approval") {
      if (e.changes.length) {
        const t = el("table", "changes"); t.innerHTML = "<thead><tr><th>Cell</th><th>Now</th><th>Will be</th></tr></thead>";
        const body = el("tbody");
        e.changes.forEach(([cell, was, now]) => { const tr = el("tr"); const a = el("td", "", cell), b = el("td"), d = el("td"); b.append(el("span", "was", was)); d.append(el("span", "now", now)); tr.append(a, b, d); body.append(tr); });
        t.append(body); c.append(t);
      }
      c.append(el("div", "safety", e.safety));
      const d = el("details"); d.append(el("summary", "", "Show details"), el("pre", "mono", e.detail)); c.append(d);
    }
    const buttons = el("div", "buttons");
    e.options.forEach(([choice, label, cls]) => { const b = el("button", cls, label); b.onclick = () => { for (const x of buttons.children) x.disabled = true; post("answer", {card: e.n, choice}); }; buttons.append(b); });
    c.append(buttons); state.cards[e.n] = {node: c, buttons}; pinned = true; add(c);
  },
  card_done(e) {
    const c = state.cards[e.n]; if (!c) return;
    c.node.classList.add("answered"); c.buttons.remove();
    const line = el("div", "chose", "You chose: "); line.append(el("b", "", e.label)); c.node.append(line);
  },
  chart(e) {
    const c = el("div", "card chart"); c.append(el("h5", "", e.title));
    const top = Math.max(...e.rows.map(r => r[1])) || 1, bars = [];
    e.rows.forEach(([label, value]) => { const row = el("div", "row"), cell = el("span"), bar = el("div", "bar"); cell.append(bar); bars.push([bar, value]); row.append(el("span", "", label), cell, el("span", "", value + e.unit)); c.append(row); });
    add(c); requestAnimationFrame(() => requestAnimationFrame(() => bars.forEach(([bar, v]) => bar.style.width = (100 * v / top) + "%")));
  },
  draft(e) {
    const c = el("div", "card draft"), head = el("div", "head");
    head.append(el("span", "", "To"), el("b", "", e.to), el("span", "", "Subject"), el("b", "", e.subject));
    const buttons = el("div", "buttons"), b = el("button", "main", "Copy the draft");
    b.onclick = async () => copied(await copy(e.body)); buttons.append(b);
    c.append(head, el("div", "body", e.body), buttons); add(c);
  },
  suggest(e) {
    const s = el("div", "suggest");
    e.items.forEach(t => { const b = el("button", "", t); b.onclick = () => send(t); s.append(b); });
    add(s);
  },
  undone(e) { add(el("div", "undone", e.text)); },
  toast(e) { toast(e.text); },
  meter(e) { $("#tokens").textContent = (e.tokens / 1000).toFixed(1) + "k tokens"; },
  note(e) {
    const pane = $("#p-notes"); const empty = $(".empty", pane); if (empty) empty.remove();
    const n = el("div", "note"); n.append(el("h6", "", e.title), el("div", "mono", e.body)); pane.append(n);
    $("#c-notes").textContent = pane.children.length;
  },
  files(e) { state.files = e.items; drawFiles(); },
  preview(e) {
    const at = state.docs.findIndex(d => d.file === e.doc.file);
    const before = at >= 0 ? state.docs[at] : null;
    if (at >= 0) state.docs[at] = e.doc; else state.docs.push(e.doc);
    if (e.show || !state.doc) { state.doc = e.doc.file; showTab("preview"); }
    drawPreview(before);
  },
};

// ---- the side panel
function showTab(name) {
  for (const b of document.querySelectorAll(".tabs button")) b.setAttribute("aria-selected", String(b.dataset.tab === name));
  for (const p of document.querySelectorAll(".pane")) p.classList.toggle("on", p.id === "p-" + name);
}
for (const b of document.querySelectorAll(".tabs button")) b.onclick = () => showTab(b.dataset.tab);
function countTodo() { const left = document.querySelectorAll("#p-todo input:not(:checked)").length; $("#c-todo").textContent = left || ""; }
function drawFiles() {
  const pane = $("#p-files"); pane.textContent = ""; $("#c-files").textContent = state.files.length || "";
  if (!state.files.length) return pane.append(el("div", "empty", "Every file Eustace reads or changes is listed here."));
  state.files.forEach(([how, name]) => { const r = el("div", "filerow"); r.append(el("span", how, how), el("b", "", name)); r.lastChild.style.fontWeight = how === "read" ? "400" : "600"; pane.append(r); });
}
const colName = n => String.fromCharCode(65 + n);
function drawPreview(before) {
  const pane = $("#p-preview"); pane.textContent = "";
  const doc = state.docs.find(d => d.file === state.doc);
  if (!doc) return pane.append(el("div", "empty", "When Eustace opens or changes a spreadsheet or a slide, it shows here as it goes."));
  if (state.docs.length > 1) {
    const bar = el("div", "docs");
    state.docs.forEach(d => { const b = el("button", "", d.file); b.setAttribute("aria-selected", String(d.file === doc.file)); b.onclick = () => { state.doc = d.file; drawPreview(); }; bar.append(b); });
    pane.append(bar);
  }
  const head = el("div", "docbar"); head.append(el("b", "", doc.file)); pane.append(head);
  if (doc.kind === "workbook") {
    let name = state.sheet[doc.file];
    const changedSheet = Object.keys(doc.changed).find(k => Object.keys(doc.changed[k]).length);
    if (before && changedSheet) name = changedSheet;
    const sheet = doc.sheets.find(s => s.name === name) || doc.sheets[0];
    state.sheet[doc.file] = sheet.name;
    const changed = doc.changed[sheet.name] || {}, count = Object.keys(changed).length;
    const wasChanged = before && before.changed ? (before.changed[sheet.name] || {}) : null;
    const grid = el("div", "grid"), table = el("table"), cols = sheet.rows[0].length;
    const group = el("colgroup"); group.append(el("col")); sheet.widths.forEach(w => { const c = el("col"); c.style.width = (w * 0.62 + 1.4) + "em"; group.append(c); }); table.append(group);
    table.style.width = "calc(34px + " + sheet.widths.reduce((a, w) => a + w * 0.62 + 1.4, 0) + "em)";
    const top = el("tr"); top.append(el("th", "rn")); for (let c = 0; c < cols; c++) top.append(el("th", "", colName(c)));
    const thead = el("thead"); thead.append(top); table.append(thead);
    const body = el("tbody"); let first = null;
    sheet.rows.forEach((row, r) => {
      const tr = el("tr", r === 0 ? "head" : ""); tr.append(el("td", "rn", r + 1));
      row.forEach((value, c) => {
        const ref = colName(c) + (r + 1), td = el("td", "", value);
        if (ref in changed) { td.classList.add("changed"); td.title = "Was: " + changed[ref]; if (wasChanged && !(ref in wasChanged)) td.classList.add("flash"); first = first || td; }
        tr.append(td);
      });
      body.append(tr);
    });
    table.append(body); grid.append(table);
    if (count) { const pill = el("button", "pill", count + (count === 1 ? " change" : " changes")); pill.title = "Go to the first change"; pill.onclick = () => first.scrollIntoView({block: "center", inline: "center", behavior: "smooth"}); head.append(pill); }
    head.append(el("span", "", count ? "Hover a green cell to see what it said before" : "Read only. This is a picture of the file, not the file"));
    const tabs = el("div", "sheets");
    doc.sheets.forEach(s => { const b = el("button", "", s.name); b.setAttribute("aria-selected", String(s.name === sheet.name)); b.onclick = () => { state.sheet[doc.file] = s.name; drawPreview(); }; tabs.append(b); });
    pane.append(grid, tabs);
    if (first && before) requestAnimationFrame(() => first.scrollIntoView({block: "center", inline: "center"}));
  } else if (doc.kind === "slide") {
    head.append(el("span", "", "Slide 1 of 1"));
    const stage = el("div", "stage"), s = el("div", "slide");
    s.innerHTML = `<div class="top"><h2>${esc(doc.title)}</h2><div>${esc(doc.subtitle)}</div></div><div class="body"><div><span class="state">${esc(doc.state)}</span><div class="line">${esc(doc.line)}</div><ul>${doc.bullets.map(b => `<li>${esc(b)}</li>`).join("")}</ul></div><div class="dates">${doc.dates.map(d => `<div class="${esc(d[2])}"><b>${esc(d[0])}</b><span>${esc(d[1])}</span></div>`).join("")}</div></div><div class="foot">Made-up project for the trial</div>`;
    stage.append(s); if (!doc.written) stage.append(el("div", "notfile", "Not saved: you chose not to allow the file."));
    pane.append(stage);
  }
}

// ---- sending, files, keys
const pending = [];
function chip(f, removable) {
  const c = el("span", "chip"); c.append(el("b", "", f.name), el("span", "", f.size));
  if (removable) { const x = el("button", "", "\u00d7"); x.title = "Remove"; x.onclick = () => { pending.splice(pending.indexOf(f), 1); c.remove(); }; c.append(x); }
  c.title = f.what || ""; return c;
}
async function take(files) {
  for (const file of files) {
    if (file.size > 30 * 1024 * 1024) { toast(file.name + " is larger than this trial takes (30 MB)."); continue; }
    try {
      const r = await fetch(BASE + "api/upload", {method: "POST", headers: {"X-File-Name": encodeURIComponent(file.name || "pasted file")}, body: file});
      const f = await r.json(); if (f.error) { toast(f.error); continue; }
      pending.push(f); $("#chips").append(chip(f, true));
    } catch (e) { toast("That could not be read. If it is a folder, drop the files inside it instead."); }
  }
  input.focus();
}
function send(text) {
  if (state.busy) return;
  text = (text == null ? input.value : text).trim();
  if (!text && !pending.length) return;
  post("send", {text, files: pending.map(f => f.id)});
  input.value = ""; pending.length = 0; $("#chips").textContent = ""; grow();
}
function grow() { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 180) + "px"; }
input.addEventListener("input", grow);
input.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); } });
input.addEventListener("paste", e => { const files = [...(e.clipboardData ? e.clipboardData.files : [])]; if (files.length) { e.preventDefault(); take(files); } });
$("#go").onclick = () => state.busy ? post("stop") : send();
$("#attach").onclick = () => $("#pick").click();
$("#pick").onchange = e => { take([...e.target.files]); e.target.value = ""; };
document.addEventListener("keydown", e => { if (e.key === "Escape") { if (document.querySelector(".pop.on")) closePops(); else if (state.busy) post("stop"); } });
let depth = 0;
const hasFiles = e => e.dataTransfer && [...e.dataTransfer.types].includes("Files");
addEventListener("dragenter", e => { if (hasFiles(e)) { e.preventDefault(); depth++; $("#drop").classList.add("on"); } });
addEventListener("dragover", e => { if (hasFiles(e)) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; } });
addEventListener("dragleave", e => { if (hasFiles(e) && --depth <= 0) { depth = 0; $("#drop").classList.remove("on"); } });
addEventListener("drop", e => { if (!hasFiles(e)) return; e.preventDefault(); depth = 0; $("#drop").classList.remove("on"); take([...e.dataTransfer.files]); });

// ---- the top row
$("#b-new").onclick = () => post("new");
$("#b-undo").onclick = () => post("undo");
$("#b-side").onclick = () => $("#main").classList.toggle("noside");
const closePops = () => { for (const p of document.querySelectorAll(".pop")) p.classList.remove("on"); };
function pop(button, id) { button.onclick = e => { e.stopPropagation(); const p = $(id), open = p.classList.contains("on"); closePops(); if (!open) { p.style.right = Math.max(14, innerWidth - button.getBoundingClientRect().right) + "px"; p.classList.add("on"); } }; }
pop($("#b-earlier"), "#pop-earlier"); pop($("#b-help"), "#pop-help");
document.addEventListener("click", e => { if (!e.target.closest(".pop")) closePops(); });
for (const b of document.querySelectorAll("#pop-earlier .item")) b.onclick = () => { closePops(); toast("data-now" in b.dataset || b.hasAttribute("data-now") ? "You are in this one." : "This trial has one recorded conversation."); };

// ---- the divider
const divider = $("#divider"), main = $("#main");
divider.addEventListener("pointerdown", e => { divider.setPointerCapture(e.pointerId); divider.classList.add("drag"); });
divider.addEventListener("pointermove", e => { if (!divider.classList.contains("drag")) return; const w = main.getBoundingClientRect(); main.style.setProperty("--side", Math.min(Math.max(w.right - e.clientX, 280), w.width - 380) + "px"); });
divider.addEventListener("pointerup", () => divider.classList.remove("drag"));
divider.addEventListener("dblclick", () => main.style.removeProperty("--side"));

// ---- the connections screen: a map by meaning, links by rule
const PROJ_COLORS = {A: "var(--blue)", B: "var(--magenta)", C: "var(--green)"};
const TYPES = {clash: ["Clash", "var(--red)"], tight: ["No room", "var(--yellow)"], overdue: ["Overdue", "var(--red)"], soon: ["Due soon", "var(--yellow)"],
               behind: ["Tracker behind", "var(--cyan)"], unlogged: ["Not logged", "var(--cyan)"], shared: ["In common", "var(--dim)"]};
const ORDER = ["clash", "tight", "overdue", "soon", "behind", "unlogged", "shared"];
const dots = {data: null, items: [], byId: {}, findings: [], Y: null, sim: null, slot: null, dims: "", off: new Set(), query: "", pick: null, item: null, added: {}, shared: false};
const DAY = 864e5, day = s => new Date(s + "T00:00:00Z");
const fmtDay = s => day(s).toLocaleDateString("en-GB", {day: "numeric", month: "short", timeZone: "UTC"});
const between = (a, b) => Math.round((day(b) - day(a)) / DAY);
const money = v => "$" + v.toLocaleString("en-US");
const plural = (n, word) => n + " " + word + (n === 1 ? "" : "s");

function seeded(a) { return () => { a |= 0; a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }

// Places n points in the plane so that near ones in the original space stay near (t-SNE, the exact small-n form).
function tsne(dist, n, perplexity, steps) {
  const P = new Float64Array(n * n), target = Math.log(perplexity), row = new Float64Array(n);
  for (let i = 0; i < n; i++) {
    let lo = -Infinity, hi = Infinity, beta = 1;
    for (let t = 0; t < 60; t++) {
      let sum = 0;
      for (let j = 0; j < n; j++) { row[j] = j === i ? 0 : Math.exp(-dist[i * n + j] * dist[i * n + j] * beta); sum += row[j]; }
      let H = 0;
      for (let j = 0; j < n; j++) { row[j] /= sum || 1; if (row[j] > 1e-9) H -= row[j] * Math.log(row[j]); }
      if (Math.abs(H - target) < 1e-4) break;
      if (H > target) { lo = beta; beta = hi === Infinity ? beta * 2 : (beta + hi) / 2; } else { hi = beta; beta = lo === -Infinity ? beta / 2 : (beta + lo) / 2; }
    }
    for (let j = 0; j < n; j++) P[i * n + j] = row[j];
  }
  for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) { const v = Math.max((P[i * n + j] + P[j * n + i]) / (2 * n), 1e-12); P[i * n + j] = P[j * n + i] = v; }
  const rand = seeded(1220), Y = new Float64Array(n * 2).map(() => (rand() - 0.5) * 1e-2), vel = new Float64Array(n * 2), num = new Float64Array(n * n);
  for (let it = 0; it < steps; it++) {
    let qsum = 0;
    for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) { const dx = Y[2 * i] - Y[2 * j], dy = Y[2 * i + 1] - Y[2 * j + 1], v = 1 / (1 + dx * dx + dy * dy); num[i * n + j] = num[j * n + i] = v; qsum += 2 * v; }
    const boost = it < 100 ? 4 : 1, momentum = it < 120 ? 0.5 : 0.8;
    for (let i = 0; i < n; i++) {
      let gx = 0, gy = 0;
      for (let j = 0; j < n; j++) if (j !== i) { const m = (boost * P[i * n + j] - num[i * n + j] / qsum) * num[i * n + j]; gx += m * (Y[2 * i] - Y[2 * j]); gy += m * (Y[2 * i + 1] - Y[2 * j + 1]); }
      vel[2 * i] = momentum * vel[2 * i] - 12 * 4 * gx; vel[2 * i + 1] = momentum * vel[2 * i + 1] - 12 * 4 * gy;
    }
    for (let k = 0; k < n * 2; k++) Y[k] += vel[k];
  }
  return Y;
}
// Gives each point its own cell so that the total distance moved is the least possible (the assignment problem).
function assign(cost) {
  const n = cost.length, m = cost[0].length, u = new Float64Array(n + 1), v = new Float64Array(m + 1), p = new Int32Array(m + 1), way = new Int32Array(m + 1);
  for (let i = 1; i <= n; i++) {
    p[0] = i; let j0 = 0; const minv = new Float64Array(m + 1).fill(Infinity), used = new Uint8Array(m + 1);
    do {
      used[j0] = 1; const i0 = p[j0]; let delta = Infinity, j1 = 0;
      for (let j = 1; j <= m; j++) if (!used[j]) { const cur = cost[i0 - 1][j - 1] - u[i0] - v[j]; if (cur < minv[j]) { minv[j] = cur; way[j] = j0; } if (minv[j] < delta) { delta = minv[j]; j1 = j; } }
      for (let j = 0; j <= m; j++) if (used[j]) { u[p[j]] += delta; v[j] -= delta; } else minv[j] -= delta;
      j0 = j1;
    } while (p[j0] !== 0);
    do { const j1 = way[j0]; p[j0] = p[j1]; j0 = j1; } while (j0);
  }
  const out = new Int32Array(n); for (let j = 1; j <= m; j++) if (p[j]) out[p[j] - 1] = j - 1; return out;
}

// The rules. Each reads the claims in the items and returns findings; none knows any item by name.
function findLinks(items, today) {
  const out = [], all = kind => items.flatMap(it => it.claims.filter(c => c.k === kind).map(c => ({...c, it})));
  const push = (type, key, title, why, its, task) => { const list = [...new Set(its)]; out.push({type, key: type + ":" + key, title, why, items: list, task: task || "", projects: new Set(list.map(i => i.proj)).size}); };
  const groups = {}; for (const c of all("amount")) (groups[c.of] = groups[c.of] || []).push(c);
  for (const [of, cs] of Object.entries(groups)) {
    const values = [...new Set(cs.map(c => c.v))]; if (values.length < 2) continue;
    const by = values.map(v => cs.filter(c => c.v === v)).sort((a, b) => a.length - b.length), odd = by[0], rest = by[by.length - 1];
    push("clash", "amount:" + of, "Two different amounts for " + of,
      `${money(odd[0].v)} in "${odd[0].it.title}". ${money(rest[0].v)} in ${plural(rest.length, "other item")}, among them "${rest[0].it.title}".`,
      [...odd.map(c => c.it), ...rest.map(c => c.it)], `Check ${of} itself, then correct the amount in "${odd[0].it.title}" to ${money(rest[0].v)} if the quote is right.`);
  }
  const aways = all("away");
  for (const need of all("need")) {
    let hits = aways.filter(a => a.who === need.who && a.from <= need.to && need.from <= a.to); if (!hits.length) continue;
    if (hits.some(a => a.it !== need.it)) hits = hits.filter((a, i) => a.it !== need.it || !hits.some((b, j) => j !== i && b.it !== need.it && b.from === a.from && b.to === a.to));
    let free = 0, total = 0;
    for (let t = +day(need.from); t <= +day(need.to); t += DAY) { const d = new Date(t), iso = d.toISOString().slice(0, 10); if (d.getUTCDay() % 6 === 0) continue; total++; if (!hits.some(a => a.from <= iso && iso <= a.to)) free++; }
    const person = items.some(i => i.people.includes(need.who));
    push("clash", "need:" + need.who + need.from, person ? `${need.who} is not free when needed` : `${need.who} is taken when work is planned there`,
      `Needed ${fmtDay(need.from)} to ${fmtDay(need.to)}: ${need.why}. But ${hits.map((a, i) => `${a.why} ${fmtDay(a.from)} to ${fmtDay(a.to)}` + (hits[i + 1] && hits[i + 1].it === a.it ? "" : ` ("${a.it.title}")`)).join(", and ")}. That leaves ${free} of ${plural(total, "working day")}.`,
      [need.it, ...hits.map(a => a.it)], need.fix);
  }
  for (const e of all("earliest")) for (const d of all("deadline")) if (d.of === e.of) {
    const slack = between(e.on, d.by); if (slack > 3) continue;
    push(slack < 0 ? "clash" : "tight", "slack:" + e.of, slack < 0 ? `${e.of[0].toUpperCase() + e.of.slice(1)} comes ${plural(-slack, "day")} too late` : slack === 0 ? `No spare days for ${e.of}` : `Only ${plural(slack, "day")} to spare for ${e.of}`,
      `The earliest it can happen is ${fmtDay(e.on)}: ${e.why} ("${e.it.title}"). The latest is ${fmtDay(d.by)}: ${d.why} ("${d.it.title}").`, [e.it, d.it], e.fix);
  }
  for (const c of all("due")) {
    const late = between(c.by, today); if (late < -3) continue;
    push(late > 0 ? "overdue" : "soon", "due:" + c.of, late > 0 ? `${c.of} is ${plural(late, "day")} overdue` : late === 0 ? `${c.of} is due today` : `${c.of} is due in ${plural(-late, "day")}`,
      `Due ${fmtDay(c.by)}, from "${c.it.title}".`, [c.it], c.fix || `Close out or re-date: ${c.of}.`);
  }
  for (const s of all("state")) {
    const news = all("news").filter(n => n.of === s.of && n.on > s.as_of).sort((a, b) => a.on < b.on ? 1 : -1); if (!news.length) continue;
    push("behind", "behind:" + s.of, `The tracker is behind on ${s.of}`,
      `The tracker says "${s.says}" as of ${fmtDay(s.as_of)}. Since then: ${news.map(n => `${fmtDay(n.on)}, ${n.says} ("${n.it.title}")`).join("; ")}.`,
      [s.it, ...news.map(n => n.it)], `Update ${s.of} in the tracker from "${news[0].it.title}".`);
  }
  const loose = items.filter(i => i.loose);
  if (loose.length) push("unlogged", "loose", `${plural(loose.length, "item")} in the folder ${loose.length === 1 ? "is" : "are"} not in the tracker`,
    loose.map(i => `"${i.title}" (${fmtDay(i.date)})`).join(", ") + ". Nothing in the tracker cites them.", loose, `Log the ${plural(loose.length, "loose item")} in the tracker's history and file them with the other originals.`);
  const seen = {};
  for (const it of items) for (const [kind, values] of [["people", it.people], ["places", it.places], ["refs", it.refs]]) for (const v of values) (seen[v] = seen[v] || {kind, items: []}).items.push(it);
  for (const [value, s] of Object.entries(seen)) {
    const projects = [...new Set(s.items.map(i => i.proj))]; if (projects.length < 2) continue;
    push("shared", "shared:" + value, `${value} comes up in ${plural(projects.length, "project")}`, `${plural(s.items.length, "item")} mention ${s.kind === "people" ? "this person" : s.kind === "places" ? "this place" : "this"}: ${projects.map(p => dots.data.projects[p]).join(", ")}.`, s.items, "");
  }
  return out.sort((a, b) => ORDER.indexOf(a.type) - ORDER.indexOf(b.type) || b.projects - a.projects);
}

async function loadDots() {
  if (dots.data) return;
  const data = dots.data = await (await fetch(BASE + "dots")).json(), n = data.items.length;
  dots.items = data.items; data.items.forEach((it, i) => { it.n = i; dots.byId[it.id] = it; });
  const raw = Uint8Array.from(atob(data.vectors), c => c.charCodeAt(0)), dim = raw.length / n, V = [];
  for (let i = 0; i < n; i++) { const v = new Float64Array(dim); let len = 0; for (let k = 0; k < dim; k++) { v[k] = (raw[i * dim + k] << 24) >> 24; len += v[k] * v[k]; } len = Math.sqrt(len) || 1; for (let k = 0; k < dim; k++) v[k] /= len; V.push(v); }
  const sim = dots.sim = new Float64Array(n * n), dist = new Float64Array(n * n);
  for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) { let s = 0; for (let k = 0; k < dim; k++) s += V[i][k] * V[j][k]; sim[i * n + j] = s; dist[i * n + j] = Math.max(0, 1 - s); }
  const Y = tsne(dist, n, Math.min(8, (n - 1) / 3), 600);
  let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
  for (let i = 0; i < n; i++) { x0 = Math.min(x0, Y[2 * i]); x1 = Math.max(x1, Y[2 * i]); y0 = Math.min(y0, Y[2 * i + 1]); y1 = Math.max(y1, Y[2 * i + 1]); }
  dots.Y = Array.from({length: n}, (_, i) => [(Y[2 * i] - x0) / (x1 - x0 || 1), (Y[2 * i + 1] - y0) / (y1 - y0 || 1)]);
  dots.findings = findLinks(dots.items, data.today);
  $("#c-dots").textContent = dots.findings.filter(f => f.type !== "shared").length;
  const projects = $("#d-projects");
  for (const [p, name] of Object.entries(data.projects)) {
    const b = el("button"); b.style.setProperty("--c", PROJ_COLORS[p]); b.setAttribute("aria-pressed", "true");
    b.append(el("i"), el("span", "", name), el("span", "", dots.items.filter(i => i.proj === p).length));
    b.onclick = () => { dots.off.has(p) ? dots.off.delete(p) : dots.off.add(p); b.setAttribute("aria-pressed", String(!dots.off.has(p))); paintDots(); };
    projects.append(b);
  }
  const lines = $("#d-lines");
  for (const [label, color, dash] of [["Clash or overdue", "var(--red)"], ["No room, or due soon", "var(--yellow)"], ["Tracker behind", "var(--cyan)"], ["In common", "var(--dim)", 1]]) {
    const b = el("button"); b.disabled = true; b.style.opacity = 1; b.style.cursor = "default"; b.style.setProperty("--c", color); b.append(el("i", "ln" + (dash ? " dash" : "")), el("span", "", label)); lines.append(b);
  }
  new ResizeObserver(() => layoutDots(false)).observe($("#d-grid"));
}

function layoutDots(fromCloud) {
  const grid = $("#d-grid"), W = grid.clientWidth, H = grid.clientHeight, n = dots.items.length; if (!W || !H || !n) return;
  let best = null;
  for (let cols = 3; cols <= 12; cols++) { const rows = Math.ceil(n / cols), shape = Math.abs(Math.log((W / cols) / (H / rows) / 1.5)) + (cols * rows - n) * 0.04; if (!best || shape < best.shape) best = {cols, rows, shape}; }
  const {cols, rows} = best, cw = W / cols, ch = H / rows;
  if (dots.dims !== cols + "x" + rows) {
    const cost = dots.Y.map(([x, y]) => Array.from({length: cols * rows}, (_, c) => { const dx = x * (cols - 1) - c % cols, dy = y * (rows - 1) - Math.floor(c / cols); return dx * dx + dy * dy; }));
    dots.slot = assign(cost); dots.dims = cols + "x" + rows;
  }
  if (!grid.querySelector(".cell")) {
    grid.append(document.createElementNS("http://www.w3.org/2000/svg", "svg"));
    for (const it of dots.items) {
      const c = el("button", "cell"); c.dataset.id = it.id; c.style.setProperty("--c", PROJ_COLORS[it.proj]);
      const k = el("div", "k"); k.append(el("span", "", it.kind + " · " + fmtDay(it.date)), el("span", "flag")); c.append(k, el("b", "", it.title), el("span", "", it.text));
      c.onclick = () => { dots.item = dots.item === it.id ? null : it.id; dots.pick = null; paintDots(); };
      grid.append(c);
    }
  }
  for (const c of grid.querySelectorAll(".cell")) {
    const it = dots.byId[c.dataset.id], s = dots.slot[it.n];
    c.style.width = (cw - 6) + "px"; c.style.height = (ch - 6) + "px";
    if (fromCloud) { c.style.transition = "none"; c.classList.add("cloud"); c.style.left = (dots.Y[it.n][0] * (W - cw)) + "px"; c.style.top = (dots.Y[it.n][1] * (H - ch)) + "px"; }
    else { c.style.left = (s % cols * cw + 3) + "px"; c.style.top = (Math.floor(s / cols) * ch + 3) + "px"; }
    it.cx = s % cols * cw + cw / 2; it.cy = Math.floor(s / cols) * ch + ch / 2;
  }
  if (fromCloud) { $("#d-grid svg").style.opacity = 0; setTimeout(() => { for (const c of grid.querySelectorAll(".cell")) { c.style.transition = ""; c.classList.remove("cloud"); } layoutDots(false); setTimeout(() => { $("#d-grid svg").style.opacity = 1; }, 900); }, 700); }
  paintDots();
}

const shownFindings = () => dots.findings.filter(f => dots.shared || f.type !== "shared");
function matches(it) {
  if (dots.off.has(it.proj)) return false;
  const q = dots.query.trim().toLowerCase(); if (!q) return true;
  return [it.title, it.text, it.from, ...it.people, ...it.places, ...it.refs].join(" ").toLowerCase().includes(q);
}
function paintDots() {
  if (!dots.data) return;
  const grid = $("#d-grid"), svg = $("svg", grid); if (!svg) return;
  const pick = dots.findings.find(f => f.key === dots.pick), active = pick ? [pick] : dots.item ? shownFindings().filter(f => f.items.some(i => i.id === dots.item)) : null;
  const lit = active ? new Set(active.flatMap(f => f.items.map(i => i.id))) : null; if (lit && dots.item) lit.add(dots.item);
  let shown = 0;
  for (const c of grid.querySelectorAll(".cell")) {
    const it = dots.byId[c.dataset.id], ok = matches(it); if (ok) shown++;
    c.classList.toggle("dim", !ok || (lit ? !lit.has(it.id) : false));
    c.classList.toggle("sel", dots.item === it.id); c.classList.toggle("ring", !!lit && lit.has(it.id) && dots.item !== it.id);
    const hard = dots.findings.filter(f => f.items.includes(it) && (f.type === "clash" || f.type === "overdue")).length, soft = dots.findings.filter(f => f.items.includes(it) && f.type !== "shared").length;
    const flag = $(".flag", c); flag.textContent = soft || ""; flag.className = "flag" + (hard ? "" : " soft"); flag.hidden = !soft;
    flag.title = soft ? plural(soft, "connection") : "";
  }
  $("#d-count").textContent = shown === dots.items.length ? plural(shown, "item") + " from " + plural(Object.keys(dots.data.projects).length, "project") : `${shown} of ${dots.items.length} items`;
  let paths = "";
  for (const f of shownFindings()) {
    const on = active && active.includes(f) ? " on" : "", color = TYPES[f.type][1], a = f.items[0];
    for (const b of f.items.slice(1)) {
      const dx = b.cx - a.cx, dy = b.cy - a.cy, bend = 0.14;
      paths += `<path class="${f.type}${on}" style="--c:${color}" d="M${a.cx} ${a.cy} Q${(a.cx + b.cx) / 2 - dy * bend} ${(a.cy + b.cy) / 2 + dx * bend} ${b.cx} ${b.cy}"/><circle class="${on.trim()}" style="--c:${color}" cx="${b.cx}" cy="${b.cy}" r="4.5"/>`;
    }
    paths += `<circle class="${on.trim()}" style="--c:${color}" cx="${a.cx}" cy="${a.cy}" r="${f.items.length > 1 ? 4.5 : 6}"/>`;
  }
  svg.innerHTML = paths; grid.classList.toggle("focus", !!active);
  drawDotPanel();
}
function findingCard(f) {
  const [label, color] = TYPES[f.type], c = el("div", "find" + (dots.pick === f.key ? " on" : "")); c.style.setProperty("--c", color);
  const tag = el("div", "tag", label); if (f.projects > 1) tag.append(el("span", "", "across " + plural(f.projects, "project")));
  const chips = el("div", "chips");
  for (const it of f.items.slice(0, 6)) { const ch = el("span", "chip"); ch.style.setProperty("--c", PROJ_COLORS[it.proj]); ch.append(el("b", "", it.title)); ch.onclick = e => { e.stopPropagation(); dots.item = it.id; dots.pick = null; paintDots(); }; chips.append(ch); }
  if (f.items.length > 6) chips.append(el("span", "chip", "and " + (f.items.length - 6) + " more"));
  c.append(tag, el("h5", "", f.title), el("p", "", f.why), chips);
  if (f.task) {
    const t = el("div", "task"); t.append(el("i", "", "Proposed task"), document.createTextNode(f.task));
    if (dots.added[f.key]) t.append(el("div", "added", "Added as " + dots.added[f.key]));
    else {
      const buttons = el("div", "buttons"), add = el("button", "main", "Add to tracker"), ask = el("button", "", "Ask Eustace");
      add.onclick = e => { e.stopPropagation(); add.disabled = true; post("task", {key: f.key, text: f.task, proj: f.items[0].proj}); };
      ask.onclick = e => { e.stopPropagation(); showView("talk"); input.value = "Help me with this: " + f.task; grow(); input.focus(); };
      buttons.append(add, ask); t.append(buttons);
    }
    c.append(t);
  }
  c.onclick = () => { dots.pick = dots.pick === f.key ? null : f.key; dots.item = null; paintDots(); };
  return c;
}
function drawDotPanel() {
  const panel = $("#d-panel"), keep = panel.scrollTop; panel.textContent = "";
  const it = dots.byId[dots.item];
  if (!it) {
    const list = shownFindings().filter(f => f.items.some(matches)), real = list.filter(f => f.type !== "shared").length;
    panel.append(el("h4", "", "What connects"), el("div", "sub", `${plural(real, "thing")} to look at, found from the facts in the items. Today is ${fmtDay(dots.data.today)}. Click one to see its lines.`));
    list.forEach(f => panel.append(findingCard(f))); panel.scrollTop = keep; return;
  }
  panel.append(linkButton("\u2190 All connections", () => { dots.item = null; paintDots(); }));
  const head = el("div", "find"); head.style.setProperty("--c", PROJ_COLORS[it.proj]); head.style.cursor = "default";
  const tag = el("div", "tag", dots.data.projects[it.proj]); tag.append(el("span", "", it.kind + (it.loose ? " · not in the tracker" : "")));
  head.append(tag, el("h5", "", it.title), el("p", "", it.text)); panel.append(head);
  const facts = el("div", "facts"), row = (k, v) => { if (v) facts.append(el("span", "", k), el("div", "", v)); };
  row("Date", fmtDay(it.date)); row("From", it.from); row("People", it.people.join(", ")); row("Places", it.places.join(", ")); row("Refers to", it.refs.join(", "));
  for (const c of it.claims) {
    if (c.k === "amount") row("Amount", `${money(c.v)} for ${c.of}`);
    if (c.k === "away") row("Not free", `${c.who}, ${fmtDay(c.from)} to ${fmtDay(c.to)}: ${c.why}`);
    if (c.k === "need") row("Needs", `${c.who}, ${fmtDay(c.from)} to ${fmtDay(c.to)}`);
    if (c.k === "deadline") row("Latest", `${fmtDay(c.by)} for ${c.of}`);
    if (c.k === "earliest") row("Earliest", `${fmtDay(c.on)} for ${c.of}`);
    if (c.k === "due") row("Due", `${fmtDay(c.by)}: ${c.of}`);
  }
  panel.append(facts);
  const mine = shownFindings().filter(f => f.items.includes(it));
  panel.append(el("h6", "", mine.length ? "Its connections" : "No connections found")); mine.forEach(f => panel.append(findingCard(f)));
  const n = dots.items.length, near = dots.items.filter(o => o !== it).sort((a, b) => dots.sim[it.n * n + b.n] - dots.sim[it.n * n + a.n]).slice(0, 4), box = el("div", "near");
  panel.append(el("h6", "", "Closest in meaning"));
  for (const o of near) { const b = el("button"); b.style.setProperty("--c", PROJ_COLORS[o.proj]); b.append(el("b", "", o.title), el("span", "", dots.data.projects[o.proj])); b.firstChild.style.fontWeight = "400"; b.onclick = () => { dots.item = o.id; paintDots(); }; box.append(b); }
  panel.append(box);
}
$("#d-search").addEventListener("input", e => { dots.query = e.target.value; paintDots(); });
$("#d-shared").onchange = e => { dots.shared = e.target.checked; paintDots(); };
$("#d-replay").onclick = () => layoutDots(true);
on.task_added = e => { dots.added[e.key] = e.where; toast("Added as " + e.where); if (dots.data) drawDotPanel(); };
let dotsOpened = false;
async function showView(name) {
  $("#v-talk").setAttribute("aria-selected", String(name === "talk")); $("#v-dots").setAttribute("aria-selected", String(name === "dots"));
  $("#main").hidden = name !== "talk"; $("#dots").hidden = name !== "dots";
  for (const id of ["b-undo", "b-side"]) $("#" + id).style.visibility = name === "talk" ? "" : "hidden";
  if (name === "dots") { await loadDots(); layoutDots(!dotsOpened); dotsOpened = true; }
}
$("#v-talk").onclick = () => showView("talk"); $("#v-dots").onclick = () => showView("dots");
loadDots().catch(() => {});

// ---- the stream of events
showTab("preview");
let lostTimer;
const stream = new EventSource(BASE + "events");
stream.onopen = () => { clearTimeout(lostTimer); lostTimer = null; $("#lost").classList.remove("on"); };
stream.onmessage = m => { const e = JSON.parse(m.data); if (on[e.t]) on[e.t](e); };
stream.onerror = () => { if (!lostTimer) lostTimer = setTimeout(() => $("#lost").classList.add("on"), 3500); };
addEventListener("pagehide", () => navigator.sendBeacon(BASE + "api/bye", new Blob(["{}"], {type: "text/plain"})));
input.focus();
</script></body></html>
""".replace("__SHARED_STYLE__", SHARED_STYLE)

CHECK_PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Eustace window check</title>
<style>__SHARED_STYLE__
body{overflow:auto}
#wrap{max-width:760px;margin:0 auto;padding:26px}
h1{font-size:22px;color:var(--strong);margin:0 0 4px}
.lead{color:var(--dim);margin:0 0 18px}
.item{display:grid;grid-template-columns:54px 1fr;gap:12px;padding:12px 0;border-top:1px solid var(--line)}
.mark{font-weight:700;color:var(--dim)}.mark.ok{color:var(--green)}.mark.no{color:var(--red)}
.item b{color:var(--strong)}.item .note{color:var(--dim);font-size:13.5px}
.item .do{margin-top:8px;display:flex;gap:8px;flex-wrap:wrap;align-items:center}
#zone{border:2px dashed var(--line);border-radius:12px;padding:18px;text-align:center;color:var(--dim);margin-top:8px}
#zone.over{border-color:var(--blue);color:var(--strong)}
input[type=text]{font:inherit;color:var(--strong);background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:5px 10px;width:260px}
pre{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px;white-space:pre-wrap}
</style></head><body><div id="wrap">
<h1>Eustace window check</h1>
<p class="lead">This page came from Python on this PC. The top four check themselves. The rest need a click or a drag from you. When you are done, press Copy results and close the window.</p>
<div id="items"></div>
<div class="item"><span></span><div><button class="main" id="copyall">Copy results</button> <span class="note" id="copynote"></span><pre id="summary"></pre></div></div>
</div>
<script nonce="__NONCE__">
"use strict";
const BASE = location.pathname.replace(/[^/]*$/, "");
const post = (name, body) => fetch(BASE + "api/" + name, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body || {})}).then(r => r.json());
const items = {}, order = [];
function item(key, title, html) {
  const d = document.createElement("div"); d.className = "item";
  d.innerHTML = `<span class="mark">--</span><div><b></b><div class="note"></div>${html || ""}</div>`;
  d.querySelector("b").textContent = title; document.getElementById("items").append(d);
  items[key] = {node: d, title, ok: null, note: ""}; order.push(key); return d;
}
function set(key, ok, note) {
  const it = items[key]; it.ok = ok; it.note = note || "";
  const m = it.node.querySelector(".mark"); m.textContent = ok === true ? "OK" : ok === false ? "NO" : "--"; m.className = "mark " + (ok === true ? "ok" : ok === false ? "no" : "");
  it.node.querySelector(".note").textContent = it.note;
  post("result", {key, ok, note: it.note}).catch(() => {});
  document.getElementById("summary").textContent = order.map(k => `[${items[k].ok === true ? "ok" : items[k].ok === false ? "NO" : "--"}] ${items[k].title}${items[k].note ? ": " + items[k].note : ""}`).join("\n");
}
const yesno = (key, good, bad) => `<div class="do"><button data-k="${key}" data-v="1">${good}</button><button data-k="${key}" data-v="0">${bad}</button></div>`;

item("post", "The page can send to Python");
item("stream", "Replies can stream (not held back)");
item("chrome", "Window has no tabs or address bar", yesno("chrome", "Right, it looks like its own program", "No, I see tabs or an address bar"));
item("firewall", "No firewall window appeared", yesno("firewall", "Right, nothing appeared", "A firewall or security window appeared"));
item("copy", "Copy to the clipboard", `<div class="do"><button id="docopy">Copy a test line</button></div>`);
item("paste", "Paste from the clipboard", `<div class="do"><input type="text" id="pastebox" placeholder="After the copy above, press Ctrl+V here"></div>`);
item("drop", "Drag a file from a folder onto the window", `<div id="zone">Drag any small file from a folder or the desktop onto this box</div>`);
item("outlook", "Drag an email from Outlook (optional)", `<div class="note">Drag one message from the Outlook message list onto the same box above.</div>`);

document.addEventListener("click", e => { const b = e.target.closest("button[data-k]"); if (b) set(b.dataset.k, b.dataset.v === "1", b.textContent); });

const TEST = "Eustace clipboard test " + Math.random().toString(36).slice(2, 8);
document.getElementById("docopy").onclick = async () => {
  try { await navigator.clipboard.writeText(TEST); set("copy", true, "the clipboard took the text"); }
  catch (e) {
    const t = document.createElement("textarea"); t.value = TEST; document.body.append(t); t.select(); let ok = false; try { ok = document.execCommand("copy"); } catch (e2) {} t.remove();
    set("copy", ok, ok ? "worked the older way only (" + e.name + ")" : "refused: " + e.name);
  }
};
document.getElementById("pastebox").addEventListener("paste", e => {
  const text = e.clipboardData.getData("text"); set("paste", text === TEST ? true : text ? null : false, text === TEST ? "the same line came back" : text ? "something else was pasted; press the copy button first" : "nothing arrived");
});
const zone = document.getElementById("zone");
addEventListener("dragover", e => { e.preventDefault(); zone.classList.add("over"); });
addEventListener("dragleave", () => zone.classList.remove("over"));
addEventListener("drop", async e => {
  e.preventDefault(); zone.classList.remove("over");
  const files = [...e.dataTransfer.files], types = [...e.dataTransfer.types].join(", ");
  if (!files.length) { set("drop", false, "the drop carried no file (it carried: " + (types || "nothing") + ")"); return; }
  const file = files[0], key = /\.msg$|\.eml$/i.test(file.name) ? "outlook" : "drop";
  try {
    const r = await fetch(BASE + "api/upload", {method: "POST", headers: {"X-File-Name": encodeURIComponent(file.name)}, body: file});
    const f = await r.json(); set(key, f.bytes === file.size, `${f.name}: ${f.size} reached Python (${f.what})`); zone.textContent = "Got " + f.name + ". Drop another if you like.";
  } catch (err) { set(key, false, "the file could not be read or sent: " + err.name); }
});
document.getElementById("copyall").onclick = async () => {
  let ok = true; try { await navigator.clipboard.writeText(document.getElementById("summary").textContent); } catch (e) { ok = false; }
  document.getElementById("copynote").textContent = ok ? "Copied. The same lines print in the PowerShell window when you close this one." : "Copy was refused. The same lines print in the PowerShell window when you close this one.";
};

(async () => {
  const modes = ["standalone", "minimal-ui", "browser", "window-controls-overlay"].filter(m => matchMedia(`(display-mode: ${m})`).matches).join("/");
  const info = [`window ${outerWidth}x${outerHeight}, page ${innerWidth}x${innerHeight}, frame above the page ${outerHeight - innerHeight}px, mode ${modes || "?"}`,
                (navigator.userAgent.match(/Edg\/[\d.]+|Chrome\/[\d.]+/g) || ["unknown browser"]).reverse().join(" "), "secure context: " + isSecureContext];
  try { const r = await post("echo", {text: TEST}); set("post", r.echo === TEST, r.echo === TEST ? "" : "the answer did not match"); } catch (e) { set("post", false, e.name); }
  post("ready", {info}).catch(() => {});
  if (modes.includes("standalone")) set("chrome", true, "the page reports it is in its own window (press No below if you see tabs anyway)");
  const times = [], t0 = performance.now(), s = new EventSource(BASE + "ticks");
  s.onmessage = () => times.push(performance.now() - t0);
  const finish = () => { s.close(); const spread = times.length ? times[times.length - 1] - times[0] : 0;
    set("stream", times.length === 5 && spread > 600, times.length === 5 ? (spread > 600 ? `5 pieces arrived over ${(spread / 1000).toFixed(1)} s` : `5 pieces arrived all at once (${Math.round(spread)} ms): something is holding the stream back`) : `${times.length} of 5 pieces arrived`); };
  s.addEventListener("end", finish); s.onerror = finish;
})();
addEventListener("pagehide", () => navigator.sendBeacon(BASE + "api/bye", new Blob(["{}"], {type: "text/plain"})));
</script></body></html>
""".replace("__SHARED_STYLE__", SHARED_STYLE + ":root{color-scheme:light dark}")


# ------------------------------------------------------------------------------------------------ running

def serve(port: int) -> Server:
    server = Server(port)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
    return server


def wait_for_close(hub: Hub) -> None:
    try:
        while not hub.window_closed():
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass


def run_trial(args) -> int:
    try:
        server = serve(args.port)
    except OSError as error:
        print(f"Could not listen on 127.0.0.1: {error}\nRun this file with --check to see what this PC allows.")
        return 1
    server.recording = Recording(server.hub, 0.04 if args.fast else 1.0)
    listening = time.perf_counter() - STARTED
    edge = None if args.tab or args.no_window else find_edge()
    if args.no_window:
        print(server.url, flush=True)
    elif edge:
        open_app_window(edge, server.url)
    else:
        open_tab(server.url)
    print(f"Eustace trial: listening after {listening:.2f} s. " + ("" if args.no_window else "Its window is opening. ")
          + "Close the window, or press Ctrl+C here, to end it.", flush=True)
    if not edge and not args.no_window and not args.tab:
        print("Edge was not found, so the page opened in the default browser as a tab.")
    wait_for_close(server.hub)
    server.shutdown()
    print("Closed.")
    return 0


def run_check(args) -> int:
    import urllib.request
    check = Check()
    print("Eustace window check. Nothing is installed or changed, and nothing leaves this PC.\n")
    print(f"Python {sys.version.split()[0]} on {sys.platform}")
    try:
        t = time.perf_counter()
        server = serve(args.port)
        check.set("listen", True, f"port {server.server_port}, took {(time.perf_counter() - t) * 1000:.0f} ms")
    except OSError as error:
        check.set("listen", False, str(error))
        print("\n".join(check.lines()))
        return 1
    server.check = check
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # straight to this PC, never through a proxy
        t = time.perf_counter()
        with opener.open(server.url, timeout=10) as response:
            good = response.status == 200 and b"Eustace window check" in response.read()
        check.set("self", good, f"{(time.perf_counter() - t) * 1000:.0f} ms")
    except OSError as error:
        check.set("self", False, str(error))
    check.first_hit = 0.0
    policies = edge_policies()
    edge = find_edge()
    check.set("edge", bool(edge), edge or "msedge.exe is not where it usually is")
    print("If a firewall or security window appears in the next few seconds, note what it says.\n", flush=True)
    check.launched = time.perf_counter()
    if edge:
        try:
            open_app_window(edge, server.url)
        except OSError as error:
            check.set("app", False, f"Edge could not be started: {error}")
    waited = bool(edge) and check.ready.wait(25)
    if edge and "app" not in check.found:
        check.set("app", waited, "" if waited else ("Edge asked for the page but it never finished loading" if check.first_hit
                                                    else "Edge never asked for the page (blocked, or it opened nothing)"))
    if not waited:
        print("Trying an ordinary browser tab instead, to tell app mode apart from local pages as a whole.", flush=True)
        check.launched, check.first_hit = time.perf_counter(), 0.0
        try:
            open_tab(server.url)
            waited = check.ready.wait(25)
            check.set("tab", waited, "" if waited else "the default browser did not load the page either")
        except OSError as error:
            check.set("tab", False, str(error))
    if waited:
        print("The page is open. Work down its list, then close its window.", flush=True)
        try:
            while not server.hub.said_bye and time.perf_counter() - check.launched < 1800:
                time.sleep(0.2)
            check.set("close", server.hub.said_bye, "the page said goodbye as it closed" if server.hub.said_bye else "waited 30 minutes")
        except KeyboardInterrupt:
            check.set("close", None, "ended with Ctrl+C before the window closed")
    server.shutdown()
    check.info += [f"Edge policy set: {p}" for p in policies] or ([] if sys.platform != "win32" else ["No Edge policy that bears on a local page was found"])
    print("\nRESULT (this is what to send back)\n" + "\n".join(check.lines()))
    return 0


def eustace_pythons() -> list[str]:
    """Where pipx keeps the Python that Eustace is installed in, likeliest first."""
    home, local = os.path.expanduser("~"), os.environ.get("LOCALAPPDATA", "")
    tail = ("Scripts", "python.exe") if sys.platform == "win32" else ("bin", "python")
    roots = [os.environ.get("PIPX_HOME", ""), os.path.join(home, "pipx"), os.path.join(local, "pipx", "pipx") if local else "",
             os.path.join(home, ".local", "pipx"), os.path.join(home, ".local", "share", "pipx")]
    return [p for p in dict.fromkeys(os.path.join(r, "venvs", "eustace", *tail) for r in roots if r) if os.path.isfile(p)]


def run_embeddings_check() -> int:
    """Asks the model service Eustace already uses for one embedding, with Eustace's own client, address and key."""
    child = os.environ.get("EUSTACE_EDGE_CHILD") == "1"
    if not child:
        print("Eustace embeddings check. This sends one short test line to the model service Eustace already uses,\n"
              "with the address and key Eustace has saved. It uses a few credits. The key is never shown.\n")
    sys.argv = sys.argv[:1]   # Eustace reads flags as it loads; give it none
    try:
        import eustace.service.limits  # noqa: F401 - loads the settings, the key store, the client and its limits
        from eustace import core, service
    except Exception as error:   # not installed in this Python, or it could not load here
        if not child:
            for python in eustace_pythons():
                print(f"Using Eustace's own Python: {python}\n", flush=True)
                return subprocess.call([python, os.path.abspath(__file__), "--check-embeddings"],
                                       env={**os.environ, "EUSTACE_EDGE_CHILD": "1"})
        print(f"  [--] Eustace could not be loaded here ({type(error).__name__}: {str(error)[:200]}).\n"
              "       Run this file with the Python that Eustace is installed in.")
        return 1
    from urllib.parse import urlsplit
    url = core.backend.BACKEND_BASE_URL
    key = core.key._unwrap_key((os.environ.get(core.backend.API_KEY_ENV) or "").strip())
    if not url or not key:
        print("  [--] Eustace has no service address or key saved on this PC yet. Start Eustace once, then run this again.")
        return 1
    print(f"Service: {core.backend.BACKEND_NAME} ({urlsplit(url).hostname})")
    client = service.client.ServiceClient(base_url=url, api_key=key, connect_timeout=20.0, read_timeout=45.0)
    try:
        listed = client._json(*client._request("GET", "/models", None)).get("data") or []
    except Exception as error:
        print(f"  [NO] The model list did not come back: {type(error).__name__}: {str(error)[:300]}")
        return 1
    ids = [str(m.get("id", "")) for m in listed if isinstance(m, dict)]
    flagged = [str(m.get("id", "")) for m in listed if isinstance(m, dict) and (m.get("capabilities") or {}).get("embeddings") is True]
    named = [i for i in ids if "embed" in i.lower() and i not in flagged]
    print(f"  [ok] The service lists {len(ids)} models. {len(flagged)} say they do embeddings"
          + (": " + ", ".join(flagged[:8]) if flagged else "") + (f". By name only: {', '.join(named[:8])}" if named else "") + ".")
    if not flagged and not named:
        print("  [NO] No model in the list does embeddings, so the endpoint was not tried.")
        return 1
    for model in (flagged + named)[:3]:
        try:
            t = time.perf_counter()
            answer = client._json(*client._request("POST", "/embeddings", {"input": "Eustace embeddings check", "model": model}))
            vector = answer["data"][0]["embedding"]
            print(f"  [ok] {model}: a vector of {len(vector)} numbers came back in {(time.perf_counter() - t) * 1000:.0f} ms.")
            try:
                many = client._json(*client._request("POST", "/embeddings", {"input": ["first line", "second line"], "model": model}))
                print(f"  [ok] {model}: two lines in one request gave {len(many['data'])} vectors.")
            except Exception as error:
                print(f"  [--] {model}: a list of lines in one request was refused ({type(error).__name__}: {str(error)[:160]}), so it is one request for each item.")
            return 0
        except Exception as error:
            print(f"  [NO] {model}: {type(error).__name__}: {str(error)[:300]}")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="A trial of Eustace as its own window in Edge. Plays a recording; no model, no file changes.")
    parser.add_argument("--check", action="store_true", help="test what this PC allows, and print a short result")
    parser.add_argument("--fast", action="store_true", help="play the recording without the pauses")
    parser.add_argument("--tab", action="store_true", help="open as an ordinary tab in the default browser")
    parser.add_argument("--no-window", action="store_true", help="only serve, and print the address")
    parser.add_argument("--port", type=int, default=0, help="the port to listen on (default: any free one)")
    parser.add_argument("--check-embeddings", action="store_true",
                        help="ask the model service Eustace uses for one embedding (sends one test line, uses a few credits)")
    args = parser.parse_args()
    if args.check_embeddings:
        return run_embeddings_check()
    return run_check(args) if args.check else run_trial(args)


if __name__ == "__main__":
    sys.exit(main())
