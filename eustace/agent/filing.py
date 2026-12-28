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
    project's name as compared, "words": the name's telling words}."""
    chats = toolset.tracker._xl_norm(toolset.project.PF_CHATS)
    refs, people = {}, set()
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
            people.update(filter(None, (_surname(row[i]) for i in cols)))
    words = [w.lower() for w in re.findall(r"[A-Za-z0-9]+", name) if (len(w) >= 4 or (len(w) == 3 and w.isupper())) and w.lower() not in _PLAIN]
    return {"refs": refs, "people": sorted(people), "name": _flat(name), "words": words}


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
    conversations already settled, the project each went to (or -1 for one the user said belongs to none): an
    email of such a conversation goes the same way."""
    was = (filed or {}).get(topic(subject)) if topic(subject) else None
    if was is not None:
        return (FILE, [was], "the same conversation") if 0 <= was < len(projects) else (IGNORE, [], "")
    own = [s for s in _scores(subject, projects) if s[0] >= MATCH_AT]
    if own and own[0][0] >= FILE_AT:
        return FILE, [n for _, n, _ in own[:AMONG]], own[0][2]
    could = own or [s for s in _scores(subject, projects, shared_too=True) if s[0] >= FILE_AT]
    return (ASK, sorted(n for _, n, _ in could[:AMONG]), could[0][2]) if could else (IGNORE, [], "")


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
# read, which conversations are settled (and where each went, or that the user said no), and what it has yet
# to ask. Nothing in Outlook is changed by any of it.

SUBJECT_SHOWN = 160          # an email's subject line where the user decides by it: all of it, within reason
FIRST_DAYS = 14              # how far back the first check reads
SEEN_KEPT, SETTLED_KEPT, ASKS_KEPT = 300, 600, 20
SAVE_TRIES = 3               # an email that cannot be saved this many checks running is asked about instead


def _room_path() -> str:
    return os.path.join(core.env.EUSTACE_HOME, "mail.json")


def room() -> dict:
    """What the mail room knows: {"read_to": the time of the newest email a check has dealt with, "seen": the
    last ones' ids, "settled": {a conversation: its project's folder, or "" for none}, "asks": the emails to
    ask about, "stuck": {an email's id: the checks it could not be saved in}}."""
    kept = {"read_to": "", "seen": [], "settled": {}, "asks": [], "stuck": {}}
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
    kept["asks"] = kept["asks"][-ASKS_KEPT:]
    try:
        core.config._write_json_atomic(_room_path(), kept)
    except OSError:
        pass      # the next check reads the same mail again; the settled conversations it has on file stop a second copy


def _recorded() -> tuple[list[dict], list[dict]]:
    """(the projects that have a record, what each gives to match by)."""
    read = [(p, facts) for p in agent.projects.find_projects()[0] if p["record"] and isinstance(facts := agent.projects._facts(p["folder"]), dict)]
    return [p for p, _ in read], [keys_of(p["name"], facts["tables"]) for p, facts in read]


def _ask(m: dict, folders: list[str], why: str) -> dict:
    return {"entry_id": m["entry_id"], "received": str(m["received"]), "subject": m["subject"], "folders": folders, "why": why}


def check_mail(mail: list[dict], save, now: datetime | None = None) -> dict:
    """One check of the mail room over `mail` (as toolset.outlook._recent_mail gives it). `save(email, folder)`
    puts the email in a project's folder and returns "" or why it could not. Returns {"filed": [(the email,
    the project)], "asks": how many emails now wait to be asked about, "failed": why the check stopped short}."""
    kept, (projects, keys) = room(), _recorded()
    since = kept["read_to"] or f"{(now or datetime.now()) - timedelta(days=FIRST_DAYS):%Y-%m-%d %H:%M:%S}"
    fresh = sorted((m for m in mail if str(m["received"]) >= since and m["entry_id"] not in kept["seen"]), key=lambda m: str(m["received"]))
    folders = [p["folder"] for p in projects]
    settled = {t: (folders.index(f) if f in folders else -1) for t, f in kept["settled"].items()}
    out = {"filed": [], "asks": 0, "failed": ""}
    for m in fresh if projects else ():
        verdict, which, why = triage(m["subject"], keys, settled)
        if verdict == FILE:
            said = next(filter(None, (save(m, folders[n]) for n in which)), "")
            if said:
                tries = kept["stuck"][m["entry_id"]] = kept["stuck"].get(m["entry_id"], 0) + 1
                if tries < SAVE_TRIES:
                    out["failed"] = said
                    break      # read no further: the next check starts again at this one
                security.paths.log_event("email_not_filed", folder=folders[which[0]], tries=tries)
                kept["asks"].append(_ask(m, [folders[n] for n in which], why))      # the user's yes saves it the attended way
            else:
                out["filed"] += [(m, projects[n]) for n in which]
                settled[topic(m["subject"])] = which[0]
                kept["settled"][topic(m["subject"])] = folders[which[0]]
                security.paths.log_event("email_filed", folder=folders[which[0]], copies=len(which))
            kept["stuck"].pop(m["entry_id"], None)
        elif verdict == ASK and not any(topic(a["subject"]) == topic(m["subject"]) for a in kept["asks"]):
            kept["asks"].append(_ask(m, [folders[n] for n in which], why))
        kept["read_to"] = max(kept["read_to"], str(m["received"]))
        kept["seen"].append(m["entry_id"])
    if not projects and not kept["read_to"]:
        return out      # nothing is on file about mail until there is a project for it to go to
    kept["asks"] = [a for a in kept["asks"] if any(f in folders for f in a["folders"])]
    out["asks"] = len(kept["asks"])
    _keep_room(kept)
    return out


def asks() -> list[dict]:
    """The emails that wait to be asked about, oldest first: each as kept, with "projects", the projects it could
    belong to as agent.projects.find_projects gives them, each with its number there."""
    numbered = {p["folder"]: {**p, "number": n} for n, p in enumerate(agent.projects.find_projects()[0], start=1) if p["record"]}
    return [{**a, "projects": [numbered[f] for f in a["folders"] if f in numbered]} for a in room()["asks"]]


def answer(entry_id: str, folder: str) -> dict | None:
    """The user's answer about an email the mail room asked of: `folder` is the project it belongs to, or ""
    for none. The conversation is settled that way from here on. Returns the email as asked (for the caller to
    save when the answer is a project), or None when no such email waits."""
    kept = room()
    ask = next((a for a in kept["asks"] if a["entry_id"] == entry_id), None)
    if ask is None:
        return None
    kept["asks"].remove(ask)
    kept["settled"][topic(ask["subject"])] = folder
    _keep_room(kept)
    security.paths.log_event("email_answered", folder=folder or None)
    return ask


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
