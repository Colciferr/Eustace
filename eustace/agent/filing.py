"""Filing: a project's unfiled files, and which project an email most likely belongs to."""

from datetime import datetime, timedelta
import json
import os
import re

import eustace.agent.memory  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, security, toolset

# =====================================================================
# FILING
#
# What comes into a project (a file saved or dragged into its folder, an email) ends the same way: Eustace is
# handed the one item, and proposes where it goes and what the record should say, through the tools that ask
# the user. This module is the part before that, worked out on this PC with no request made:
#   - a project's unfiled files: the loose files in its root that its record names nowhere (the same rule as
#     project_status's check view and the board's count). "Ignore" names a file in the record's table
#     "Ignored Files", which by that rule ends its being unfiled;
#   - which project an email belongs to, from its subject line alone. Outlook on a managed PC gives a program
#     the subject and the time, not the sender or the body, so the match is the subject against what each
#     record knows: its reference numbers (a quote, a work order, a building), the project's name, and the
#     surnames of its people. Most mail fits no project and is ignored: Eustace keeps no second inbox. An
#     email that points to one project is filed there; one that could be either of two is asked about.
# =====================================================================

MATCH_AT = 3                 # the least score that puts an email with a project
REF_SCORE, NAME_SCORE, WORD_SCORE, PERSON_SCORE = 5, 4, 1, 2
# A reference number: letters, then digits, as in PRC-2026-0417, WO 88123 or Bldg 1220. The letters are capitals
# (a code) or one of the words such a number goes by; a word in front of a date or a count is not one.
_REF_RE = re.compile(r"\b([A-Za-z]{1,10})(?:[-#/ ]|\.? ?|:? ?)(\d{3,}(?:[-/]\d+)*)\b")
_REF_LABELS = {"bldg", "rm", "suite", "po", "wo", "ticket", "case", "quote", "contract", "order", "invoice", "task", "req", "requisition", "no", "work order"}
_SAME_LABEL = (("building", "bldg"), ("room", "rm"))      # the long word and the short one are one label
_PLACE_LABELS = {"bldg", "building", "rm", "room", "suite"}      # a number that says where, which many an email not about the project says too
_DATE_RE = re.compile(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}")
_PLAIN = {"project", "projects", "the", "and", "for", "with", "from", "new", "update", "upgrade", "phase", "site", "plan", "work", "team",
          "this", "that", "your", "our", "request", "meeting", "status", "report", "review", "email", "question", "follow", "reply"}
_TITLES = {"mr", "mrs", "ms", "miss", "dr", "sir", "prof"}
_NOT_A_REF = {"DSN", "TEL", "EXT", "FAX", "CELL", "COMM", "FY", "CY", "PH"}      # capitals in front of digits that are a phone number or a year
_NOT_PEOPLE = {"office", "board", "shop", "vendor", "customer", "contractor", "group", "staff", "desk", "branch", "section", "division",
               "department", "company", "tracker", "manager", "lead", "support", "services", "service", "center", "centre"}      # an office is not a surname
_PEOPLE_COLS = ("poc", "owner", "contact", "who", "assigned", "awaiting", "court")      # "court": the heading older records gave the action owner
_PEOPLE_TABLES = ("contact", "people", "stakeholder", "team", "roster")      # where a column headed Name holds people
_WORD_RE = re.compile(r"[a-z0-9]+")
_NAME_WORD_RE = re.compile(r"[A-Z][a-z'-]+|[A-Z]\.")


def _flat(text: str) -> str:
    """Text as it is compared: lower case, letters and digits only, a label's long word as its short one."""
    text = text.lower()
    for long, short in _SAME_LABEL:
        text = re.sub(rf"\b{long}\b", short, text)
    return "".join(_WORD_RE.findall(text))


def _surname(cell: str) -> str:
    """The surname of the person a cell names ("" when it does not read as a person's name): "Mr. Greer (CE
    shop)" and "Dana Whitfield" give greer and whitfield; "Vendor", "Blocked" and "Me" give nothing."""
    words = re.sub(r"\(.*?\)|\S+@\S+|[,;/].*", " ", cell).split()
    # A title is one of the usual ones, or any short word in front of a name that is not itself written like a name
    titled = len(words) >= 2 and (words[0].lower().strip(".") in _TITLES or (len(words[0]) <= 5 and words[0].isalpha() and not _NAME_WORD_RE.fullmatch(words[0])))
    words = words[1:] if titled else words
    if not (1 <= len(words) <= 3) or not all(_NAME_WORD_RE.fullmatch(w) for w in words) or (len(words) == 1 and not titled):
        return ""
    last = words[-1].lower()
    return last if len(last) >= 4 and last not in _PLAIN and last not in _NOT_PEOPLE else ""


def unfiled(folder: str) -> list[str] | str:
    """The unfiled files of the project in `folder`, by name, or why its record cannot be read."""
    facts = agent.projects._facts(folder)
    if isinstance(facts, str):
        return facts.removeprefix("Error: ")
    return toolset.project._pf_unlogged(facts["tables"], toolset.project._pf_loose(folder, facts["tracker"]))


def ignore(folder: str, name: str) -> str:
    """Stops listing the file `name` of the project in `folder` as unfiled, by naming it in the record's table of
    ignored files. Returns "" or why not."""
    def edit(tables):
        t = agent.memory._table(tables, toolset.project.PF_IGNORED)
        if t is None:
            t = toolset.project._PfTable(toolset.project.PF_IGNORED, list(toolset.project.PF_IGNORED_HEADERS))
            tables.append(t)
        if t.col(toolset.project.PF_IGNORED_HEADERS[0]) != 0:
            return f"the table '{toolset.project.PF_IGNORED}' no longer starts with a 'File' column"
        if not any(row[0] == name for row in t.rows):
            row = [""] * len(t.headers)
            row[0] = toolset.project._pf_text(name)
            if len(row) > 1:
                row[1] = f"{toolset.project._pf_today():%Y-%m-%d}"
            t.rows.append(row)
        return ""
    said = toolset.project._pf_edit(folder, edit)
    if not said:
        security.paths.log_event("project_file_ignored", folder=folder)
    return said


# ---- which project an email belongs to -----------------------------------------------------------------

def keys_of(name: str, tables: list) -> dict:
    """What a project's record gives to match an email by: {"refs": its reference numbers as compared (letters
    and digits run together) with how each is written, "people": surnames of the people it names, "name": the
    project's name as compared, "words": the name's telling words, "places": the reference numbers that are a
    place (a building, a room), "run": the name's words in order}."""
    chats = toolset.tracker._xl_norm(toolset.project.PF_CHATS)
    refs, people, places = {}, set(), set()
    for t in tables:
        if toolset.tracker._xl_norm(t.title) == chats:
            continue
        of_people = any(w in t.title.lower() for w in _PEOPLE_TABLES)
        cols = [i for i, h in enumerate(t.headers) if any(w in _WORD_RE.findall(h.lower()) for w in _PEOPLE_COLS + (("name",) if of_people else ()))]
        for row in t.rows:
            for cell in row:
                for m in _REF_RE.finditer(cell):
                    label = m.group(1)
                    if _DATE_RE.fullmatch(m.group(2)) or label in _NOT_A_REF or not ((label.isupper() and len(label) <= 6) or label.lower() in _REF_LABELS or label.lower() in dict(_SAME_LABEL)):
                        continue
                    refs.setdefault(_flat(m.group(0)), " ".join(m.group(0).split()))
                    if label.lower() in _PLACE_LABELS:
                        places.add(_flat(m.group(0)))
            people.update(filter(None, (_surname(row[i]) for i in cols)))
    words = [w.lower() for w in re.findall(r"[A-Za-z0-9]+", name) if (len(w) >= 4 or (len(w) == 3 and w.isupper())) and w.lower() not in _PLAIN]
    return {"refs": refs, "people": sorted(people), "name": _flat(name), "words": words, "places": places, "run": [w.lower() for w in re.findall(r"[A-Za-z0-9]+", name)]}


def _scores(subject: str, projects: list[dict], shared_too: bool = False) -> list[tuple[int, int, str]]:
    """(score, which project, why) for each project the subject says something of, best first. A key that more
    than one project has (the building two projects are both in) counts for none of them, unless `shared_too`."""
    flat, words = _flat(subject), set(_WORD_RE.findall(subject.lower()))
    if not flat:
        return []
    none = set()
    shared_refs, shared_words, shared_people = (none, none, none) if shared_too else (_shared(projects, "refs"), _shared(projects, "words"), _shared(projects, "people"))
    scored = []
    for n, keys in enumerate(projects):
        score, why = 0, []
        for ref, written in keys["refs"].items():
            if ref in flat and ref not in shared_refs:
                score += REF_SCORE
                why.append(written)
        if len(keys["name"]) >= 6 and keys["name"] in flat:
            score += NAME_SCORE
            why.append("its name")
        else:
            hits = [w for w in keys["words"] if w in words and w not in shared_words]
            score += WORD_SCORE * len(hits) + (1 if len(hits) >= 2 else 0)
            why += [f"'{w}'" for w in hits]
        hits = [p for p in keys["people"] if p in words and p not in shared_people]
        score += PERSON_SCORE * len(hits)
        why += [p.capitalize() for p in hits]
        if score:
            scored.append((score, n, ", ".join(why[:3])))
    scored.sort(key=lambda s: -s[0])
    return scored


def match(subject: str, projects: list[dict]) -> tuple[int, str]:
    """(which of the projects an email with this subject most likely belongs to, why), from each project's
    keys_of. (-1, "") when none scores MATCH_AT, or two score the same."""
    scored = [s for s in _scores(subject, projects) if s[0] >= MATCH_AT]
    if not scored or (len(scored) > 1 and scored[0][0] == scored[1][0]):
        return -1, ""
    return scored[0][1], scored[0][2]


FILE, ASK, IGNORE = "file", "ask", "ignore"
FILE_AT = 4                  # the least score that files an email with nobody asked: a reference number, the project's name, three of its words
AMONG = 3                    # the most projects one email is filed in, or asked about
_PREFIX_RE = re.compile(r"^\s*(?:(?:re|fw|fwd|aw|wg)\s*(?:\[\d+\])?\s*:\s*)+", re.I)


def topic(subject: str) -> str:
    """What a conversation is called: the subject line without the RE: and FW: its replies put in front, as
    compared. Every email of one conversation has the same one."""
    return _flat(_PREFIX_RE.sub("", subject))


def triage(subject: str, projects: list[dict], filed: dict | None = None) -> tuple[str, list[int], str]:
    """What to do with an email, from its subject line: (FILE, [the projects], why) when it points to a project
    (to more than one when it names more than one: each then gets it); (ASK, [the projects it could be], why)
    when it says something of a project and not enough to file unasked (two of its words, or only what projects
    share, such as a building); (IGNORE, [], "") for everything else, which is most mail. `filed` gives, for the
    conversations already settled, the project each went to (or the projects, when it went to more than one;
    -1 for one the user said belongs to none): an email of such a conversation goes the same way."""
    was = (filed or {}).get(topic(subject)) if topic(subject) else None
    if was is not None:
        which = [n for n in ([was] if isinstance(was, int) else was) if 0 <= n < len(projects)]
        return (FILE, which, "the same conversation") if which else (IGNORE, [], "")
    own = [s for s in _scores(subject, projects) if s[0] >= MATCH_AT]
    if own and own[0][0] >= FILE_AT:
        return FILE, [n for _, n, _ in own[:AMONG]], own[0][2]
    could = own or [s for s in _scores(subject, projects, shared_too=True) if s[0] >= FILE_AT]
    return (ASK, sorted(n for _, n, _ in could[:AMONG]), could[0][2]) if could else (IGNORE, [], "")


# ---- the second look: an email whose subject line does not settle it is read, on this PC -------------------
#
# The subject line settles an email that carries a project's own reference number or its name. One that carries
# less (the building a project is in, two or three words of its name, a person's surname) is unsure: it may be
# the project's, or a notice to everyone in that building. The mail room then has the email itself read (the
# caller exports it to a file that is deleted afterwards; nothing of it leaves this PC) and goes by who sent it
# and what it says, against what the project's saved emails show: who writes about the project, and which
# conversations it already holds.

LOOK_TEXT = 20000            # characters of an email's text that are looked through
LOOKS = 15                   # the most emails one check reads; past that the subject line alone decides


def sure(subject: str, keys: dict) -> bool:
    """Whether a subject line names the project outright: one of its reference numbers that is not a place, or
    its whole name."""
    flat = _flat(subject)
    return any(ref in flat for ref in keys["refs"] if ref not in keys["places"]) or (len(keys["name"]) >= 6 and keys["name"] in flat)


def hint(subject: str, projects: list[dict]) -> bool:
    """Whether a subject line that triage ignores still says enough of some project to be worth reading the
    email for: two of its words, a surname, a place, or two words of its name side by side ("Gate 3")."""
    if any(s[0] >= 2 for s in _scores(subject, projects, shared_too=True)):
        return True
    said = re.findall(r"[a-z0-9]+", subject.lower())
    pairs = set(zip(said, said[1:]))
    return any(pair in pairs and not (pair[0] in _PLAIN and pair[1] in _PLAIN) for keys in projects for pair in zip(keys["run"], keys["run"][1:]))


def known(projects: list[dict]) -> list[dict]:
    """What each project's saved emails show (agent.people reads them once and keeps what it read): {"from":
    the addresses that wrote them, "topics": the conversations they belong to, "mail": each as (conversation,
    day sent, sender's address, the file)}."""
    out = [{"from": set(), "topics": set(), "mail": []} for _ in projects]
    try:
        saved, _ = agent.people._mail([{**p, "number": n} for n, p in enumerate(projects)])
    except Exception:
        return out
    for m in saved:
        of = out[m["project"]]
        if m["from"][1]:
            of["from"].add(m["from"][1])
        of["topics"].add(topic(m["subject"]))
        of["mail"].append((topic(m["subject"]), m["sent"], m["from"][1], m["path"]))
    return out


def second_look(subject: str, email: dict, projects: list[dict], shown: list[dict], asked: bool) -> tuple[str, list[int], str]:
    """What to do with an unsure email now that it has been read: `email` as toolset.emailpdf._read_msg_people
    gives it, `shown` as known() gives it, `asked` whether the subject line alone would have asked the user.
    FILE where the text names a project outright or the email belongs to a conversation the project already
    holds, or where enough of it is the project's (words of its name, its people, its place, who sent it) and
    of no other project; ASK where what there is still does not say; IGNORE where neither the text nor the
    sender has anything to do with a project."""
    body = str(email.get("text") or "")[:LOOK_TEXT]
    text, said = _flat(subject + " " + body), set(_WORD_RE.findall(body.lower()))      # the subject line has had its say: what counts now is what the email itself adds
    sender = str((email.get("from") or ("", ""))[1]).strip().lower()
    shared, shared_words, shared_people = _shared(projects, "refs"), _shared(projects, "words"), _shared(projects, "people")
    by_subject = {n: (score, why) for score, n, why in _scores(subject, projects, shared_too=True)}
    own = {n for _, n, _ in _scores(subject, projects)} | {n for n, keys in enumerate(projects) if any(place in _flat(subject) for place in keys["places"])}
    named, fits = [], []
    for n, keys in enumerate(projects):
        refs = [written for ref, written in keys["refs"].items() if len(ref) >= 5 and ref not in keys["places"] and ref not in shared and ref in text]
        whole = len(keys["name"]) >= 6 and keys["name"] in text
        held = bool(topic(subject)) and topic(subject) in shown[n]["topics"]
        if refs or whole or held:
            named.append((len(refs) * REF_SCORE + whole * NAME_SCORE + held * REF_SCORE + by_subject.get(n, (0, ""))[0], n, refs[0] if refs else "its name" if whole else "a conversation saved there"))
        elif n in own:      # the subject line says something of this project that is its own, or names its place
            words = [w for w in keys["words"] if w in said and w not in shared_words and not w.isdigit()]
            people = [p for p in keys["people"] if p in said and p not in shared_people]
            wrote = sender and sender in shown[n]["from"]
            only = wrote and not any(sender in other["from"] for i, other in enumerate(shown) if i != n)
            there = any(place in text for place in keys["places"] if place not in shared)
            fits.append((len(words) + len(people) + there + (2 if only else 1 if wrote else 0), bool(words or people), n,
                         ", ".join([f"'{w}'" for w in words[:2]] + [p.capitalize() for p in people[:1]]) or by_subject[n][1]))
    if named:
        named.sort(key=lambda found: -found[0])
        return FILE, [n for _, n, _ in named[:AMONG]], named[0][2]
    fits.sort(key=lambda found: -found[0])
    enough = 2 if fits and by_subject[fits[0][2]][0] >= FILE_AT else 3      # a subject line that would have filed it needs less from the text
    if fits and fits[0][0] >= enough and fits[0][1] and (len(fits) == 1 or fits[0][0] - fits[1][0] >= 2):
        return FILE, [fits[0][2]], fits[0][3]
    could = [(n, why) for fit, _, n, why in fits if fit >= 2]
    if not could and asked:      # a project with no saved email yet has nobody to know the sender by: the subject line's question stands
        could = [(n, why) for score, n, why in _scores(subject, projects) if score >= MATCH_AT and not shown[n]["from"]]
    return (ASK, sorted(n for n, _ in could[:AMONG]), could[0][1]) if could else (IGNORE, [], "")


def already(email: dict, held: list) -> str:
    """The file a project already has this very email in ("" when it has not), from known()'s "mail": the same
    conversation, day and sender, and then, read from the file, the same moment sent and the same text."""
    sent = email.get("sent")
    mine = (topic(str(email.get("subject") or "")), sent.date().isoformat() if sent else "", str((email.get("from") or ("", ""))[1]).strip().lower())
    for conversation, day, sender, path in held:
        if (conversation, day, sender) == mine:
            try:
                there = toolset.emailpdf._read_msg_people(path)
            except Exception:
                continue
            if there["sent"] == sent and there["text"].strip() == str(email.get("text") or "").strip():
                return path
    return ""


def _shared(projects: list[dict], kind: str) -> set:
    """The keys of one kind that more than one project has."""
    seen, twice = set(), set()
    for keys in projects:
        for key in set(keys[kind]):
            (twice if key in seen else seen).add(key)
    return twice


# ---- the mail room: new mail filed with nobody asked ----------------------------------------------------
#
# A check takes the mail that came in since the last one (the first looks FIRST_DAYS back), and does with each
# what triage says: files it, by the `save` it is given, in the project's folder; keeps it to ask the user
# about; or leaves it be. What it knows from one check to the next is in <home>/mail.json: how far it has
# read, which conversations are settled (and where each went, or that the user said no), which copies it has
# saved, and what it has yet to ask. Nothing in Outlook is changed by any of it.

SUBJECT_SHOWN = 160          # an email's subject line where the user decides by it: all of it, within reason
FIRST_DAYS = 14              # how far back the first check reads
SEEN_KEPT, SETTLED_KEPT, ASKS_KEPT, SAVED_KEPT = 1000, 600, 20, 1000
FILED_KEPT = 200             # the emails last filed that the mail room can still name, and take back
EMAIL_FOLDER = "Emails"      # where a project's email goes when the project has no place for it yet
_EMAIL_FOLDER_RE = re.compile(r"(?<![a-z])(?:(?:e-?)?mails?|correspondence)(?![a-z])", re.I)      # a word of the name: "02_Email_Traffic_PDFs", not "Mailing list"
_NOT_EMAIL_FOLDER_RE = re.compile(r"(?<![a-z])(?:drafts?|templates?)(?![a-z])", re.I)
SAVE_TRIES = 3               # an email that cannot be saved this many checks running is asked about instead
CHECK_LASTS = 10 * 60        # seconds after which another check's mark is taken to be left over from a run that ended badly


def is_mail(m: dict) -> bool:
    """Whether an item of the Inbox is an email somebody wrote: not an automatic reply, a read or delivery
    receipt, a recall, or a meeting request and its answers, which carry a project email's subject line and
    say nothing of the project."""
    kind = str(m.get("class") or "IPM.Note").lower()
    return kind == "ipm.note" or kind.startswith("ipm.note.smime")


def _room_path() -> str:
    return os.path.join(core.env.EUSTACE_HOME, "mail.json")


def room() -> dict:
    """What the mail room knows: {"read_to": the time every email up to which a check has dealt with, "seen":
    the last ones' ids, "settled": {a conversation: its project's folder (a list of them when it went to more
    than one), or "" for none}, "saved": the copies made, each [an email's id, the folder], "asks": the emails
    to ask about, "stuck": {an email's id: the checks it could not be saved in}, "filed": the emails last
    filed (see filed()), "checked": {"at": when Outlook was last checked, "said": why that check could not be
    made, or ""}}."""
    kept = {"read_to": "", "seen": [], "settled": {}, "saved": [], "asks": [], "stuck": {}, "filed": [], "checked": {}}
    try:
        with open(_room_path(), encoding="utf-8") as f:
            read = json.load(f)
        kept.update({k: v for k, v in read.items() if k in kept and type(v) is type(kept[k])})
    except (OSError, ValueError, AttributeError):
        pass
    return kept


def _keep_room(kept: dict) -> None:
    kept["seen"] = kept["seen"][-SEEN_KEPT:]
    kept["settled"] = dict(list(kept["settled"].items())[-SETTLED_KEPT:])
    kept["saved"] = kept["saved"][-SAVED_KEPT:]
    kept["asks"] = kept["asks"][-ASKS_KEPT:]
    kept["filed"] = kept["filed"][-FILED_KEPT:]
    try:
        core.config._write_json_atomic(_room_path(), kept)
    except OSError:
        pass      # the next check reads the same mail again


def _recorded() -> tuple[list[dict], list[dict], list[str]]:
    """(the projects that have a record, what each gives to match by, the names of the projects whose record
    could not be read just now)."""
    found = [p for p in agent.projects.find_projects()[0] if p["record"]]
    read = [(p, facts) for p in found if isinstance(facts := agent.projects._facts(p["folder"]), dict)]
    return [p for p, _ in read], [keys_of(p["name"], facts["tables"]) for p, facts in read], [p["name"] for p in found if all(p is not q for q, _ in read)]


def email_folder(folder: str, held=()) -> str:
    """Where in the project `folder` an email is filed, so that it is not one more loose file to deal with: the
    subfolder that holds most of the emails the project already saved (`held`, their paths), else a subfolder
    with email in its name (the first by name), else EMAIL_FOLDER, which the caller makes. Never the project's root."""
    root, counts = os.path.normcase(os.path.abspath(folder)), {}
    for path in held:
        where = os.path.dirname(os.path.abspath(path))
        if os.path.normcase(where).startswith(root + os.sep):
            counts[where] = counts.get(where, 0) + 1
    if counts:
        return max(sorted(counts), key=counts.get)
    try:
        named = sorted(e.name for e in os.scandir(folder) if e.is_dir() and _EMAIL_FOLDER_RE.search(e.name) and not _NOT_EMAIL_FOLDER_RE.search(e.name))
    except OSError:
        named = []
    return os.path.join(folder, named[0] if named else EMAIL_FOLDER)


def _filed(m: dict, folder: str, path: str) -> dict:
    try:
        size = os.path.getsize(path) if path else -1
    except OSError:
        size = -1
    return {"entry_id": m["entry_id"], "received": str(m["received"]), "subject": m["subject"], "folder": folder, "path": path, "size": size,
            "at": f"{datetime.now():%Y-%m-%d %H:%M}"}


def _ask(m: dict, folders: list[str], why: str) -> dict:
    return {"entry_id": m["entry_id"], "received": str(m["received"]), "subject": m["subject"], "folders": folders, "why": why}


def _one_check_at_a_time():
    """The mark that a check is running, for the windows of Eustace that are open at once: the path to take
    away when done, or "" when another window's check is at it."""
    mark = _room_path() + ".checking"
    for _ in range(2):
        try:
            os.close(os.open(mark, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return mark
        except FileExistsError:
            try:
                if datetime.now().timestamp() - os.path.getmtime(mark) < CHECK_LASTS:
                    return ""
                os.remove(mark)
            except OSError:
                return ""
        except OSError:
            return mark      # the mark cannot be made here: the check runs unmarked
    return ""


def check_mail(mail: list[dict], save, now: datetime | None = None, look=None) -> dict:
    """One check of the mail room over `mail` (as toolset.outlook._recent_mail gives it). `save(email, folder)`
    puts the email in a project's folder and returns "" or why it could not. `look(email)`, when given, reads
    an email whose subject line does not settle it (as toolset.emailpdf._read_msg_people gives a saved one, or
    None when it cannot be read); `save` may then be handed `held`, the files the project already has that the
    email could be a second copy of. Returns {"filed": [(the email,
    the project)], "asks": how many emails now wait to be asked about, "failed": why the check stopped short
    or what it could not save}."""
    out = {"filed": [], "asks": len(room()["asks"]), "failed": ""}
    mark = _one_check_at_a_time()
    if not mark:
        return out
    try:
        return _check(mail, save, now, out, look)
    finally:
        try:
            os.remove(mark)
        except OSError:
            pass


def _check(mail: list[dict], save, now: datetime | None, out: dict, look=None) -> dict:
    kept, (projects, keys, unread) = room(), _recorded()
    if unread:      # read nothing past a project that cannot say what its email looks like: its email would be passed over for good
        out["failed"] = f"the record of {unread[0]} could not be read"
        return out
    since = kept["read_to"] or f"{(now or datetime.now()) - timedelta(days=FIRST_DAYS):%Y-%m-%d %H:%M:%S}"
    fresh = sorted((m for m in mail if is_mail(m) and str(m["received"]) >= since and m["entry_id"] not in kept["seen"]), key=lambda m: str(m["received"]))
    folders = [p["folder"] for p in projects]
    settled = {}
    for t, went in kept["settled"].items():      # a conversation whose project is no longer found is matched afresh
        there = [folders.index(f) for f in ([went] if isinstance(went, str) else went) if f in folders]
        if went == "" or there:
            settled[t] = there or -1
    waits = []      # when the emails that are to be tried again came in
    shown, looks = known(projects) if look else None, 0
    began = {a["entry_id"] for a in kept["asks"]}

    def keep():
        """Writes what is known, with what another window settled since this check began: an answer given there
        is not undone here."""
        now = room()
        gone = began - {a["entry_id"] for a in now["asks"]}
        kept["asks"] = [a for a in kept["asks"] if a["entry_id"] not in gone]
        kept["settled"].update({t: went for t, went in now["settled"].items() if t not in kept["settled"]})
        _keep_room(kept)
    for m in fresh if projects else ():
        verdict, which, why = triage(m["subject"], keys, settled)
        unsure = look and why != "the same conversation" and (verdict == ASK or (verdict == FILE and not any(sure(m["subject"], keys[n]) for n in which))
                                                             or (verdict == IGNORE and settled.get(topic(m["subject"])) is None and hint(m["subject"], keys)))
        if unsure:
            read = look(m) if looks < LOOKS else None
            looks += 1
            if read is not None:
                verdict, which, why = second_look(m["subject"], read, keys, shown, verdict != IGNORE)
            elif verdict == FILE:
                verdict = ASK      # it could not be read, and the subject line alone is not enough to file by
        if topic(m["subject"]) in kept["settled"]:
            kept["settled"][topic(m["subject"])] = kept["settled"].pop(topic(m["subject"]))      # put last: the conversations longest unused are the ones let go
        if verdict == FILE:
            said = ""
            for n in which:
                if [m["entry_id"], folders[n]] in kept["saved"]:
                    continue      # this copy was made in a check that could not finish the email
                said = save(m, folders[n], shown[n]["mail"]) if look else save(m, folders[n])
                path, said = said if isinstance(said, tuple) else ("", said)      # a save may say where the file went
                if said:
                    break
                kept["saved"].append([m["entry_id"], folders[n]])
                kept["filed"].append(_filed(m, folders[n], path))
                keep()      # on file at once: whatever happens next, this copy is not made twice
                out["filed"].append((m, projects[n]))
            if said:
                tries = kept["stuck"][m["entry_id"]] = kept["stuck"].get(m["entry_id"], 0) + 1
                if tries < SAVE_TRIES:
                    out["failed"] = out["failed"] or said
                    waits.append(str(m["received"]))
                    continue      # the next check tries this one again; the mail behind it is not held up
                security.paths.log_event("email_not_filed", folder=folders[which[0]], tries=tries)
                kept["asks"].append(_ask(m, [folders[n] for n in which], why))      # the user's yes saves it the attended way
            else:
                t = topic(m["subject"])
                settled[t] = which
                kept["settled"].pop(t, None)
                kept["settled"][t] = folders[which[0]] if len(which) == 1 else [folders[n] for n in which]
                security.paths.log_event("email_filed", folder=folders[which[0]], copies=len(which))
            kept["stuck"].pop(m["entry_id"], None)
        elif verdict == ASK and not any(topic(a["subject"]) == topic(m["subject"]) for a in kept["asks"]):
            kept["asks"].append(_ask(m, [folders[n] for n in which], why))
        kept["read_to"] = max(kept["read_to"], str(m["received"]))
        kept["seen"].append(m["entry_id"])
    if not projects and not kept["read_to"]:
        return out      # nothing is on file about mail until there is a project for it to go to
    if waits:
        kept["read_to"] = min(kept["read_to"] or waits[0], waits[0])
    kept["asks"] = [a for a in kept["asks"] if any(f in folders or os.path.isdir(f) for f in a["folders"])]      # a project that is gone has no question; one that could not be read just now keeps its own
    keep()
    out["asks"] = len(kept["asks"])
    return out


def asks() -> list[dict]:
    """The emails that wait to be asked about, oldest first: each as kept, with "projects", the projects it could
    belong to as agent.projects.find_projects gives them, each with its number there."""
    numbered = {p["folder"]: {**p, "number": n} for n, p in enumerate(agent.projects.find_projects()[0], start=1) if p["record"]}
    return [{**a, "projects": [numbered[f] for f in a["folders"] if f in numbered]} for a in room()["asks"]]


def answer(entry_id: str, folder: str, path: str = "") -> dict | None:
    """The user's answer about an email the mail room asked of: `folder` is the project it belongs to, or ""
    for none. The conversation is settled that way from here on. Returns the email as asked (for the caller to
    save when the answer is a project), or None when no such email waits. `path` is the file the caller saved
    it as, when it did: the filing is then one that filed() lists."""
    kept = room()
    ask = next((a for a in kept["asks"] if a["entry_id"] == entry_id), None)
    if ask is None:
        return None
    kept["asks"].remove(ask)
    kept["settled"][topic(ask["subject"])] = folder
    if path:
        kept["saved"].append([entry_id, folder])
        kept["filed"].append(_filed(ask, folder, path))
    _keep_room(kept)
    security.paths.log_event("email_answered", folder=folder or None)
    return ask


def filed() -> list[dict]:
    """The emails last filed, newest first: each as kept ("subject", "received", "folder" its project's, "path"
    the file, "at" when), with "project" (as agent.projects.find_projects gives it with its number, or None when
    the project is gone) and "there", whether the file is still where it was put."""
    numbered = {p["folder"]: {**p, "number": n} for n, p in enumerate(agent.projects.find_projects()[0], start=1)}
    return [{**f, "project": numbered.get(f.get("folder")), "there": bool(f.get("path")) and os.path.isfile(f["path"])}
            for f in reversed(room()["filed"]) if isinstance(f, dict) and f.get("entry_id")]


def wrong(item: dict, to: str = "", held=()) -> tuple[str, str]:
    """Takes back one filing (`item` as filed() gives it): the email did not belong to that project. Its file is
    moved to the project in `to` (into its email folder; `held` as for email_folder), or with no `to` removed:
    the email itself is in Outlook as before. The conversation is settled the new way. Returns (where the file
    is now, or "" when it is gone, why it could not be done or ""). A file that was changed since Eustace
    saved it, or that is no longer in the project it was filed to, is not touched."""
    kept, path, now = room(), str(item.get("path") or ""), ""
    if path and os.path.isfile(path):
        inside = os.path.normcase(os.path.abspath(path)).startswith(os.path.normcase(os.path.abspath(str(item.get("folder") or ""))) + os.sep)
        if not inside or not path.lower().endswith(".msg"):
            return "", "that file is not an email in the project it was filed to"
        if os.path.getsize(path) != item.get("size"):
            return "", "the file was changed after Eustace saved it, so it is left where it is"
        try:
            if to:
                where = email_folder(to, held)
                _, err = security.paths._guard_write(where)
                if err:
                    return "", err
                os.makedirs(where, exist_ok=True)
                now = toolset.emailpdf._unused_path(where, os.path.splitext(os.path.basename(path))[0], ".msg", set())
                security.checkpoints._checkpoint(now)
                os.rename(path, now)
            else:
                security.checkpoints._checkpoint(path)
                os.remove(path)
        except OSError as e:
            return "", str(e.strerror or e)
    t, was = topic(item["subject"]), item.get("folder")
    went = kept["settled"].get(t, "")
    rest = [f for f in ([went] if isinstance(went, str) else went) if f and f != was and f != to] + ([to] if to else [])
    kept["settled"].pop(t, None)
    kept["settled"][t] = "" if not rest else rest[0] if len(rest) == 1 else rest
    kept["filed"] = [f for f in kept["filed"] if not (isinstance(f, dict) and f.get("entry_id") == item["entry_id"] and f.get("folder") == was)]
    if to:
        kept["saved"].append([item["entry_id"], to])
        kept["filed"].append({**{k: item[k] for k in ("entry_id", "received", "subject")}, "folder": to, "path": now, "size": item.get("size", -1), "at": f"{datetime.now():%Y-%m-%d %H:%M}"})
    _keep_room(kept)
    security.paths.log_event("email_filing_taken_back", folder=was, to=to or None)
    return now, ""


def note_check(said: str = "") -> None:
    """Keeps when Outlook was last checked, and why that check could not be made ("" when it was)."""
    kept = room()
    kept["checked"] = {"at": f"{datetime.now():%Y-%m-%d %H:%M}", "said": said}
    _keep_room(kept)


def status() -> dict:
    """How the mail room stands, for a screen to say: {"on": whether it files by itself, "at": when Outlook was
    last checked ("" when never), "said": why that check could not be made, "today": how many emails were filed
    today, "asks": how many wait to be asked about}."""
    kept, today = room(), f"{datetime.now():%Y-%m-%d}"
    checked = kept["checked"]
    return {"on": core.config._read_config().get("file_email", True) is not False, "at": str(checked.get("at", "")), "said": str(checked.get("said", "")),
            "today": sum(1 for f in kept["filed"] if isinstance(f, dict) and str(f.get("at", "")).startswith(today)), "asks": len(kept["asks"])}


def sort_mail(mail: list[dict]) -> list[dict]:
    """Each email (as toolset.outlook._recent_mail gives them) with "project" (the project it most likely belongs
    to, as agent.projects.find_projects gives it with its number, or None) and "why"."""
    projects = [(n, p) for n, p in enumerate(agent.projects.find_projects()[0], start=1) if p["record"]]
    read = [(n, p, facts) for n, p in projects if isinstance(facts := agent.projects._facts(p["folder"]), dict)]
    keyed = [keys_of(p["name"], facts["tables"]) for _, p, facts in read]
    out = []
    for m in mail:
        i, why = match(m["subject"], keyed)
        out.append({**m, "project": {**read[i][1], "number": read[i][0]} if i >= 0 else None, "why": why})
    return out
