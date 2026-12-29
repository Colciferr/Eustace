"""Today, the projects board and a project's page, as plain data."""

from datetime import date, datetime, timedelta
import json
import os
import re
import threading

import eustace.agent.projects  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, security, service, toolset

# =====================================================================
# TODAY, THE BOARD, A PROJECT'S PAGE
#
# What a home screen shows, worked out here as lists and dicts with no drawing in them, so that the commands
# print them today (/today, /projects, /project) and any window can draw them later. All of it comes from the
# project records on this PC: no request is made, so looking costs no credits.
#
# The unit is a project's digest: what its record says today, and the loose files in its root that the record
# names nowhere. A digest is JSON, and the last one made for each project is kept in SEEN_FILE with the
# sizes and save times of the files it was made from. A draw reads only the records that changed since, and the
# projects of a drive that is not connected are still shown, as they were last seen.
# =====================================================================

SEEN_FILE = "projects_seen.json"      # in Eustace's folder: {record path: {"stamp": [...], "digest": {...}}}
STALE_WAIT_DAYS = 14                  # an action with someone else for this long is worth a nudge
WEEK_DAYS = 7
AHEAD_DAYS = 14                       # the days the Home chart of what is due looks ahead, today included
MAX_MEETINGS = 20
_LOCK = threading.RLock()
_SEEN: dict = {"loaded": False, "entries": {}}


def _seen_path() -> str:
    return os.path.join(core.env.EUSTACE_HOME, SEEN_FILE)


def _load_seen() -> dict:
    if not _SEEN["loaded"] or _SEEN.get("path") != _seen_path():
        try:
            with open(_seen_path(), "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        _SEEN.update(loaded=True, path=_seen_path(), entries=data if isinstance(data, dict) else {})
    return _SEEN["entries"]


def _stamp(path: str) -> list:
    """What changes when a file or folder does: its save time and size ([] when it is not there)."""
    try:
        st = os.stat(path)
        return [st.st_mtime_ns, st.st_size]
    except OSError:
        return []


def _stamps(project: dict, tracker: str, day: date) -> list:
    """Everything a digest was made from: the day, the record, the tracker it is compared with, and the root."""
    book = os.path.join(project["folder"], tracker) if tracker else ""
    return [day.isoformat(), project["record"], _stamp(project["record"]), _stamp(book) if book else [], _stamp(project["folder"])]


def _iso(when) -> str:
    return when.date().isoformat() if isinstance(when, datetime) else when.isoformat() if isinstance(when, date) else ""


def _make_digest(project: dict, day: date) -> dict:
    """A project's digest for `day`, read from its record now."""
    try:
        facts = toolset.project._pf_read(os.path.realpath(project["folder"]), day)
    except Exception as e:      # a record anyone can edit: whatever is wrong with it is one project's line, not a crash
        facts = f"Error: the record cannot be read: {e}"
    if isinstance(facts, str):
        said = facts.removeprefix("Error: ")
        for path in {project["record"], os.path.realpath(project["record"])}:      # the message names the file: on a screen it is "the record"
            for named in (f"'{path}'", path):
                said = said.replace(named, "the record")
        said = said.replace("File not found: the record", "the record is not there")
        return {"error": agent.projects._cell(said[:1].upper() + said[1:])}
    clean = agent.projects._cell
    me = _my_names(facts["actions"])
    # who an action waits on: the person the record names, or what its holder cell says. An action that is with someone
    # else and names the user as its person waits on that someone, not on the user.
    waits_on = lambda a: a["holder"] if not a["who"] or (not a["mine"] and _is_me(a["who"], me)) else a["who"]
    actions = [{"id": clean(a["id"]), "task": clean(a["task"]), "mine": a["mine"], "who": clean(waits_on(a)),
                "due": _iso(toolset.project._pf_day(a["due"])), "waiting": a["waiting"], "overdue": a["overdue"]} for a in facts["actions"]]
    steps = [{"n": clean(s["n"]), "name": clean(s["name"]), "owner": clean(s["owner"]), "start": _iso(s["start"]), "end": _iso(s["end"]),
              "done": s["done"], "late": s["late"], "state": s["state"], "mine": _is_me(s["owner"], me)} for s in facts["steps"]]
    loose = toolset.project._pf_loose(project["folder"], facts["tracker"])
    return {"flag": facts["flag"], "why": clean(facts["why"]), "idle": facts["idle"],
            "last": [_iso(facts["last"][0]), clean(facts["last"][1])] if facts["last"] else [],
            "actions": actions, "steps": steps, "overview": [[clean(f), clean(v)] for f, v in facts["overview"][:12]],
            "stale": bool(facts["stale"]), "tracker": facts["tracker"], "notes": [[clean(n), clean(a)] for n, a in agent.memory.notes_in(facts["tables"])],
            "unfiled": [security.paths._visible_controls(n) for n in toolset.project._pf_unlogged(facts["tables"], loose)]}


_MY_NAME_RE = re.compile(r"\s*(?:my action|mine|me)\s*\(([^()]{3,60})\)\s*$", re.I)      # "MY ACTION (Jordan Avery)": nothing but that
_PERSON_RE = re.compile(r"[A-Z][\w.'-]*(?: [A-Z][\w.'-]*){1,3}$")                         # two to four capitalized words: a name, not "Legal" or "see notes"


def _my_names(actions: list[dict]) -> set[str]:
    """What the user is called in a project's record, lower case: the name a tracker puts beside "my action", as in
    "MY ACTION (Jordan Avery)". A schedule names its steps' owners, and this is how one of them is known to be the user."""
    names = set()
    for a in actions:
        found = _MY_NAME_RE.match(a["holder"]) if a["mine"] else None
        if found and _PERSON_RE.match(" ".join(found.group(1).split())):
            names.add(" ".join(found.group(1).split()).lower())
    return names


def _is_me(owner: str, me: set[str]) -> bool:
    who = " ".join(str(owner).split()).lower()
    return bool(who) and (who in me or bool(toolset.project._PF_MINE_RE.fullmatch(who)) or bool(re.fullmatch(r"my action\b.*", who)))


_SMALL_WORDS = frozenset("a an and at by for from in of on the to with".split())


def _words(name: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", str(name).lower())) - _SMALL_WORDS


def _covers(digest: dict) -> dict[int, int]:
    """Which schedule steps an open action already stands for: {the step's place in digest["steps"]: the action's
    place in digest["actions"]}. A tracker and a schedule often name one piece of work twice, in different words
    ("Dedicated 20 A circuit in closet 2B", "Dedicated circuit, closet 2B"), and a list that showed both would
    count the work twice. A step is covered when an action has its name and its last day; or when an action is on
    the same side (the user's, or the same other person's), is due inside the step's days, and shares most of its
    words. Sharing a day and an owner is not enough: two different things can be due together."""
    acts, out = digest.get("actions") or [], {}
    for i, s in enumerate(digest.get("steps") or []):
        if s["done"]:
            continue
        name, words, first, last = s["name"].strip().lower(), _words(s["name"]), _day(s["start"]) or _day(s["end"]), _day(s["end"]) or _day(s["start"])
        for j, a in enumerate(acts):
            due = _day(a["due"])
            if a["task"].strip().lower() == name and a["due"] == s["end"]:
                out[i] = j
                break
            if not (due and first and first <= due <= last) or bool(a["mine"]) != bool(s.get("mine", False)):
                continue
            who, owner = " ".join(a["who"].split()).lower(), " ".join(s["owner"].split()).lower()
            if not a["mine"] and who and owner and who != owner:
                continue
            both, fewer = words & _words(a["task"]), min(len(words), len(_words(a["task"])))
            if len(both) >= 2 and len(both) * 5 >= fewer * 3:
                out[i] = j
                break
    return out


def digests(day: date | None = None) -> tuple[list[dict], list[str]]:
    """_digests, one caller at a time: the view in a window asks from its own threads while the session may be
    asking too, and both keep what they read in the same table."""
    with _LOCK:
        return _digests(day)


def _digests(day: date | None = None) -> tuple[list[dict], list[str]]:
    """(every project the user keeps, the folders of projects that could not be looked in). The projects are
    agent.projects.find_projects's, in its order, each with its number in that order and its digest for `day`
    (None for one that is not set up). Only records that changed since the last time are read, and what was
    worked out is kept for the next. After them come the projects last seen in a folder that cannot be looked
    in now, with number 0, the digest they had, and "as_of", the day it is from."""
    day = day or toolset.project._pf_today()
    seen, kept, changed = _load_seen(), {}, False
    projects, unread = agent.projects.find_projects()
    for number, project in enumerate(projects, start=1):
        project["number"], project["digest"], project["as_of"] = number, None, ""
        if not project["record"]:
            continue
        key = os.path.normcase(os.path.abspath(project["record"]))
        old = seen.get(key) if isinstance(seen.get(key), dict) and isinstance(seen[key].get("digest"), dict) else {}
        if old and old.get("stamp") == _stamps(project, str(old["digest"].get("tracker", "")), day):
            project["digest"] = old["digest"]
        else:
            project["digest"] = _make_digest(project, day)
            changed = True
        kept[key] = {"name": project["name"], "folder": project["folder"], "kept_in": project["kept_in"], "record": project["record"],
                     "stamp": _stamps(project, project["digest"].get("tracker", ""), day), "digest": project["digest"]}
    for key, entry in seen.items():      # a folder that could not be looked in keeps what was last seen of its projects
        if key in kept or not (isinstance(entry, dict) and isinstance(entry.get("digest"), dict) and isinstance(entry.get("stamp"), list) and entry["stamp"]):
            continue
        if any(agent.projects._same(str(entry.get("kept_in", "")), u) for u in unread):
            kept[key] = entry
            projects.append({"folder": str(entry.get("folder", "")), "name": str(entry.get("name", "")), "record": str(entry.get("record", "")),
                             "kept_in": str(entry.get("kept_in", "")), "old_name": False, "number": 0, "digest": entry["digest"], "as_of": str(entry["stamp"][0])})
    if changed or set(kept) != set(seen):
        _SEEN["entries"] = kept
        try:
            core.config._write_json_atomic(_seen_path(), kept)
        except OSError:
            pass
    return projects, unread


def _day(text: str) -> date | None:
    try:
        return date.fromisoformat(text) if text else None
    except ValueError:
        return None


def _chat_counts() -> dict[str, int]:
    """How many saved conversations each project has, by its folder ("" is the ones that belong to none)."""
    counts: dict[str, int] = {}
    for item in agent.sessions.resumable_sessions():
        key = os.path.normcase(os.path.abspath(item["project"])) if item.get("project") else ""
        counts[key] = counts.get(key, 0) + 1
    return counts


def _next_action(digest: dict) -> dict | None:
    """The action a project's row names: the most overdue, else the next one due, else the first open one."""
    acts = digest.get("actions") or []
    late = max(acts, key=lambda a: a["overdue"], default=None)
    if late and late["overdue"]:
        return late
    dated = [a for a in acts if _day(a["due"])]
    return min(dated, key=lambda a: a["due"]) if dated else (acts[0] if acts else None)


def _next_date(digest: dict, day: date) -> tuple[date, str] | None:
    """The next day something in the project is due, today included, with what it is."""
    ahead = [(d, f"{a['id']} {a['task']}".strip()) for a in digest.get("actions") or [] if (d := _day(a["due"])) and d >= day]
    ahead += [(d, f"Step {s['n']}, {s['name']}") for s in digest.get("steps") or [] if not s["done"] and (d := _day(s["end"])) and d >= day]
    return min(ahead, key=lambda p: p[0]) if ahead else None


def board(day: date | None = None, here: str = "") -> dict:
    """The projects board: {"rows": one per project in /project's order, "no_project": how many conversations
    belong to none, "unread": the folders of projects that could not be looked in}. A row has the project's
    number, name and folder; "set_up" (it has a record); "error" (why the record could not be read); "as_of"
    (the day the row is from, for a project whose drive is not connected now; its counts are that day's); its
    flag and why; its open and overdue actions; "late" (overdue actions and schedule steps past their end, the step of an overdue action counted once); "next" (the action to look
    at, see _next_action); "date" (the next due day and what is due); days since anything was logged;
    how many loose files are unfiled; how many conversations it has; and "here" for the one `here` is in."""
    day = day or toolset.project._pf_today()
    mine = agent.projects.project_of(here) if here else ""
    chats, rows = _chat_counts(), []
    projects, unread = digests(day)
    for p in projects:
        d = p["digest"] or {}
        row = {"number": p["number"], "name": p["name"], "folder": p["folder"], "set_up": bool(p["record"]), "old_name": p["old_name"],
               "as_of": _day(p["as_of"]), "error": d.get("error", ""), "here": bool(mine) and agent.projects._same(mine, p["folder"]),
               "chats": chats.get(os.path.normcase(os.path.abspath(p["folder"])), 0)}
        if p["digest"] and not row["error"]:
            acts = d["actions"]
            late, covered = [a for a in acts if a["overdue"]], _covers(d)
            steps = [s for i, s in enumerate(d["steps"]) if s["late"] and i not in covered]      # the step an open action is for counts once, as in Today's lists
            flag, why = d["flag"], d["why"]
            if steps and flag == "GREEN":      # the record's flag looks at actions and the log; a schedule step past its end is late too
                worst = max(steps, key=lambda s: s["late"])
                flag, why = "AMBER", f"Step {worst['n']} is {toolset.project._pf_days(worst['late'])} late"
            row.update(flag=flag, why=why, open=len(acts), overdue=len(late), late=len(late) + len(steps), next=_next_action(d),
                       date=_next_date(d, day), idle=d["idle"], unfiled=len(d["unfiled"]), stale=d["stale"])
        rows.append(row)
    return {"day": day, "rows": rows, "no_project": chats.get("", 0), "unread": unread}


def _meeting(line: str, today: str) -> str:
    """One calendar line as Today shows it: no list mark, no bold, today's date left out (every line is today),
    and "Busy" left out (it is what a meeting is unless the line says otherwise)."""
    line = agent.projects._cell(line[2:] if line.startswith("- ") else line).replace("**", "")
    when, mark, rest = line.partition("): ")
    if not mark or " (" not in when:
        return line
    when, _, busy = when.rpartition(" (")
    when = (when[len(today):].strip() if when.startswith(today) else when).replace("[ALL DAY]", "All day") or "All day"
    return f"{when}{'' if busy == 'Busy' else f' ({busy})'}: {rest}"


def meetings_today() -> list[str] | None:
    """Today's appointments from the user's own Outlook calendar, one line each, or None when they cannot be had:
    Outlook is not running (it is never started for this), its library is missing, or a rule stops the read.
    Nothing is read in dev mode, where calendar entries need a yes before they go anywhere."""
    if core.env.DEV_MODE or core.env.HEADLESS:
        return None
    try:
        client = toolset.com.client("Outlook support")
        app = client.GetActiveObject("Outlook.Application")
        folder = app.GetNamespace("MAPI").GetDefaultFolder(toolset.outlook._OL_FOLDER_CALENDAR)
        now = datetime.now()
        found, _ = toolset.outlook._calendar_events(folder, now.replace(hour=0, minute=0, second=0), now.replace(hour=23, minute=59, second=59), MAX_MEETINGS + 1)
        lines = [_meeting(line, now.strftime("%Y-%m-%d")) for _, line in sorted(found, key=lambda pair: pair[0])]
        return lines[:MAX_MEETINGS] + ([f"More than {MAX_MEETINGS} today: Outlook has the rest"] if len(lines) > MAX_MEETINGS else [])
    except Exception:
        return None


def _item(p: dict, what, who, mine, when, days, kind, code="", task="", also=(), late=0) -> dict:
    """One thing that is due, as Today's lists and the chart of the coming days name it. "code" and "task" are the
    two halves of "what": an action's number or a step's, and what is to be done. "also": the schedule steps an
    action stands for."""
    return {"project": p["name"], "number": p["number"], "folder": p["folder"], "what": what, "code": code, "task": task or what,
            "who": who, "mine": mine, "date": when, "days": days, "kind": kind, "also": list(also), "late": late}


def today(day: date | None = None, meetings: bool = True) -> dict:
    """What needs the user today, across all their projects. Lists of items, each naming its project (name,
    number, folder), what it is, whose move it is and its day: "overdue" (most days first), "due_today",
    "waiting" (with someone else for STALE_WAIT_DAYS or more and not yet overdue, longest first), "waits" (the same
    with the overdue ones kept, each with "late", its days overdue: the list a screen shows as "Waiting 14+ days"),
    "week" (due in the next WEEK_DAYS days, soonest first). A schedule step that an open action stands for (see
    _covers) is not listed: the action is, with the step's number in "also". Then "unfiled" ((project, how many loose files)), "problems"
    ((project, why its record could not be read)), "not_set_up" (names), "credits" (what the service last said
    is left, or ""), and "meetings" (see meetings_today; None when not asked for or not to be had)."""
    day = day or toolset.project._pf_today()
    out = {"day": day, "overdue": [], "due_today": [], "waiting": [], "waits": [], "week": [], "unfiled": [], "problems": [], "not_set_up": [],
           "credits": service.limits.credits_label(), "meetings": meetings_today() if meetings else None}
    for p in digests(day)[0]:
        d = p["digest"]
        if p["as_of"]:
            out["problems"].append((p["name"], f"its folder cannot be reached now (last seen {p['as_of']})"))
            continue
        if d is None:
            out["not_set_up"].append(p["name"])
            continue
        if d.get("error"):
            out["problems"].append((p["name"], d["error"]))
            continue
        covered = _covers(d)
        also = {}
        for i, j in covered.items():
            also.setdefault(j, []).append(f"Step {d['steps'][i]['n']}")

        def item(*said):
            return _item(p, *said)

        for j, a in enumerate(d["actions"]):
            what, due, steps = f"{a['id']} {a['task']}".strip(), _day(a["due"]), also.get(j, ())
            if a["overdue"]:
                out["overdue"].append(item(what, a["who"], a["mine"], due, a["overdue"], "action", a["id"], a["task"], steps))
            elif due == day:
                out["due_today"].append(item(what, a["who"], a["mine"], due, 0, "action", a["id"], a["task"], steps))
            elif due and day < due <= day + timedelta(days=WEEK_DAYS):
                out["week"].append(item(what, a["who"], a["mine"], due, (due - day).days, "action", a["id"], a["task"], steps))
            if not a["mine"] and (a["waiting"] or 0) >= STALE_WAIT_DAYS:
                out["waits"].append(item(what, a["who"], False, due, a["waiting"], "action", a["id"], a["task"], steps, a["overdue"]))
                if not a["overdue"]:
                    out["waiting"].append(item(what, a["who"], False, due, a["waiting"], "action", a["id"], a["task"], steps))
        for i, s in enumerate(d["steps"]):
            what, end = f"Step {s['n']}, {s['name']}", _day(s["end"])
            if s["done"] or not end or i in covered:
                continue
            if s["late"]:
                out["overdue"].append(item(what, s["owner"], s.get("mine", False), end, s["late"], "step", f"Step {s['n']}", s["name"]))
            elif end == day:
                out["due_today"].append(item(what, s["owner"], s.get("mine", False), end, 0, "step", f"Step {s['n']}", s["name"]))
            elif day < end <= day + timedelta(days=WEEK_DAYS):
                out["week"].append(item(what, s["owner"], s.get("mine", False), end, (end - day).days, "step", f"Step {s['n']}", s["name"]))
        if d["unfiled"]:
            out["unfiled"].append((p["name"], len(d["unfiled"])))
    out["overdue"].sort(key=lambda i: (-i["days"], not i["mine"]))      # of two things as late as each other, the user's own is first
    out["due_today"].sort(key=lambda i: not i["mine"])
    out["waiting"].sort(key=lambda i: -i["days"])
    out["waits"].sort(key=lambda i: -i["days"])
    out["week"].sort(key=lambda i: (i["days"], not i["mine"]))
    return out


def ahead(day: date | None = None, days: int = AHEAD_DAYS) -> dict:
    """What a chart of the coming days is drawn from: {"days": one entry for each of the next `days` days, today
    first, with how many things are due that day that are the user's ("mine") and someone else's ("others") and
    the things themselves ("items", made as Today's lists make theirs and the user's first, so the day's list can be
    shown: Today's lists stop at a week and the chart runs on),
    "plans": one entry per project that has a schedule, with its board number, name and steps (number, name,
    owner, first and last day, whether it is done, how many days late, state)}. An action and the schedule step
    of the same name that fall due on the same day count once, as on Today's lists (see _covers); a task that comes
    round again on another day, or two actions with the same words, count each time. "items" holds exactly what was
    counted, one for one, so a day's rows are as many as its column says: a step an action stands for is not an item,
    its number is in the action's "also". A project whose folder cannot
    be reached now adds nothing to the days (what is due there is not known), but its last-seen schedule is in
    "plans", with "as_of", the day it is from, and number 0: "folder" tells such plans apart."""
    day = day or toolset.project._pf_today()
    counts = {day + timedelta(days=n): {"mine": 0, "others": 0, "items": []} for n in range(days)}
    plans = []
    for p in digests(day)[0]:
        d = p["digest"]
        if d is None or d.get("error"):
            continue
        covered = _covers(d)         # the steps an action stands for: counted once, as the action
        also = {}
        for i, j in covered.items():
            also.setdefault(j, []).append(f"Step {d['steps'][i]['n']}")
        acted = {}                       # (the words, the day) of each action counted, and its item: a step of that name due that day is the same work
        for j, a in enumerate([] if p["as_of"] else d["actions"]):
            when = _day(a["due"])
            if when in counts:
                counts[when]["mine" if a["mine"] else "others"] += 1
                counts[when]["items"].append(_item(p, f"{a['id']} {a['task']}".strip(), a["who"], a["mine"], when, (when - day).days, "action", a["id"], a["task"], also.get(j, ())))
                acted.setdefault((a["task"].strip().lower(), when), counts[when]["items"][-1])
        for i, s in enumerate([] if p["as_of"] else d["steps"]):
            when = _day(s["end"])
            if s["done"] or i in covered or when not in counts:
                continue
            same = acted.get((s["name"].strip().lower(), when))
            if same:                     # not counted again: the action's row names the step beside its own number
                if f"Step {s['n']}" not in same["also"]:
                    same["also"].append(f"Step {s['n']}")
                continue
            counts[when]["mine" if s.get("mine") else "others"] += 1
            counts[when]["items"].append(_item(p, f"Step {s['n']}, {s['name']}", s["owner"], s.get("mine", False), when, (when - day).days, "step", f"Step {s['n']}", s["name"]))
        steps = [{"n": s["n"], "name": s["name"], "owner": s["owner"], "start": s["start"] or s["end"], "end": s["end"] or s["start"],
                  "done": bool(s["done"]), "late": s["late"], "state": s["state"]} for s in d["steps"] if s["start"] or s["end"]]
        if steps:
            plans.append({"number": p["number"], "name": p["name"], "folder": p["folder"], "as_of": _day(p["as_of"]), "steps": steps})
    for n in counts.values():
        n["items"].sort(key=lambda i: not i["mine"])       # the user's own first, as on Today's lists
    return {"day": day, "days": [{"date": when, **n} for when, n in counts.items()], "plans": plans}


def page(folder: str, day: date | None = None) -> dict | None:
    """One project's page, for the project folder `folder`: its name, record and digest (flag, actions, steps,
    overview, last log, unfiled files; or "error"), whether the record has its old name, and its saved
    conversations with their /resume numbers. None when the folder has no record."""
    day = day or toolset.project._pf_today()
    record = agent.projects.record_of(folder)
    if not record:
        return None
    project = {"folder": folder, "record": record}
    digest = _make_digest(project, day)      # one record, read now: a page is asked for by someone about to act on it
    chats = [(n, item) for n, item in enumerate(agent.sessions.resumable_sessions(), start=1)
             if item.get("project") and agent.projects._same(item["project"], folder)]
    return {"day": day, "name": agent.projects.project_name(folder), "folder": folder, "record": record,
            "old_name": toolset.project._pf_old_name(record), "digest": digest, "chats": chats, "next_date": None if digest.get("error") else _next_date(digest, day)}
