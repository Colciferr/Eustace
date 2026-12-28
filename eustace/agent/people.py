"""People: who the user's projects involve, found in saved emails and trackers, and where each one sits."""

import collections
from datetime import date
import json
import os
import re
import threading

import eustace.agent.connections  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, security, toolset

# =====================================================================
# PEOPLE
#
# A project is carried by people: the one who approves, the one who pays, the one who installs, the one who is
# copied on everything. This module lists them, across all the user's projects, and places each in an
# organization and an office. All of it is worked out on this PC, with no request made:
#   - saved emails (.msg files in the project folders) give who wrote, who was written to and who was copied,
#     with addresses, and how often and how lately. Three things in an email say who someone is: the name the
#     address book gives them ("Greer, Tomas (Facilities)": what follows the name is where they sit), the
#     signature block at the foot of what they wrote (a title, an office, a phone number), and how the text
#     speaks of them ("Dr. Lee", "Mr. Greer (Facilities)": a form of address, an office). Outlook on a managed
#     PC gives a program no senders, so the inbox itself is not looked at;
#   - a project's record gives the contacts its tracker lists (organization, role), the people its other
#     tables name ("Mr. Greer (Facilities)"), and the open actions that are waiting on someone;
#   - the facts /connections read has kept give the days someone is away, and people a document names.
# No one of these is the answer. Each detail of a person is settled from all of them together (_settle): the
# office most of them agree on is theirs, and where a tracker and the emails name different offices the person
# is marked for the user to say which (p["conflict"]).
# An email shows which office a person is in, not who they answer to. Who reports to whom is therefore a guess
# from titles, marked as one, until the user says. What the user says is kept in PEOPLE_FILE, a table in the
# folder their projects are kept in, which they can edit by hand: what is written there wins over what is found.
# Names, titles and offices come from files other people wrote. They are shown to the user, and nothing here
# puts them in front of the model.
# =====================================================================

PEOPLE_FILE = "PEOPLE.md"
PEOPLE_TABLE, LEFT_OUT_TABLE, SAME_TABLE = "People", "Left Out", "Same Person"
SAME_HEADERS = ("Name", "Email", "Same as", "Same as email", "Added")      # "Bob Stone" in a tracker is the Robert Stone of the emails, on the user's word
ORG_KEY = "people_org"               # config.json: what the user calls their own organization, where its mail domain would show
PEOPLE_HEADERS = ("Name", "Title", "Office", "Organization", "Reports to", "Email", "Phone", "Notes")
LEFT_OUT_HEADERS = ("Name", "Email", "Added")
FIELDS = {"name": "Name", "title": "Title", "office": "Office", "organization": "Organization", "org": "Organization",
          "reports": "Reports to", "email": "Email", "phone": "Phone", "notes": "Notes"}      # what /people <number> <field> sets
SEEN_FILE = "people_seen.json"       # in Eustace's folder: {email file: {"stamp": [...], "mail": what was read from it}}
ME_KEY = "me"                        # config.json: the user's own address or name, when the guess below is wrong
MAX_MAIL = 3000                      # saved emails looked at, the newest first
MAIL_DEPTH = 4                       # folders below a project's own that are looked in
SIG_LINES = 14                       # lines at the foot of what the sender wrote that a signature is looked for in
LATEST = "9999-12-31"                # the day of what has no day and is current: a tracker's cell
SAID_MAX = 60                        # the most ways an email's text speaks of people ("Mr. Greer") that are kept from it
JOB_CHARS = 48                       # a tracker's first words on someone are their title when they are no longer than this
# How much one sighting of an office counts, and the most a kind of sighting counts in all. The address book's
# name is the organization's own record of where someone sits; a signature is the person's own word, once per
# email; a tracker's row is somebody's note of it (and its column is headed Organization, not Office), so one
# row counts no more than one signature; a mention is in passing. An office is on record against the one shown
# when what names it counts CONTEST or more: one row or one signature does, a mention or two does not.
WEIGHTS = {"book": (3, 6), "signature": (2, 6), "tracker": (2, 6), "noted": (1, 3)}
CONTEST = 2
CELL = 80                            # the most characters of a title, an office or a phone number
OWN_CELL = 200                       # and of what the user wrote themselves in PEOPLE_FILE: theirs is shown as they wrote it
ME_SHARE = 0.5                       # the user is on at least this share of the saved emails, and on more than anyone else
PUBLIC_MAIL = frozenset("gmail.com googlemail.com outlook.com hotmail.com live.com msn.com yahoo.com ymail.com aol.com icloud.com me.com mac.com "
                        "proton.me protonmail.com gmx.com mail.com comcast.net verizon.net att.net".split())      # an address there says nothing of who someone works for
NOT_PLACED, MAILBOXES = "Not placed yet", "Shared mailboxes"

# The part someone plays in a project, from their title and what the tracker says of them. The first group whose
# words appear decides; someone from another organization who fits none is a vendor or contractor.
ROLES = (
    ("Customer", ("customer", "requester", "requestor", "end user", "client")),
    ("Funding and Procurement", ("budget", "financ", "funding", "resource advis", "contracting", "contracts", "buyer", "purchas", "procure", "accounts payable", "comptroller")),
    ("Compliance and Permits", ("permit", "safety", "inspect", "compliance", "legal", "environment", "access control", "security")),
    ("Facilities and Site", ("facility", "facilities", "building manager", "site manager", "property", "protocol", "schedules", "scheduling")),
    ("Leadership and Approval", ("director", "commander", "chief", "president", "sponsor", "head of", "approves", "approval", "signs", "principal", "superintendent")),
    ("Implementation", ("technic", "engineer", "install", "electric", "crew", "estimator", "lead", "shop", "developer", "analyst", "specialist", "cable", "network", "operations")),
)
VENDOR_ROLE, INFORMED_ROLE, OTHER_ROLE = "Vendors and Contractors", "Informed", "Other Contacts"
ROLE_ORDER = ("Leadership and Approval", "Customer", "Funding and Procurement", "Implementation", VENDOR_ROLE, "Facilities and Site", "Compliance and Permits",
              INFORMED_ROLE, OTHER_ROLE)
_HEADS = (("director", "president", "chief", "head of", "commander", "owner", "principal", "superintendent"), ("manager", "supervisor", "lead", "foreman", "chair"))

_MAIL_RE = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_PHONE_RE = re.compile(r"(?:[+(]?\d[\d ().-]{5,}\d)(?:\s*(?:x|ext\.?)\s*\d+)?", re.I)
_QUOTED_RE = re.compile(r"\s*(?:-{2,}\s*(?:Original|Forwarded) Message|From:\s|Sent:\s|On .{5,80} wrote:\s*$|_{8,}|>)", re.I)
_NAME_WORD_RE = re.compile(r"[^\W\d_](?:[^\W\d_]|['’-])*\.?")
_STYLE_RE = re.compile(r"[A-Z][A-Za-z0-9]{1,4}\.?")      # a form of address in front of a name: Mr., Dr., a rank
# How a text speaks of someone: a short word, a surname, and perhaps where they sit, in brackets after it
_SAID_RE = re.compile(r"(?<![\w.@-])([A-Z][A-Za-z0-9]{1,4}\.?)[ \t]+([A-Z][a-z'’-]{2,24})\b(?![ \t]*@)(?:[ \t]*\(([^()\r\n]{2,40})\))?")
_NOT_SURNAMES = frozenset("poc pocs rep reps tbd tba liaison contact contacts".split())      # "Vendor POC" is a part someone plays, not a name
_NOT_JOBS = frozenset("out away back call see ask email only left on in at until via cc copy send needs wants prefers".split())      # how a note on someone opens, where a title would not
_ORG_COLS = ("organization", "organisation", "org", "company", "office", "unit", "department", "dept", "agency", "firm", "employer")
_ROLE_COLS = ("role", "notes", "title", "position", "responsibility", "remarks")
_REACH_COLS = ("email", "mail", "phone", "contact", "reach")
_LOCK = threading.RLock()
_SEEN = {"loaded": False, "path": "", "entries": {}}


def _cell(text) -> str:
    """A piece of somebody else's text as one short line with nothing hidden in it."""
    flat = agent.projects._cell(text)
    return flat if len(flat) <= CELL else flat[:CELL - 4].rstrip() + " ..."


def _cased(word: str) -> str:
    return word.title() if word.isupper() and len(word) > 1 else word


def _is_style(word: str, styles=frozenset()) -> bool:
    """Whether a word in front of a name is a form of address: one of the usual ones, one the emails have shown
    to be one (`styles`, lower case with no full stop), or a short word that is not written like a name."""
    bare = word.lower().strip(".")
    return bare in agent.filing._TITLES or bare in styles \
        or (len(word) <= 5 and word.isalpha() and not (word[:1].isupper() and word[1:].islower()) and not word.isupper())


def name_parts(shown: str, styles=frozenset()) -> dict:
    """A name as it is written in an address book, a signature or a tracker cell, taken apart: {"given",
    "surname", "style", "rest", "person"}. "Greer, Tomas (Facilities)", "Mr. Tomas Greer" and "TOMAS GREER" are
    all Tomas Greer; "style" is the form of address in front of the name ("Mr."), and "rest" is what else the
    name carried (an office, in an address book that adds one). "person" is False for what does not read as
    one person's name: a shared mailbox, an office, a part someone plays ("Vendor POC"), an address alone."""
    rest = " ".join(re.findall(r"\(([^)]*)\)", shown))
    text = re.sub(r"\(.*?\)|<.*?>|\S+@\S+|[\"“”]", " ", shown).strip(" ,;")
    given, surname, style = "", "", ""
    if "," in text:
        last, _, after = text.partition(",")
        words = after.replace(",", " ").split()
        named = [w for w in words[:1] if _NAME_WORD_RE.fullmatch(w)]
        for w in words[len(named):len(named) + 1]:
            if named and re.fullmatch(r"[A-Z]\.?", w):       # a middle initial belongs to the name
                named.append(w)
        if named and 1 <= len(last.split()) <= 3 and all(_NAME_WORD_RE.fullmatch(w) for w in last.split()):
            given, surname = " ".join(named), " ".join(last.split())
            rest = " ".join(filter(None, [" ".join(words[len(named):]), rest]))
    if not surname:
        words = text.replace(",", " ").split()
        if len(words) >= 2 and _is_style(words[0], styles):
            style, words = words[0], words[1:]       # Mr., Dr., a rank
        if 1 <= len(words) <= 4 and all(_NAME_WORD_RE.fullmatch(w) for w in words):
            given, surname = " ".join(words[:-1]), words[-1]
    low = surname.lower().split()[-1] if surname else ""
    person = bool(surname) and len(low) >= 2 and low not in agent.filing._NOT_PEOPLE and low not in agent.filing._PLAIN and low not in _NOT_SURNAMES \
        and not any(w.lower() in agent.filing._NOT_PEOPLE for w in given.split())
    if not person:
        return {"given": "", "surname": "", "style": "", "rest": "", "person": False}
    return {"given": " ".join(_cased(w) for w in given.split()), "surname": " ".join(_cased(w) for w in surname.split()), "style": _cell(style), "rest": _cell(rest),
            "person": True}


def _from_address(mail: str) -> dict:
    """A name read off an address that came with none: first.last@ gives First Last."""
    words = [w for w in re.split(r"[._]", mail.partition("@")[0]) if w]
    if len(words) in (2, 3) and all(w.isalpha() and len(w) >= 2 for w in (words[0], words[-1])):
        return {"given": words[0].capitalize(), "surname": words[-1].capitalize(), "style": "", "rest": "", "person": True}
    return {"given": "", "surname": "", "style": "", "rest": "", "person": False}


def _said(text: str, parties: set[str]) -> list[list[str]]:
    """How an email's text speaks of people: [[the word in front, the surname, what follows in brackets]], each
    once, at most SAID_MAX. "Thanks Jordan" has the same shape as "Dr. Lee", so a word written like any other
    ("Thanks", "Hello") is kept only in front of the surname of someone the email is from or to; which of the
    words kept is a form of address is worked out later, from everything found (_styles)."""
    out, seen = [], set()
    for m in _SAID_RE.finditer(text[:200_000]):
        word, surname, noted = m.group(1), m.group(2), _cell(m.group(3) or "")
        if agent.filing._NAME_WORD_RE.fullmatch(word) and surname.lower() not in parties:
            continue
        if (word, surname.lower(), noted) not in seen:
            seen.add((word, surname.lower(), noted))
            out.append([word, surname, noted])
            if len(out) == SAID_MAX:
                break
    return out


def signature(text: str, given: str, surname: str) -> dict:
    """What the sender's signature block says of them: {"title", "office", "phone"}, each "" when it is not
    there. The block is looked for at the foot of what the sender wrote themselves (above any email quoted
    below it): a short line with their own name, then a line or two before the phone number. The line after
    the name is the title and the one after that the office, as most blocks have them; a line that is a phone
    number, an address or a web link is neither, and nothing below the phone number is read (a notice, a banner)."""
    out = {"title": "", "office": "", "phone": ""}
    lines = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if _QUOTED_RE.match(line):
            break
        if line.strip():
            lines.append(" ".join(line.split()))
    lines = lines[-SIG_LINES:]
    sur, first = surname.lower(), given.lower().split()[:1]
    at = None
    for n in range(len(lines) - 1, -1, -1):
        low = lines[n].lower()
        words = re.findall(r"[^\W\d_'’-]+|['’-]+", low)
        if sur and not _MAIL_RE.search(lines[n]) and all(w in words for w in sur.split()) and len(lines[n]) <= 70 and not low.endswith((".", "?", "!", ":")) \
                and (not first or first[0] in words or first[0][:1] in words):
            at = n
            break
    if at is None:
        return out
    pieces = [p.strip() for p in lines[at].split("|")][1:]       # "Jane Doe | Senior Buyer | Purchasing" is a whole block on one line
    said = [p for p in pieces if p]
    for line in lines[at + 1:at + 6]:
        if len(line) > 90:
            break
        phone = _PHONE_RE.search(line)
        if phone and sum(ch.isdigit() for ch in phone.group(0)) >= 7 and not _MAIL_RE.search(line):
            label = re.sub(r"[^A-Za-z]", "", line.replace(phone.group(0), ""))
            out["phone"] = _cell(line if len(line) <= 40 and len(label) <= 8 else phone.group(0))
            break
        if _MAIL_RE.search(line) or re.search(r"https?://|www\.", line, re.I):
            continue
        said.append(line)
    out["title"], out["office"] = (_cell(said[0]) if said else ""), (_cell(said[1]) if len(said) > 1 else "")
    return out


# ---- saved emails -------------------------------------------------------------------------------------

def _seen_path() -> str:
    return os.path.join(core.env.EUSTACE_HOME, SEEN_FILE)


def _load_seen() -> dict:
    if not _SEEN["loaded"] or _SEEN["path"] != _seen_path():
        try:
            with open(_seen_path(), "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        _SEEN.update(loaded=True, path=_seen_path(), entries=data if isinstance(data, dict) else {})
    return _SEEN["entries"]


def _mail_files(folder: str) -> list[str]:
    """The saved emails under a project folder, as full paths. Hidden folders and links are not looked in."""
    found = []
    for here, dirs, names in os.walk(folder):
        rel = os.path.relpath(here, folder)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        dirs[:] = sorted(d for d in dirs if not d.startswith((".", "~")) and not security.paths._is_link_or_junction(os.path.join(here, d))) if depth < MAIL_DEPTH else []
        found += [os.path.join(here, n) for n in sorted(names) if n.lower().endswith(".msg") and not n.startswith(("~", "."))]
    return found


def _pair(who) -> list[str]:
    return [_cell(who[0]), who[1].strip().lower()[:254] if _MAIL_RE.fullmatch(who[1].strip()) else ""]


def _read_mail(folder: str, path: str) -> dict | None:
    """What one saved email says of people, or None when it is not to be read: it passes the checks read_file
    makes (protected paths, links out of the folder, PHI by name and by content) or it is left."""
    try:
        target, err = security.paths._resolve_model_path(path)
        if err or security.paths._is_sensitive_canon(target) or not security.guard._is_under(target, os.path.realpath(folder)) or security.paths._check_phi_guardrail(target):
            return None
        msg = toolset.emailpdf._read_msg_people(target)
        if security.paths._check_phi_guardrail(target, msg["subject"] + "\n" + msg["text"]):
            return None
        sender, to, cc = _pair(msg["from"]), [_pair(w) for w in msg["to"]], [_pair(w) for w in msg["cc"]]
        named = lambda who: name_parts(who[0]) if name_parts(who[0])["person"] else _from_address(who[1])
        parts = named(sender)
        parties = {named(w)["surname"].lower().split()[-1] for w in [sender, *to, *cc] if named(w)["person"]}
        return {"subject": _cell(msg["subject"]), "sent": msg["sent"].date().isoformat() if msg["sent"] else "", "from": sender, "to": to, "cc": cc,
                "sig": signature(msg["text"], parts["given"], parts["surname"]) if parts["person"] else {"title": "", "office": "", "phone": ""},
                "said": _said(msg["text"], parties)}
    except Exception:       # a file anyone can save into the folder: whatever is wrong with it, it is one email left out
        return None


def _mail(projects: list[dict]) -> tuple[list[dict], int]:
    """(what every saved email of the projects says of people, how many could not be read). Each has the
    project's number and name, and its path. An email is read once and again only when the file changes; what
    was read is kept in SEEN_FILE. Past MAX_MAIL files, the newest are the ones looked at."""
    files = []
    for p in projects:
        for path in _mail_files(p["folder"]):
            stamp = agent.board._stamp(path)
            if stamp:
                files.append((stamp, path, p))
    files.sort(key=lambda f: -f[0][0])
    seen, kept, out, unread, changed = _load_seen(), {}, [], 0, False
    for stamp, path, p in files[:MAX_MAIL]:
        key = os.path.normcase(os.path.abspath(path))
        old = seen.get(key)
        if isinstance(old, dict) and old.get("stamp") == stamp and (old.get("mail") is None or _is_mail(old.get("mail"))):
            mail = old["mail"]
        else:
            mail, changed = _read_mail(p["folder"], path), True
        kept[key] = {"stamp": stamp, "mail": mail}
        if mail is None:
            unread += 1
        else:
            out.append({**mail, "path": path, "project": p["number"], "project_name": p["name"]})
    if changed or set(kept) != set(seen):
        _SEEN["entries"] = kept
        try:
            core.config._write_json_atomic(_seen_path(), kept)
        except OSError:
            pass
    return out, unread


def _is_mail(mail) -> bool:
    """Whether what SEEN_FILE holds for an email has the shape _read_mail gives (the file is one anyone can edit)."""
    pair = lambda w: isinstance(w, list) and len(w) == 2 and all(isinstance(x, str) for x in w)
    return isinstance(mail, dict) and isinstance(mail.get("subject"), str) and isinstance(mail.get("sent"), str) and pair(mail.get("from")) \
        and all(isinstance(mail.get(k), list) and all(pair(w) for w in mail[k]) for k in ("to", "cc")) \
        and isinstance(mail.get("sig"), dict) and all(isinstance(mail["sig"].get(k), str) for k in ("title", "office", "phone")) \
        and isinstance(mail.get("said"), list) and all(isinstance(w, list) and len(w) == 3 and all(isinstance(x, str) for x in w) for w in mail["said"])


# ---- the file the user keeps --------------------------------------------------------------------------

def people_file() -> str:
    """Where PEOPLE_FILE is: in the first folder the user keeps projects in, or in Eustace's own folder when
    they have named none."""
    kept = agent.projects.projects_folders()
    return os.path.join(kept[0] if kept else core.env.EUSTACE_HOME, PEOPLE_FILE)


def _file_tables() -> tuple[dict, list, list] | str:
    """(the facts at the top, the lines before the first table, the tables) of PEOPLE_FILE, empty when there is
    no file yet; or why it cannot be read."""
    path = people_file()
    if not os.path.isfile(path):
        return {}, [], []
    raw = toolset.textio._read_bytes_or_none(path)
    decoded = toolset.textio._decode_exact(raw) if raw is not None else None
    if decoded is None:
        return f"{PEOPLE_FILE} is not a text file"
    try:
        return toolset.project._pf_parse(decoded[0])
    except ValueError as e:
        return f"{PEOPLE_FILE} cannot be read: {e}"


def _rows(tables: list, title: str, headers: tuple) -> list[dict]:
    """The rows of one table of PEOPLE_FILE, each as {header: cell} for the headers it has."""
    t = agent.memory._table(tables, title)
    if t is None:
        return []
    cols = {h: t.col(h) for h in headers}
    return [{h: agent.projects._cell(row[i])[:OWN_CELL].rstrip() if i is not None else "" for h, i in cols.items()} for row in t.rows]


def _edit_file(edit) -> str:
    """Eustace's own write to PEOPLE_FILE, for something the user typed. edit(tables) changes its tables and
    returns "" or why it will not. Returns "" when the file is saved (or already says it), else why not."""
    path, err = security.paths._guard_write(people_file())
    if err:
        return err
    before = toolset.textio._read_bytes_or_none(path) if os.path.isfile(path) else None
    old_text, enc = "", "utf-8"
    if before is not None:
        decoded = toolset.textio._decode_exact(before)
        if decoded is None:
            return f"{PEOPLE_FILE} is not a text file"
        old_text, enc = decoded
    try:
        meta, preamble, tables = toolset.project._pf_parse(old_text) if old_text else ({"kept_by": "you and Eustace"}, list(_FILE_HEAD), [])
    except ValueError as e:
        return f"{PEOPLE_FILE} cannot be read: {e}"
    said = edit(tables)
    if said:
        return said
    body = toolset.project._pf_render(meta, preamble, tables)
    if body == old_text.lstrip("\ufeff").replace("\r\n", "\n"):
        return ""
    if security.paths._check_phi_guardrail(path, body):
        return "the file would hold text that is not allowed in it"
    if (toolset.textio._read_bytes_or_none(path) if os.path.isfile(path) else None) != before:
        return f"{PEOPLE_FILE} was changed by someone else just now; nothing was saved"
    try:
        toolset.textio._swap_in(toolset.project._pf_bytes(old_text, body, enc), path)
    except (OSError, UnicodeEncodeError) as e:
        return f"{PEOPLE_FILE} could not be saved: {e}"
    security.paths.log_event("people_file_changed", folder=os.path.dirname(path))
    return ""


_FILE_HEAD = ("# People", "",
              "The people your projects involve, as you want them shown. Eustace finds people in the saved emails and trackers of",
              "your projects; what is written in this file wins over what it finds. Change it here, or with /people in Eustace.",
              "A blank cell leaves that detail to what Eustace finds.", "")


def _table(tables: list, title: str, headers: tuple):
    """The table of that name in PEOPLE_FILE, made when it is not there. A column it lacks is added at its end."""
    t = agent.memory._table(tables, title)
    if t is None:
        t = toolset.project._PfTable(title, list(headers))
        tables.append(t)
    for h in headers:
        if t.col(h) is None:
            t.headers.append(h)
            for row in t.rows:
                row.append("")
    return t


def _row_of(t, person: dict):
    """The row of PEOPLE_FILE's table that is this person: by address when the row has one, else by name."""
    mail, name = t.col("Email"), t.col("Name")
    for row in t.rows:
        if person["mail"] and mail is not None and row[mail].strip().lower() == person["mail"]:
            return row
    for row in t.rows:
        if name is not None and (mail is None or not row[mail].strip()) and _same_name(name_parts(row[name]), person):
            return row
    return None


def _same_name(parts: dict, person: dict) -> bool:
    if not parts["person"] or parts["surname"].lower() != person["surname"].lower():
        return False
    a, b = parts["given"].lower().rstrip("."), person["given"].lower().rstrip(".")
    return not a or not b or a == b or (min(len(a), len(b)) == 1 and a[0] == b[0]) or (a.split()[0] == b.split()[0] and (len(a.split()) == 1 or len(b.split()) == 1 or min(len(a.split()[1]), len(b.split()[1])) == 1))


def set_field(person: dict, header: str, value: str) -> str:
    """Keeps one detail of a person as the user gave it (header is one of PEOPLE_HEADERS; "" clears it), in
    their row of PEOPLE_FILE, which is made with their name and address when they have none. Returns "" or why not."""
    value = toolset.project._pf_text(" ".join(value.split()))[:160]

    def edit(tables):
        t = _table(tables, PEOPLE_TABLE, PEOPLE_HEADERS)
        row = _row_of(t, person)
        if row is None:
            row = [""] * len(t.headers)
            row[t.col("Name")], row[t.col("Email")] = toolset.project._pf_text(person["name"]), toolset.project._pf_text(person["mail"])
            t.rows.append(row)
        if header:
            row[t.col(header)] = value
        return ""
    return _edit_file(edit)


def confirm(person: dict) -> str:
    """Keeps a person as they are shown now: their row of PEOPLE_FILE gets every detail it does not have yet,
    so a later find changes none of them. Who they answer to is kept only when the user said it: a guess from
    titles is not made the user's word by a button that says nothing of it. Returns "" or why not."""
    shown = {"Name": person["name"], "Title": person["title"], "Office": person["office"], "Organization": person["org"] if not person["inside"] else "",
             "Reports to": person["reports_name"] if person["reports_sure"] else "", "Email": person["mail"], "Phone": person["phone"]}

    def edit(tables):
        t = _table(tables, PEOPLE_TABLE, PEOPLE_HEADERS)
        row = _row_of(t, person)
        if row is None:
            row = [""] * len(t.headers)
            t.rows.append(row)
        for header, value in shown.items():
            if not row[t.col(header)].strip():
                row[t.col(header)] = toolset.project._pf_text(value)
        return ""
    return _edit_file(edit)


def leave_out(person: dict, back: bool = False) -> str:
    """Stops listing someone (a newsletter's sender, a name that is not a person), by naming them in PEOPLE_FILE's
    table of those left out; back=True lists them again. Returns "" or why not."""
    def edit(tables):
        t = _table(tables, LEFT_OUT_TABLE, LEFT_OUT_HEADERS)
        row = _row_of(t, person)
        if back:
            if row is None:
                return "they are not among those left out"
            t.rows.remove(row)
        elif row is None:
            row = [""] * len(t.headers)
            row[t.col("Name")], row[t.col("Email")], row[t.col("Added")] = toolset.project._pf_text(person["name"]), toolset.project._pf_text(person["mail"]), f"{toolset.project._pf_today():%Y-%m-%d}"
            t.rows.append(row)
        return ""
    return _edit_file(edit)


def join(person: dict, other: dict) -> str:
    """Keeps the user's word that two entries are one person: `person` is from now on read as `other` (the one
    with an address stays when only one has it), in PEOPLE_FILE's SAME_TABLE. Returns "" or why not."""
    if person is other:
        return "that is the same entry"
    if person["mail"] and not other["mail"]:
        person, other = other, person
    def edit(tables):
        t = _table(tables, SAME_TABLE, SAME_HEADERS)
        cols = {h: t.col(h) for h in SAME_HEADERS}
        for row in t.rows:       # whoever was already read as the one folded in follows them
            if (person["mail"] and row[cols["Same as email"]].strip().lower() == person["mail"]) or (not person["mail"] and not row[cols["Same as email"]].strip() and row[cols["Same as"]].strip().lower() == person["name"].lower()):
                row[cols["Same as"]], row[cols["Same as email"]] = toolset.project._pf_text(other["name"]), toolset.project._pf_text(other["mail"])
        row = [""] * len(t.headers)
        row[cols["Name"]], row[cols["Email"]], row[cols["Same as"]], row[cols["Same as email"]] = (toolset.project._pf_text(v) for v in (person["name"], person["mail"], other["name"], other["mail"]))
        row[cols["Added"]] = f"{toolset.project._pf_today():%Y-%m-%d}"
        t.rows.append(row)
        return ""
    return _edit_file(edit)


def separate(same: dict) -> str:
    """Takes back one row of SAME_TABLE (an entry of find()'s "joined"): the two are read apart again."""
    def edit(tables):
        t = agent.memory._table(tables, SAME_TABLE)
        name, mail = (t.col("Name"), t.col("Email")) if t is not None else (None, None)
        for row in t.rows if t is not None and name is not None else []:
            if agent.projects._cell(row[name]) == same["Name"] and (mail is None or agent.projects._cell(row[mail]).lower() == same["Email"].lower()):
                t.rows.remove(row)
                return ""
        return "they are not among those joined"
    return _edit_file(edit)


# ---- everyone -----------------------------------------------------------------------------------------

def _new(parts: dict, mail: str, shown: str) -> dict:
    name = " ".join(filter(None, [parts["given"], parts["surname"]])) if parts["person"] else _cell(shown or mail)
    return {"name": name, "given": parts["given"], "surname": parts["surname"], "mail": mail, "box": not parts["person"],
            "from": 0, "to": 0, "cc": 0, "last": "", "emails": [], "projects": {}, "contact": False, "named": [], "waiting": [], "yours": [], "away": [], "row": None,
            # what each place says of them, before any of it is believed (_settle):
            "book": {},                             # what the address book adds to their name, with the day of the last email that carried it
            "noted": collections.Counter(),         # where a tracker cell or an email's text says they sit, in brackets after their name
            "styles": {},                           # forms of address seen in front of their name: {word: [how much it counts, the last day seen]}
            "titles": collections.Counter(), "offices": collections.Counter(), "phones": collections.Counter(),      # their own signature block
            "title_last": {},                       # the day each of those titles was last signed with
            "orgs": collections.Counter(), "org_in": {}, "roles": {}, "jobs": collections.Counter()}                 # a tracker's row for them


class _Found:
    """The people found so far, and the way a new sighting is matched to one of them: by address first, then by
    name when exactly one person found goes by it."""

    def __init__(self, same: list[dict] = ()):
        self.all, self.by_mail, self.styles = [], {}, frozenset()
        self.same = list(same)       # the user's word that two names are one person (SAME_TABLE)
        self.unclear = []            # after person() found nobody: the people a bare surname could have been

    def known_as(self, shown: str, mail: str) -> dict | None:
        """The SAME_TABLE row a sighting falls under: by its address, else (with no address) by its whole name."""
        if mail:
            return next((s for s in self.same if s["Email"].lower() == mail), None)
        parts = name_parts(shown, self.styles)
        if not parts["person"] or not parts["given"]:
            return None
        for s in self.same:
            theirs = name_parts(s["Name"], self.styles)
            if not s["Email"] and theirs["person"] and (theirs["given"].lower(), theirs["surname"].lower()) == (parts["given"].lower(), parts["surname"].lower()):
                return s
        return None

    def person(self, shown: str, mail: str = "", make: bool = True, book: bool = False, when: str = "", project: int | None = None) -> dict | None:
        """The person a name (and an address) is, made when there is none yet. What else the name carries is kept
        as it is met: a form of address in front, and what follows it (the address book's addition when `book`,
        sent on the day `when`; else a note of where they sit). A name with no day is from a tracker or a
        document, which is kept up to date: it counts as the latest word on how someone is addressed."""
        self.unclear = []
        mail = mail.strip().lower()
        same = self.known_as(shown, mail)
        if same is not None:
            shown, mail = same["Same as"], same["Same as email"].lower() if _MAIL_RE.fullmatch(same["Same as email"]) else ""
        parts = name_parts(shown, self.styles)
        p = self._person(parts, shown, mail, make, project)
        if p is not None and not p["box"]:
            if parts["rest"] and book:
                p["book"][parts["rest"]] = max(p["book"].get(parts["rest"], ""), when)
            elif parts["rest"]:
                p["noted"][parts["rest"]] += 1
            if parts["style"]:
                _style(p, parts["style"], 3, when if book else LATEST)
        return p

    def _person(self, parts: dict, shown: str, mail: str, make: bool, project: int | None = None) -> dict | None:
        if mail and mail in self.by_mail:
            return self.by_mail[mail]
        if not parts["person"] and mail:
            parts = _from_address(mail) if not shown.strip() or "@" in shown else parts
        if parts["person"]:
            same = [p for p in self.all if not p["box"] and _same_name(parts, p) and (not mail or not p["mail"])]
            exact = [p for p in same if p["given"] and parts["given"] and p["given"].lower() == parts["given"].lower()] or same
            if len(exact) > 1 and not mail and len([p for p in exact if not p['mail']]) == 1:
                exact = [p for p in exact if not p['mail']]
            if len(exact) > 1 and not mail and project is not None and len([p for p in exact if project in p["projects"]]) == 1:
                exact = [p for p in exact if project in p["projects"]]       # "Mr. Greer" in a project's tracker is the Greer on that project
            if len(exact) == 1:
                p = exact[0]
                if mail:
                    p["mail"] = mail
                    self.by_mail[mail] = p
                if len(parts["given"]) > len(p["given"]):
                    p["given"], p["name"] = parts["given"], f"{parts['given']} {p['surname']}"
                return p
            if same and not mail and not parts["given"]:
                self.unclear = same
                return None       # a surname two people share says nothing of which one
        elif not mail:
            flat = agent.filing._flat(shown)
            for p in self.all:
                if p["box"] and agent.filing._flat(p["name"]) == flat:
                    return p
        if not make or not (parts["person"] or mail or shown.strip()):
            return None
        p = _new(parts, mail, shown)
        self.all.append(p)
        if mail:
            self.by_mail[mail] = p
        return p


def _best(counter: collections.Counter) -> str:
    return max(counter, key=lambda k: (counter[k], len(k)), default="")


def _signed(p: dict) -> str:
    """The title someone signs with: the one signed with most lately among those seen twice or more (a move to a
    new job shows after two emails, and one misread signature never replaces many good ones), else the commonest."""
    twice = [t for t, n in p["titles"].items() if n >= 2 and t in p["title_last"]]
    return max(twice, key=lambda t: (p["title_last"][t], p["titles"][t]), default="") or _best(p["titles"])


def _phone(seen: collections.Counter) -> str:
    """The phone number most often given, as its fullest writing: "DSN 555-0126" in a signature and "555-0126"
    in a tracker are one number, counted together and shown with its label."""
    by = collections.defaultdict(list)
    for text in seen:
        by["".join(ch for ch in text if ch.isdigit())[-10:]].append(text)
    forms = max(by.values(), key=lambda forms: (sum(seen[f] for f in forms), max(map(len, forms))), default=[])
    return max(forms, key=lambda f: (len(f), seen[f]), default="")


def _tokens(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w != "and"]


def _style(p: dict, word: str, counts: int, when: str) -> None:
    seen = p["styles"].setdefault(_cell(word), [0, ""])
    seen[0], seen[1] = seen[0] + counts, max(seen[1], when)


def _job(text: str) -> str:
    """What a tracker's words on someone open with, when that reads as a title: "Budget analyst. Funding
    requests go to her." gives Budget analyst, and "Estimator for the quote" Estimator."""
    first = re.split(r"[.;:](?:\s|$)|\s[-–]\s|\sfor\s", text.strip(), maxsplit=1)[0].strip()
    if first.lower().split()[:1] and first.lower().split()[0] in _NOT_JOBS or first.lower() in ("tbd", "tba", "n/a", "na", "none"):
        return ""       # "Out until Jan 5", "Call after 3 pm", "See Dana", "TBD" are notes on someone
    return _cell(first) if 3 <= len(first) <= JOB_CHARS and len(first.split()) <= 6 else ""


def _agree(a: str, b: str) -> bool:
    """Whether two ways of writing where someone sits are one place: the same words, one the start or the end
    of the other ("Purchasing" and "Finance / Purchasing"), or one the initials of the other's words ("FM" and
    "Facilities Management")."""
    x, y = sorted((_tokens(a), _tokens(b)), key=len)
    if not x:
        return False
    if y[:len(x)] == x or y[-len(x):] == x:
        return True
    for long, short in ((a, _tokens(b)), (b, _tokens(a))):
        words = [w for w in re.findall(r"[A-Za-z]+", re.sub(r"\(.*?\)", " ", long)) if w[0].isupper()]
        if len(words) >= 2 and "".join(w[0] for w in words).lower() in short:
            return True
    return False


def _ends(tail: str, office: str) -> bool:
    parts = _tokens(office)
    return bool(parts) and _tokens(tail)[-len(parts):] == parts


def _tail_office(tail: str, known: list[str], fillers: set[str]) -> str:
    """The office in what an address book adds to a name. An office already known from elsewhere (`known`)
    that the addition ends with is the office, the longest such. Else it is what follows the last word that
    most people's additions share (`fillers`: an employer's name, a kind of staff), or all of it; and where
    that has a known office in it, the office starts there: "Insp 4 Finance/Payables" is Finance/Payables."""
    whole = max((k for k in known if _ends(tail, k)), key=lambda k: (len(_tokens(k)), k), default="")
    if whole:
        return whole
    words = tail.split()
    words = words[max((n for n, w in enumerate(words) if w.lower() in fillers), default=-1) + 1:]
    low = [(t, n) for n, w in enumerate(words) for t in _tokens(w)]      # each word's parts, with the word they are of
    held = None
    for k in known:
        parts = _tokens(k)
        at = next((n for n in range(len(low) - len(parts) + 1) if [t for t, _ in low[n:n + len(parts)]] == parts), None) if parts else None
        if at is not None and (held is None or (len(parts), k) > (len(held[1]), held[2])):
            held = (at, parts, k)
    return _cell(" ".join(words[low[held[0]][1]:] if held else words))


def _mentions(people: list[dict], mail: list[dict]):
    """Each time an email's text speaks of one of the people by a word and their surname: (the person, the
    word, the day, what followed in brackets). A surname two of the people share says nothing of which one,
    and a person's own given name in front of their surname is their name."""
    by = collections.defaultdict(list)
    for p in people:
        if not p["box"] and p["surname"]:
            by[p["surname"].lower().split()[-1]].append(p)
    for m in mail:
        for word, surname, noted in m["said"]:
            who = by.get(surname.lower(), [])
            if len(who) == 1 and word.lower().strip(".") not in {w.lower().strip(".") for w in who[0]["given"].split()}:
                yield who[0], word, m["sent"], noted


def _style_words(people: list[dict], mail: list[dict]) -> frozenset:
    """The words that are forms of address here, lower case with no full stop: the usual ones, the ones met in
    front of a name in a tracker or an address book, and any word that some email's text puts in front of a
    person's surname while the address book puts it after that same person's name. Nothing is assumed of
    which words those are: "Thanks Jordan" proves nothing, since no address book calls Jordan "Thanks"."""
    words = set(agent.filing._TITLES)
    for p in people:
        words.update(w.lower().strip(".") for w in p["styles"])
    for p, word, _, _ in _mentions(people, mail):
        if any(word.lower().strip(".") in (w.lower().strip(".") for w in tail.split()) for tail in p["book"]):
            words.add(word.lower().strip("."))
    return frozenset(words)


def _read_together(people: list[dict], mail: list[dict]) -> frozenset:
    """What only shows once everyone is found. Each person gets "style", how they are addressed (the latest
    form of address on record for them, since that can change), and "tails", the offices the address book's
    additions to their name give; and an office an email's text notes after someone's name counts for them
    when it is an office known from elsewhere (brackets after a name hold all sorts of things). Returns the
    words that are forms of address (_style_words)."""
    known = {text for p in people for text in [*p["offices"], *p["orgs"], *p["noted"], (p["row"] or {}).get("Office", "")] if text}
    words = _style_words(people, mail)
    tailed = [p for p in people if p["book"]]
    shared = collections.Counter(w for p in tailed for w in {w.lower() for tail in p["book"] for w in tail.split()})
    opens = {_tokens(k)[0] for p in tailed for tail in p["book"] for k in known if _ends(tail, k)}      # a word a known office starts with is part of offices
    fillers = {w for w, n in shared.items() if n >= 3 and 2 * n >= len(tailed) and not set(_tokens(w)[:1]) & opens}
    for p in people:
        p["tails"] = collections.Counter()
        for tail, when in p["book"].items():
            office = _tail_office(tail, sorted(known), fillers)
            if office:
                p["tails"][office] += 1
            for w in tail.split():
                if w.lower().strip(".") in words and _STYLE_RE.fullmatch(w):
                    _style(p, w, 2, when)
                    break
    known |= {text for p in people for text in p["tails"]}
    solid = {text for p in people for text in [*p["offices"], *p["orgs"], *p["tails"], (p["row"] or {}).get("Office", "")] if text}
    shared = collections.Counter(agent.filing._flat(text) for p in people for text in p["noted"])
    for p in people:        # a note after a name is an office when it is one known from elsewhere, or two people carry it
        for text in [t for t in p["noted"] if shared[agent.filing._flat(t)] < 2 and not any(_agree(t, k) for k in solid)]:
            del p["noted"][text]
    for p, word, when, noted in _mentions(people, mail):
        if word.lower().strip(".") in words:
            _style(p, word, 1, when)
            if noted and any(_agree(noted, k) for k in known):
                p["noted"][noted] += 1
    for p in people:
        by_word = collections.defaultdict(list)
        for word, (counts, when) in p["styles"].items():
            by_word[word.lower().strip(".")].append((counts, when, word))
        latest = max(by_word.values(), key=lambda seen: (max(w for _, w, _ in seen), sum(c for c, _, _ in seen)), default=[])
        p["style"] = max(latest, default=(0, "", ""))[2]
    return words


def _office(p: dict, tracker: bool) -> tuple[str, dict | None]:
    """Where a person sits, from everything that says so: (the office, what is on record against it or None).
    Each way an office is written counts by where it was seen (WEIGHTS); ways of writing one place count
    together (_agree); the place that counts most is theirs, and between two that count the same the one the
    emails give, since a tracker is written from them. A tracker's organization column is read as an office
    only for someone in the user's own organization (`tracker`). When a tracker alone names one place and the
    emails another, and the one not chosen counts CONTEST or more, it is returned too: {"other", "tracker":
    whether it is the tracker's}. An office is shown as a tracker or the address book writes it, where one does."""
    said = []
    for kind, seen in (("tracker", p["orgs"] if tracker else {}), ("book", p["tails"]), ("signature", p["offices"]), ("noted", p["noted"])):
        each, most = WEIGHTS[kind]
        total = each * sum(seen.values())
        said += [(text, each * n * min(1, most / total), kind) for text, n in seen.items() if _tokens(text)]       # "--" names no office
    places = []
    for text, counts, kind in sorted(said, key=lambda c: (-len(_tokens(c[0])), c[0])):
        place = next((g for g in places if any(_agree(text, t) for t in g["as"])), None)
        if place is None:
            place = {"as": collections.Counter(), "counts": 0, "kinds": set(), "kept": set()}
            places.append(place)
        place["as"][text] += counts
        place["kept"] |= {text} if kind in ("tracker", "book") else set()
        place["counts"] += counts
        place["kinds"].add(kind)
    if not places:
        return "", None
    only_tracker = lambda g: g["kinds"] == {"tracker"}
    name = lambda g: max(g["as"], key=lambda t: (t in g["kept"], g["as"][t], len(_tokens(t)), t))       # as a record has it, before as a signature spells it out
    places.sort(key=lambda g: (-round(g["counts"], 6), -len(g["kinds"]), only_tracker(g), name(g)))
    other = next((g for g in places[1:] if g["counts"] >= CONTEST and only_tracker(g) != only_tracker(places[0])), None)
    return name(places[0]), ({"other": name(other), "tracker": only_tracker(other)} if other else None)


def _same_offices(people: list[dict]) -> None:
    """One office that people write two ways is one box in the chart: where one way ends the other ("Purchasing"
    and "Finance / Purchasing"), everyone in it gets the way most of them have it. What the user wrote stands."""
    inside = [p for p in people if p["inside"] and p["office"]]
    said = {p["office"] for p in inside if (p["row"] or {}).get("Office")}
    forms = collections.Counter(p["office"] for p in inside)
    heads, to = [], {}
    for form in sorted(forms, key=lambda f: (f not in said, -forms[f], len(f), f)):
        mine = _tokens(form)
        ends = lambda other: bool(mine and other) and (mine[-len(other):] == other or other[-len(mine):] == mine)
        to[form] = next((h for h in heads if ends(_tokens(h)) and (_tokens(h) == mine or re.search(r'[/\-–(]', h + form))), form)
        if to[form] == form:
            heads.append(form)
    for p in inside:
        if not (p["row"] or {}).get("Office"):
            p["office"] = to[p["office"]]


def _domain(mail: str) -> str:
    host = mail.rpartition("@")[2]
    return "" if host in PUBLIC_MAIL else host


def _rank(title: str) -> int:
    low = title.lower()
    return next((len(_HEADS) - n for n, words in enumerate(_HEADS) if any(re.search(rf"\b{re.escape(w)}\b", low) for w in words)), 0)


def role_of(person: dict, project: int) -> str:
    """The part a person plays in one project, as one of ROLE_ORDER. What the project's own tracker says of them
    comes before their title, which is the same in every project; a word of ROLES counts where a word starts
    with it ("lead" in Team Lead and Leader, not in Misleading)."""
    for said in (person["roles"].get(project, "").lower(), person["title"].lower()):
        for label, words in ROLES:
            if any(re.search(rf"\b{re.escape(w)}", said) for w in words) and not (label == "Implementation" and not person["inside"] and person["org"]):
                return label
    if not person["inside"] and person["org"]:
        return VENDOR_ROLE
    return INFORMED_ROLE if person["cc"] > person["from"] + person["to"] else OTHER_ROLE


def find(day: date | None = None) -> dict:
    """Everyone the user's projects involve. {"people": each person, in the order chart() shows them, with their
    number there, each put together from everything found ("style" how they are addressed, "title", "office",
    "org", "conflict" an office on record against the one shown, "check" what is the user's to settle); "me": the user's own entry or None; "home": the user's organization as its mail domain;
    "file": where PEOPLE_FILE is; "problem": why that file could not be read, or ""; "mail": saved emails read;
    "unread": saved emails that could not be; "left_out": how many people the user had left out, and "gone": those
    people; "projects": the projects looked in}. One caller at a time: a view asks from its own threads while the session may be asking too."""
    with _LOCK:
        return _find(day or toolset.project._pf_today())


def _find(day: date) -> dict:
    projects = []
    for number, p in enumerate(agent.projects.find_projects()[0], start=1):
        projects.append({**p, "number": number})
    names = {p["number"]: p["name"] for p in projects}
    mail, unread = _mail(projects)
    tables = _file_tables()      # what the user has said: who is the same person first, the rest once everyone is found
    problem, tables = (tables, []) if isinstance(tables, str) else ("", tables[2])
    joined = [s for s in _rows(tables, SAME_TABLE, SAME_HEADERS) if s["Same as"] and (s["Name"] or s["Email"])]
    found = _Found(joined)
    unplaced = []                # open actions whose holder is a surname two people on the project share
    sightings = []       # with an address first, so a bare name later meets the person it belongs to
    for m in mail:
        for how in ("from", "to", "cc"):
            for shown, addr in ([m["from"]] if how == "from" else m[how]):
                sightings.append((0 if addr else 1, how, shown, addr, m))
    for _, how, shown, addr, m in sorted(sightings, key=lambda s: s[0]):
        p = found.person(shown, addr, book=True, when=m["sent"])
        if p is None:
            continue
        p[how] += 1
        p["projects"].setdefault(m["project"], names[m["project"]])
        p["last"] = max(p["last"], m["sent"])
        p["emails"].append({"sent": m["sent"], "subject": m["subject"], "how": how, "path": m["path"], "project": m["project_name"]})
        if how == "from":
            for kind, key in (("titles", "title"), ("offices", "office"), ("phones", "phone")):
                if m["sig"][key]:
                    p[kind][m["sig"][key]] += 1
            if m["sig"]["title"]:
                p["title_last"][m["sig"]["title"]] = max(p["title_last"].get(m["sig"]["title"], ""), m["sent"])

    found.styles = _style_words(found.all, mail)       # so a tracker's "Capt Mara Lindqvist" is Mara Lindqvist, as the emails have her
    for proj in projects:
        facts = agent.projects._facts(proj["folder"]) if proj["record"] else ""
        if not isinstance(facts, dict):
            continue
        chats = toolset.tracker._xl_norm(toolset.project.PF_CHATS)
        for t in facts["tables"]:
            if toolset.tracker._xl_norm(t.title) == chats:
                continue
            words = lambda h: re.findall(r"[a-z0-9]+", h.lower())
            if any(w in t.title.lower() for w in agent.filing._PEOPLE_TABLES):      # a table of contacts: a name, and what the tracker says of them
                who = next((i for group in (("name",), ("contact", "poc", "who")) for i, h in enumerate(t.headers) if any(w in words(h) for w in group)), None)
                col = lambda group, not_col=who: next((i for i, h in enumerate(t.headers) if i != not_col and any(w in words(h) for w in group)), None)
                org, role, reach = col(_ORG_COLS), col(_ROLE_COLS), col(_REACH_COLS)
                for row in t.rows if who is not None else []:
                    addr = _MAIL_RE.search(" ".join(row))
                    if not addr and not name_parts(row[who], found.styles)["person"]:
                        continue        # "Vendor POC", "Help Desk": with no address it is neither a person nor a mailbox to write to
                    p = found.person(row[who], addr.group(0) if addr else "", project=proj["number"])
                    if p is None:
                        continue
                    p["contact"] = True
                    p["projects"].setdefault(proj["number"], proj["name"])
                    if org is not None and row[org].strip():
                        p["orgs"][_cell(row[org])] += 1
                        p["org_in"].setdefault(_cell(row[org]), proj["name"])
                    if role is not None and row[role].strip():
                        p["roles"][proj["number"]] = _cell(row[role])
                        p["jobs"][_job(row[role])] += 1
                    phone = _PHONE_RE.search(_MAIL_RE.sub(" ", row[reach])) if reach is not None else None
                    if phone and sum(ch.isdigit() for ch in phone.group(0)) >= 7:
                        p["phones"][_cell(phone.group(0))] += 1
            else:
                for i in (i for i, h in enumerate(t.headers) if any(w in words(h) for w in agent.filing._PEOPLE_COLS)):
                    for row in t.rows:
                        p = found.person(row[i], project=proj["number"]) if agent.filing._surname(row[i]) else None
                        if p is not None:
                            p["projects"].setdefault(proj["number"], proj["name"])
        for a in facts["actions"]:
            p = found.person(a["who"], make=False, project=proj["number"]) if agent.filing._surname(a["who"]) else None
            action = {"project": proj["name"], "number": proj["number"], "id": _cell(a["id"]), "task": _cell(a["task"]), "due": _cell(a["due"]), "overdue": a["overdue"]}
            if p is not None:
                p["yours" if a["mine"] else "waiting"].append(action)
            elif found.unclear:      # not dropped without a word: shown for the user to name the one meant
                unplaced.append({**action, "who": _cell(a["who"]), "could": list(found.unclear)})

    for item in agent.connections.items():
        for c in item["claims"]:
            if c["k"] == "away" and agent.filing._surname(c["who"]) and c["to"] >= day.isoformat():
                p = found.person(c["who"], make=False)
                if p is not None:
                    p["away"].append({"from": c["from"], "to": c["to"], "why": _cell(c["why"]), "project": item["project"], "title": _cell(item["title"])})
    for proj in projects:
        for doc, entry in sorted(agent.connections._kept(proj["folder"]).items()) if proj["record"] else []:
            read = agent.connections.checked(json.dumps(entry["facts"]))
            for shown in (read or {}).get("people", []):
                parts = name_parts(shown)
                if parts["person"] and parts["given"]:        # a document that names someone in full
                    p = found.person(shown)
                    if p is not None:
                        p["projects"].setdefault(proj["number"], proj["name"])
                        p["named"].append(_cell(read["title"] or os.path.basename(doc)))

    rows = _rows(tables, PEOPLE_TABLE, PEOPLE_HEADERS)
    for row in rows:
        address = row["Email"] if _MAIL_RE.fullmatch(row["Email"]) else ""
        if found.known_as(row["Name"], address.lower()) is not None:
            continue        # a row kept for a name that has since been said to be someone else: that person's own row stands
        p = found.person(row["Name"], address)
        if p is not None:
            p["row"] = row
    out_rows = _rows(tables, LEFT_OUT_TABLE, LEFT_OUT_HEADERS)
    gone = [p for row in out_rows if (p := found.person(row["Name"], row["Email"] if _MAIL_RE.fullmatch(row["Email"]) else "", make=False)) is not None]
    people = [p for p in found.all if not any(p is g for g in gone)]
    unplaced = [{**u, "could": [p["name"] for p in u["could"] if any(p is q for q in people)]} for u in unplaced]

    styles = _read_together(people, mail)
    me = _me(people, len(mail))
    home = _domain(me["mail"]) if me and me["mail"] else _best(collections.Counter(_domain(p["mail"]) for p in people if p["mail"] and _domain(p["mail"])))
    for p in people:
        _settle(p, home, me, styles)
    offices = {agent.filing._flat(p["office"]) for p in people if p["inside"] and p["office"]}
    for p in people:        # someone with no address is placed by what a tracker calls their organization
        if p["inside"] is None:
            said = (p["row"] or {}).get("Organization", "")
            text = said or _best(p["orgs"])
            if said and home and agent.filing._flat(said) == agent.filing._flat(home):
                p["inside"], p["org"] = True, home
            elif text and agent.filing._flat(text) in offices and not said:
                p["inside"], p["office"], p["org"] = True, p["office"] or text, home
            elif text:
                p["inside"], p["org"] = False, text
    _same_offices(people)
    _reports(people)
    for p in people:
        if p["conflict"]:
            theirs = p["conflict"]["other"] if p["conflict"]["tracker"] else p["office"]       # the office as the tracker has it
            p["conflict"].update(shown=p["office"], project=next((name for text, name in p["org_in"].items() if _agree(text, theirs)), ""))
        p["check"] = _check(p)
        p["roles_in"] = {number: role_of(p, number) for number in p["projects"]}
        p["emails"].sort(key=lambda e: e["sent"], reverse=True)
        p["away"].sort(key=lambda a: a["from"])
    ordered = [p for group in chart(people, home) for office in group["offices"] for p in office["people"]]
    for n, p in enumerate(ordered, start=1):
        p["number"] = n
    return {"people": ordered, "me": me, "home": home, "home_name": _cell(str(core.config._read_config().get(ORG_KEY) or "")), "file": people_file(), "problem": problem, "mail": len(mail), "unread": unread,
            "joined": joined, "unplaced": [u for u in unplaced if u["could"]], "left_out": len(gone), "gone": gone, "projects": [{"number": p["number"], "name": p["name"]} for p in projects]}


def _me(people: list[dict], emails: int) -> dict | None:
    """Which of the people is the user: the one config.json names, else the one who is on at least ME_SHARE of
    the saved emails and on more of them than anyone else (the emails are the user's own)."""
    said = core.config._read_config().get(ME_KEY)
    if isinstance(said, str) and said.strip():
        said = said.strip().lower()
        for p in people:
            if p["mail"] == said or p["name"].lower() == said:
                return p
    counted = sorted(((p["from"] + p["to"] + p["cc"], n) for n, p in enumerate(people) if not p["box"]), reverse=True)
    if counted and counted[0][0] >= max(2, emails * ME_SHARE) and (len(counted) == 1 or counted[0][0] > counted[1][0]):
        return people[counted[0][1]]
    return None


def _settle(p: dict, home: str, me: dict | None, styles: frozenset = frozenset()) -> None:
    """A person's details. What the user wrote of them stands; the rest is settled from everything found: a
    title from their signature, else from what a tracker says of them; an office as _office works it out, with
    "conflict" for an office on record against it."""
    row = p["row"] or {}
    p["me"] = p is me
    if row.get("Name"):
        parts = name_parts(row["Name"], styles)
        p["box"] = False
        if parts["person"]:
            p["name"], p["given"], p["surname"], p["box"] = " ".join(filter(None, [parts["given"], parts["surname"]])), parts["given"], parts["surname"], False
            p["style"] = parts["style"] or p["style"]
    p["title"] = row.get("Title") or _signed(p) or _best(collections.Counter({job: n for job, n in p["jobs"].items() if job}))
    p["phone"] = row.get("Phone") or _phone(p["phones"])
    p["notes"] = row.get("Notes", "")
    p["reports_said"] = row.get("Reports to", "")
    domain = _domain(p["mail"])
    p["inside"] = (domain == home) if domain and home else None
    p["conflict"] = None
    if p["inside"] is False:
        p["org"] = row.get("Organization") or _best(p["orgs"]) or _best(p["offices"]) or domain
        p["office"] = row.get("Office", "")
    else:
        p["org"] = row.get("Organization") or (home if p["inside"] else "")
        p["office"], p["conflict"] = (row["Office"], None) if row.get("Office") else _office(p, tracker=bool(p["inside"]))
        if row.get("Organization") and home and agent.filing._flat(row["Organization"]) != agent.filing._flat(home) and p["inside"] is None:
            p["inside"] = False
    head, comma, tail = p["title"].rpartition(",")
    if comma and head.strip() and p["office"] and len(agent.filing._flat(tail)) >= 3 and agent.filing._flat(tail) in agent.filing._flat(p["office"]) and not row.get("Title"):
        p["title"] = head.strip()       # "Buyer, Purchasing" in the Purchasing office is a Buyer
    p["confirmed"] = bool(p["row"])


def _reports(people: list[dict]) -> None:
    """Who each person answers to: who the user said, else a guess, marked as one ("reports_sure" False): in an
    office where one person's title outranks the others' (a director, a manager, a lead), the others answer to
    them. Nothing is guessed from one office to another."""
    for p in people:
        p["reports_to"], p["reports_name"], p["reports_sure"] = None, "", False
    for p in people:
        if p["reports_said"]:
            parts = name_parts(p["reports_said"])
            boss = next((q for q in people if q is not p and parts["person"] and _same_name(parts, q)), None)
            p["reports_to"], p["reports_name"], p["reports_sure"] = boss, boss["name"] if boss else p["reports_said"], True
    groups = collections.defaultdict(list)
    for p in people:
        if not p["box"] and p["office"] and p["inside"] is not None:
            groups[(agent.filing._flat(p["org"]), agent.filing._flat(p["office"]))].append(p)
    for members in groups.values():
        ranked = sorted(members, key=lambda p: -_rank(p["title"]))
        if len(ranked) >= 2 and _rank(ranked[0]["title"]) > _rank(ranked[1]["title"]):
            for p in ranked[1:]:
                if not p["reports_sure"] and ranked[0]["reports_to"] is not p:
                    p["reports_to"], p["reports_name"] = ranked[0], ranked[0]["name"]


def _check(p: dict) -> str:
    """What about a person is the user's to settle, as a few words, or "" when nothing is: two offices on
    record for them, or an open action held by someone with no organization or no office. Each is something
    the user can put right in one step."""
    if p["box"] or p["me"]:
        return ""
    if p["conflict"]:
        where = f"The tracker for {p['conflict']['project']}" if p["conflict"]["project"] else "A tracker"
        return f"{where} gives the office as {p['conflict']['other']}" if p["conflict"]["tracker"] else f"{where} gives the office as {p['office']}, the emails as {p['conflict']['other']}"
    if p["confirmed"] or not (p["waiting"] or p["yours"]):
        return ""       # someone only ever copied sits under "Office not known" with no mark: there is nothing waiting on knowing
    if p["inside"] is None:
        return "Organization not known"
    if p["inside"] and not p["office"]:
        return "Office not known"
    return ""


def chart(people: list[dict], home: str) -> list[dict]:
    """The people as an organization chart: [{"org", "inside", "offices": [{"office", "people"}]}], the user's
    own organization first, then the others by how many people each has, then those not placed, then shared
    mailboxes. In an office, someone others answer to comes first, each of those after them ("depth" 1)."""
    groups = {}
    for p in people:
        if p["box"]:
            key, org, inside, office = "~2", MAILBOXES, None, ""
        elif p["inside"] is None:
            key, org, inside, office = "~1", NOT_PLACED, None, ""
        else:
            org = p["org"] or home
            key, inside, office = ("0" if p["inside"] else "1") + agent.filing._flat(org), p["inside"], p["office"]
        g = groups.setdefault(key, {"org": org, "inside": inside, "offices": {}, "names": collections.Counter()})
        g["names"][org] += 1
        o = g["offices"].setdefault(agent.filing._flat(office), {"office": office, "people": [], "names": collections.Counter()})
        o["names"][office] += 1
        o["people"].append(p)
    out = []
    for key in sorted(groups, key=lambda k: (k[0], -sum(len(o["people"]) for o in groups[k]["offices"].values()), k)):
        g = groups[key]
        offices = []
        for flat in sorted(g["offices"], key=lambda f: (not any(p["me"] for p in g["offices"][f]["people"]) if f else 2, f)):
            o = g["offices"][flat]
            members, placed = sorted(o["people"], key=lambda p: (-_rank(p["title"]), p["surname"].lower(), p["name"].lower())), []
            for p in members:
                p["depth"] = 0
            for p in members:
                if p in placed or (p["reports_to"] in members and p["reports_to"] is not p):
                    continue
                placed.append(p)
                for q in members:
                    if q["reports_to"] is p and q not in placed:
                        q["depth"] = 1
                        placed.append(q)
            placed += [p for p in members if p not in placed]
            offices.append({"office": _best(o["names"]), "people": placed})
        out.append({"org": _best(g["names"]), "inside": g["inside"], "offices": offices})
    return out


def by_project(found: dict) -> list[dict]:
    """The same people by project: [{"number", "name", "roles": [(one of ROLE_ORDER, its people)]}], each
    project's roles in ROLE_ORDER. The user is not listed under their own projects."""
    out = []
    for proj in found["projects"]:
        members = [p for p in found["people"] if proj["number"] in p["projects"] and not p["me"] and not p["box"]]
        roles = [(label, [p for p in members if p["roles_in"][proj["number"]] == label]) for label in ROLE_ORDER]
        if members:
            out.append({**proj, "roles": [(label, who) for label, who in roles if who]})
    return out


def pick(found: dict, typed: str) -> dict | str:
    """The person asked for, by their number in the list, their address, or words of their name; or what to say."""
    typed = typed.strip().strip("\"'").strip()
    people = found["people"]
    if typed.isdigit():
        return people[int(typed) - 1] if 1 <= int(typed) <= len(people) else f"There is no person {typed} in the list. /people lists them."
    if "@" in typed and " " not in typed:         # an address names one person whatever the list's numbers are now (the window sends it)
        return next((p for p in people if p["mail"] == typed.lower()), f"Nobody found has the address {typed}. /people lists them.")
    styles = {p["style"].lower().strip(".") for p in people if p["style"]}
    words = [w for w in typed.lower().split() if w.strip(".") not in styles] or typed.lower().split()      # "mr. greer" is greer
    typed = " ".join(words)
    exact = [p for p in people if p["name"].lower() == typed.lower()]
    close = exact or [p for p in people if words and all(w in p["name"].lower().split() for w in words)] or [p for p in people if words and all(w in p["name"].lower() for w in words)]
    if len(close) == 1:
        return close[0]
    if not close:
        return f"Nobody's name has '{typed}' in it. /people lists them."
    return f"{len(close)} people match '{typed}': {', '.join(p['name'] for p in close[:6])}. Type more of the name, or the number."
