"""The project record (PROJECT.md): update_project and project_status."""

from datetime import datetime, timedelta
import hashlib
import json
import math
import os
import re
from rich import box
from rich.cells import cell_len
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

import eustace.toolset.tracker  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, security, toolset, ui

# =====================================================================
# PROJECT RECORD (PROJECT.md): update_project, project_status
#
# One plain-text file per project folder holds what the project tracker workbook holds: every table of the
# workbook as a markdown table under "## <sheet>" (or "## <sheet> / <title above the table>" on a sheet with
# several tables), with the same column headers. A table or a column that the workbook does not have lives in
# the file only (a schedule, the date an action was opened). Eustace reads and writes this file; the workbook is
# kept in step with it by update_project, which never deletes a workbook row and never writes a row number the
# model supplied.
#
# Which side changed is known from a hash of the shared cells, stored in the file at the end of every update:
#   - only the workbook differs from it: the user edited the workbook by hand, and the file takes those edits;
#   - only the file differs from it: the workbook takes the file's;
#   - both differ: each differing cell is taken from whichever was saved last, and the result names every one.
# What a call itself changes always wins. The workbook is saved first and the file second, so a failure between
# the two leaves the workbook ahead, which the next update reads as a hand edit and folds in.
#
# The file was named _project.md before 2.28. A folder's record is still read under that name; the first
# update that writes it saves it as PROJECT.md and removes the old file, in the one approval (see _pf_record).
# =====================================================================

PF_NAME = "PROJECT.md"
PF_OLD_NAME = "_project.md"      # the record's name before 2.28: read for good, renamed by the first write
# Two tables of the record are Eustace's memory of the project, kept in the file only (agent.memory writes them):
PF_NOTES, PF_NOTES_HEADERS = "Notes for Eustace", ["Note", "Added"]      # short lines worth knowing next time
PF_CHATS, PF_CHATS_HEADERS = "Eustace Log", ["Date", "Asked", "Changed", "Chat"]      # a line per conversation that changed something
PF_IGNORED, PF_IGNORED_HEADERS = "Ignored Files", ["File", "Ignored"]      # loose files the user said not to list as unfiled (agent.filing)
PF_FACTS = "PROJECT.facts.json"      # beside the record: what each document was found to say, read once (agent.connections)
PF_MAX_NOTES, PF_NOTE_CHARS = 40, 160      # notes are never dropped unseen: past the most, the user says which go
_PF_DONE: list[str] = []      # the changes update_project has saved since agent.memory last took them for its line
PF_MAX_TABLE_ROWS = 2000      # a table longer than this is not a tracker table; it is left out of the file
PF_RED_IDLE, PF_AMBER_IDLE, PF_RED_OVERDUE = 30, 14, 14     # days: see _pf_flag
PF_VIEWS = ("summary", "actions", "schedule", "check")
PF_CHECK_EXTS = (".msg", ".pdf", ".docx", ".txt", ".md", ".eml")   # the documents the check view reads for figures
PF_CHECK_MAX_FILES, PF_CHECK_MAX_BYTES, PF_CHECK_DEPTH = 200, 20 * 1024 * 1024, 3
_PF_NOT_DONE = ("", "-", "no", "n")                # what an unfinished step's Done cell holds
_PF_OPENED = ("opened", "asked", "since", "requested")
# The column that says who an action is awaiting action from. "court" is the heading older records gave it
# ("Ball In Whose Court?"); those are read as they always were.
_PF_HOLDER = ("action owner", "awaiting action", "court")
_PF_OWN_TABLE_RE = re.compile(r"\b(critical path|dependenc(?:y|ies)|gantt)\b", re.I)   # tables a model invents for what Schedule holds
_PF_MONEY_RE = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{2})(?!\d))?")
_PF_MONEY_NOT_RE = re.compile(r"\.?\d|\s?(?:[kmb]\b|thousand|million|billion)", re.I)   # $1.5M, $40K: not an exact figure
_PF_CLOSED_RE = re.compile(r"\b(closed|complete|completed|done|cancell?ed)\b", re.I)
_PF_MINE_RE = re.compile(r"\b(my|me|mine)\b", re.I)
_PF_RULE_RE = re.compile(r"\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*")
_PF_DATE_ONLY_RES = [re.compile(p.pattern + r"(?:[\sT,@]*\d{1,2}:?\d{2})?") for p in toolset.tracker._XL_DATE_RES]


class _PfTable:
    """One "## title" section of a project record: a table, and any lines of text written with it."""

    def __init__(self, title: str, headers: list[str] | None = None, rows: list[list[str]] | None = None):
        self.title, self.headers, self.rows, self.notes, self.ruled = title, headers or [], rows or [], [], False

    def col(self, header) -> int | None:
        return next((i for i, h in enumerate(self.headers) if toolset.tracker._xl_norm(h) == toolset.tracker._xl_norm(header)), None)

    def find(self, *words: str) -> int | None:
        """The column whose header has a word that starts with one of `words`, the earlier of them first."""
        for w in words:
            for i, h in enumerate(self.headers):
                if any(part.startswith(w) for part in re.findall(r"[a-z0-9]+", toolset.tracker._xl_norm(h))) or (" " in w and w in toolset.tracker._xl_norm(h)):
                    return i
        return None

    @property
    def sheet(self) -> str:
        return self.title.partition("/")[0].strip()

    @property
    def section(self) -> str:
        return self.title.partition("/")[2].strip()


def _pf_today():
    return datetime.now().date()


def _pf_text(value) -> str:
    """A value from the model or a workbook cell as the file holds it: one line, no pipes to break the table."""
    if isinstance(value, bool) or value is None:
        return "" if value is None else str(value)
    return toolset.tracker._xl_text(value if isinstance(value, (str, datetime)) else json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value))


def _pf_day(text: str) -> datetime | None:
    """The date a cell stands for when the cell is a date and nothing else."""
    text = re.sub(r"^[A-Za-z]{3,9}\.?,\s*", "", text.strip())
    return toolset.tracker._xl_date(text) if text and any(p.fullmatch(text) for p in _PF_DATE_ONLY_RES) else None


def _pf_canon(text: str) -> str:
    """Cell text as rows are matched: a date by the day it names however it is written, other text without
    regard to case and spacing."""
    when = _pf_day(text)
    return toolset.tracker._xl_text(when) if when else toolset.tracker._xl_norm(text)


def _pf_same(a: str, b: str) -> bool:
    """Whether two cells hold the same thing: the same text, or the same date written two ways."""
    return a == b or (_pf_day(a) is not None and _pf_day(a) == _pf_day(b))


def _pf_parse(text: str) -> tuple[dict, list[str], list[_PfTable]]:
    """(facts at the top, lines before the first section, sections) of a project record. ValueError names the
    line that cannot be read."""
    lines = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    meta, start = {}, 0
    if lines and lines[0].strip() == "---":
        end = next((n for n in range(1, len(lines)) if lines[n].strip() == "---"), None)
        if end is None:
            raise ValueError("the block at the top that starts with --- has no closing --- line")
        for line in lines[1:end]:
            key, colon, value = line.partition(":")
            if colon and key.strip():
                meta[key.strip()] = value.strip()
        start = end + 1
    preamble, tables, current = [], [], None
    for n, line in enumerate(lines[start:], start=start + 1):
        if line.startswith("## "):
            current = _PfTable(" ".join(line[3:].split()))
            if not current.title or any(toolset.tracker._xl_norm(t.title) == toolset.tracker._xl_norm(current.title) for t in tables):
                raise ValueError(f"line {n}: " + (f"a second section is named '{current.title}'" if current.title else "a section has no name"))
            tables.append(current)
        elif current is None:
            preamble.append(line)
        elif line.lstrip().startswith("|"):
            body = line.strip()[1:]
            cells = [" ".join(c.replace("&#124;", "|").replace("&amp;#124;", "&#124;").split()) for c in (body[:-1] if body.endswith("|") else body).split("|")]
            if not current.headers:
                if not all(cells) or len({toolset.tracker._xl_norm(c) for c in cells}) != len(cells):
                    raise ValueError(f"line {n}: the column headers of '{current.title}' must all be named, each differently")
                current.headers = cells
            elif not current.ruled and not current.rows and _PF_RULE_RE.fullmatch(line):
                current.ruled = True
            elif len(cells) > len(current.headers):
                raise ValueError(f"line {n}: {len(cells)} cells under the {len(current.headers)} column headers of '{current.title}'")
            elif any(cells):
                current.rows.append(cells + [""] * (len(current.headers) - len(cells)))
        else:
            current.notes.append(line)
    return meta, preamble, tables


def _pf_render(meta: dict, preamble: list[str], tables: list[_PfTable]) -> str:
    def trimmed(lines):
        text = "\n".join(lines).strip("\n")
        return [text, ""] if text.strip() else []

    cell = lambda v: " ".join(str(v).split()).replace("&#124;", "&amp;#124;").replace("|", "&#124;")     # a pipe would end the cell
    out = ["---", *(f"{k}: {v}" for k, v in meta.items()), "---", "", *trimmed(preamble)]
    for t in tables:
        out.append(f"## {t.title}")
        if t.headers:
            out.append("| " + " | ".join(map(cell, t.headers)) + " |")
            out.append("|" + "|".join(" --- " for _ in t.headers) + "|")
            out += ["| " + " | ".join(map(cell, row)) + " |" for row in t.rows]
        out += ["", *trimmed(t.notes)]
    return "\n".join(out).rstrip("\n") + "\n"


def _pf_paths(path: str) -> tuple[str | None, str | None, str | None]:
    """(project folder, path of its record, None) for a path that names either, or (None, None, error)."""
    target, err = security.paths._resolve_model_path(path)
    if err:
        return None, None, err
    if security.paths._is_sensitive_canon(target) or security.paths._is_sensitive_canon(os.path.join(target, PF_NAME)):
        return None, None, f"Security Error: '{path}' matches a protected secrets or deny-list pattern and will not be read."
    if os.path.basename(target).lower() in (PF_NAME.lower(), PF_OLD_NAME):
        return os.path.dirname(target), _pf_record(os.path.dirname(target)), None    # whichever name was given, the folder's record
    if os.path.isdir(target):
        return target, _pf_record(target), None
    return None, None, f"Error: '{path}' is not a project folder or a {PF_NAME} file."


def _pf_record(folder: str) -> str:
    """The path of a project folder's record: PROJECT.md, or the file under the record's old name when the folder
    has only that one, or PROJECT.md again for a folder that has no record yet."""
    new, old = os.path.join(folder, PF_NAME), os.path.join(folder, PF_OLD_NAME)
    return old if os.path.isfile(old) and not os.path.isfile(new) else new


def _pf_old_name(target: str) -> bool:
    return os.path.basename(target).lower() == PF_OLD_NAME


def _pf_unused_old(folder: str, target: str) -> list[str]:
    """What to say about a folder that has the record under both names: only PROJECT.md is read."""
    if _pf_old_name(target) or not os.path.isfile(os.path.join(folder, PF_OLD_NAME)):
        return []
    return [f"This folder also has {PF_OLD_NAME}, the record's old name. It is not read or changed: {PF_NAME} is the record. "
            "Tell the user, so they can delete the old file once they have checked it holds nothing they still need."]


def _pf_find_tracker(folder: str, named: str) -> str:
    """The tracker workbook of a project folder: the one named (a path, or a name inside the folder), else the
    only workbook in the folder with 'tracker' in its name, else the only workbook there. '' when the folder has
    none; ValueError when it cannot tell which."""
    if named.strip():
        inside = os.path.join(folder, named.strip())
        return inside if os.path.isfile(inside) or not os.path.isabs(os.path.expanduser(named.strip())) else named.strip()
    books = sorted(n for n in os.listdir(folder) if n.lower().endswith((".xlsx", ".xlsm")) and not n.startswith("~$"))
    likely = [n for n in books if "tracker" in n.lower()] or books
    if len(likely) > 1:
        raise ValueError(f"this folder has {len(likely)} workbooks ({', '.join(likely)}). Pass 'tracker' with the name of the project tracker")
    return os.path.join(folder, likely[0]) if likely else ""


def _pf_sheet_tables(grid: dict) -> list[tuple[str, toolset.tracker._XlTable]]:
    """Every table of a sheet as (the title written above it or '', the table): a row with two or more cells
    starts a table, which runs to the first blank row or banner; a row with one cell is a title."""
    banner, found, title, done = toolset.tracker._xl_banner(grid), [], "", 0
    for r in sorted(grid):
        if r <= done:
            continue
        if toolset.tracker._xl_is_banner(grid[r], banner):
            title = ""
        elif len(grid[r]) < 2:
            title = toolset.tracker._xl_text(next(iter(grid[r].values())))
        else:
            names = {c: toolset.tracker._xl_text(v) for c, v in sorted(grid[r].items())}
            cols: dict = {}
            for c, name in names.items():
                cols.setdefault(toolset.tracker._xl_norm(name), c)
            done = r
            while (under := {c: v for c, v in grid.get(done + 1, {}).items() if min(names) <= c <= max(names)}) and not toolset.tracker._xl_is_banner(under, banner):
                done += 1
            found.append((title, toolset.tracker._XlTable(r, done, cols, names)))
            title = ""
    return found


def _pf_locate(grid: dict, headers: list[str], section: str) -> toolset.tracker._XlTable:
    """The workbook table a section of the record mirrors: the one whose header row shares the most column
    headers with it. ValueError when the sheet has no such table or more than one."""
    wanted = {toolset.tracker._xl_norm(h) for h in headers}
    hits, row = max(((len(wanted & {toolset.tracker._xl_norm(v) for v in cells.values()}), -r) for r, cells in grid.items()), default=(0, 0))
    if hits < min(2, len(wanted)):
        raise ValueError("no row of column headers on the sheet matches its columns")
    present = {toolset.tracker._xl_norm(v) for v in grid[-row].values()}
    return toolset.tracker._xl_find_table(grid, [h for h in headers if toolset.tracker._xl_norm(h) in present], section)


def _pf_wb_rows(ws, table: toolset.tracker._XlTable, cols: list[int]) -> list[tuple[int, list[str], set]]:
    """(row number, the text of each of `cols`, the positions among them that hold a formula) for each data row."""
    out = []
    for r in range(table.header + 1, table.last + 1):
        cells = [ws.cell(r, c) for c in cols]
        out.append((r, ["(formula)" if c.data_type == "f" and not isinstance(c.value, str) else toolset.tracker._xl_text(c.value) for c in cells],
                    {i for i, c in enumerate(cells) if c.data_type == "f"}))
    return out


def _pf_pick(tables: list[_PfTable], name: str) -> _PfTable | None:
    """The section a model means by `name`: its full title, else its sheet name, else the only title containing it."""
    for same in (lambda t: toolset.tracker._xl_norm(t.title) == toolset.tracker._xl_norm(name), lambda t: toolset.tracker._xl_norm(t.sheet) == toolset.tracker._xl_norm(name),
                 lambda t: toolset.tracker._xl_norm(name) in toolset.tracker._xl_norm(t.title)):
        hits = [t for t in tables if same(t)]
        if len(hits) == 1:
            return hits[0]
        if hits:
            raise ValueError(f"{len(hits)} tables are named like '{name}': {'; '.join(t.title for t in hits)}. Use the full name")
    return None


def _pf_note_problem(table: _PfTable | None, note: str) -> str:
    """Why a new note cannot be kept ("" when it can): it is empty or long, or the project has all it keeps."""
    if not note.strip():
        return "a note needs its words in the 'Note' column"
    if len(note) > PF_NOTE_CHARS:
        return f"a note is one short line, at most {PF_NOTE_CHARS} characters; this one has {len(note)}. Say it shorter"
    if table is not None and len(table.rows) >= PF_MAX_NOTES:
        return (f"this project already has {PF_MAX_NOTES} notes, the most it keeps, and none is dropped without the user choosing. "
                "Tell the user that /notes lists them and /notes remove <number> drops one")
    return ""


def _pf_apply(tables: list[_PfTable], changes: list[dict], create: bool, marks: dict, notes: list[str] | None = None) -> list[str]:
    """Makes the changes a call asked for in the record's tables. marks gets, per changed row (by id), the row as
    it was before the call (None for a new row) and the columns the call set. Returns one line per change.
    ValueError says what the model has to correct. notes gets what the call left in the schedule that the user
    should hear about."""
    done, started = [], []
    for n, change in enumerate(changes, start=1):
        name, find, values = str(change.get("table") or ""), change.get("find") or {}, change["values"]
        table = _pf_pick(tables, name)
        noting = toolset.tracker._xl_norm(name) == toolset.tracker._xl_norm(PF_NOTES)
        if table is None and noting:      # the notes table is there for the asking
            table = _PfTable(PF_NOTES, list(PF_NOTES_HEADERS))
            tables.append(table)
        if table is None:
            if not create or find or not name.strip() or "/" in name:
                raise ValueError(f"change {n}: no table named '{name}'. Tables: {'; '.join(t.title for t in tables) or '(none)'}"
                                 + ("" if find else ". Pass create=true to start a new table kept in this file only"))
            if _PF_OWN_TABLE_RE.search(name):
                raise ValueError(f"change {n}: what a step waits on is kept in the 'Depends on' column of the Schedule table, which the "
                                 f"schedule view draws, not in a table named '{name}'. Put each step in 'Schedule' with the steps it "
                                 "depends on (their Step numbers) in 'Depends on'")
            table = _PfTable(" ".join(name.split()), [" ".join(str(k).split()) for k in values])
            tables.append(table)
            started.append(table)
        for header in [*find, *values]:
            if table.col(header) is None:
                if not create or header in find or not str(header).strip():
                    raise ValueError(f"change {n}: '{table.title}' has no column '{header}'. Its columns: {' | '.join(table.headers)}"
                                     + ("" if header in find else ". Pass create=true to add a column kept in this file only"))
                table.headers.append(" ".join(str(header).split()))
                for row in table.rows:
                    row.append("")
        new = {table.col(h): _pf_text(v) for h, v in values.items()}
        where = {table.col(h): _pf_text(v) for h, v in find.items()} or ({0: new[0]} if new.get(0) else None)
        rows = [r for r in table.rows if all(_pf_same(r[c], v) or _pf_canon(r[c]) == _pf_canon(v) for c, v in where.items())] if where else []
        if len(rows) > 1 or (find and not rows):
            said = ", ".join(f"'{table.headers[c]}' = '{v}'" for c, v in where.items())
            if rows:
                raise ValueError(f"change {n}: {len(rows)} rows of '{table.title}' have {said}. " + ("Add another column to 'find'" if find else "Pass 'find' with two columns") + " to single one out")
            held = list(dict.fromkeys(r[next(iter(where))] for r in table.rows if r[next(iter(where))]))
            raise ValueError(f"change {n}: no row of '{table.title}' has {said}. '{table.headers[next(iter(where))]}' holds: {'; '.join(held[:40]) or '(nothing)'}")
        if rows:
            row = rows[0]
            if all(row[c] == v for c, v in new.items()):
                continue
            was, cols = marks.setdefault(id(row), (list(row), set()))
            cols.update(c for c, v in new.items() if row[c] != v)
            for c, v in new.items():
                row[c] = v
            done.append(f"~ {table.title}: {' | '.join(row)}")
        else:
            row = [new.get(c, "") for c in range(len(table.headers))]
            if not any(row):
                raise ValueError(f"change {n}: the new row for '{table.title}' is empty")
            if noting:
                problem = _pf_note_problem(table, row[0])
                if problem:
                    raise ValueError(f"change {n}: {problem}")
                added = table.col(PF_NOTES_HEADERS[1])
                if added is not None and not row[added]:
                    row[added] = f"{_pf_today():%Y-%m-%d}"
            opened = table.find(*_PF_OPENED) if table.find(*_PF_HOLDER) is not None else None
            if opened is not None and not row[opened]:          # waiting time is counted from the day an action is opened
                row[opened] = f"{_pf_today():%Y-%m-%d}"
            days = [_pf_day(r[0]) for r in table.rows]
            when = _pf_day(row[0])
            at = len(table.rows)
            if when and days and all(days) and days == sorted(days):      # a dated log stays in date order
                at = sum(d <= when for d in days)
            table.rows.insert(at, row)
            marks[id(row)] = (None, set(range(len(row))))
            done.append(f"+ {table.title}: {' | '.join(row)}")
    schedule, col = _pf_schedule(tables)
    for table in started:
        if table is schedule or re.search(r"\bschedule\b", table.title, re.I):
            lacks = [h for h, i in (("Step", 0 if _PfTable("", table.headers[:1]).find("start", "end", "finish", "date", *_PF_STEP_DONE) is None else None),
                                    ("Name", table.find(*_PF_STEP_NAME)), ("Start", table.find("start")),
                                    ("End", table.find("end", "finish")), ("Done", table.find(*_PF_STEP_DONE))) if i is None]
            if lacks:
                raise ValueError(f"the new table '{table.title}' (columns: {' | '.join(table.headers)}) lacks {', '.join(lacks)}. A schedule has the "
                                 "columns Step, Name, Phase, Owner, Start, End, Done and Depends on, with Step first: Step is a short number, "
                                 "Start and End are dates written like 2027-01-11, Done is the date the step finished (empty until it has), "
                                 "and Depends on lists the Step numbers that must finish first. Send every step again with those columns")
    if schedule and any(id(row) in marks for row in schedule.rows):
        wrong = [text for row, hard, text in _pf_schedule_problems(tables, _pf_today()) if hard and (row is None or id(row) in marks)]
        if wrong:
            raise ValueError(f"the schedule cannot be saved like this. {' '.join(wrong).rstrip('.')}")
        if notes is not None:
            notes += ["Check the schedule: " + text for row, hard, text in _pf_schedule_problems(tables, _pf_today()) if not hard]
    return done


def _pf_links(wb, grids: dict, tables: list[_PfTable], notes: list[str]) -> list[tuple]:
    """[(section, worksheet, workbook table, [(column of the section, column of the sheet)])] for every section of
    the record that mirrors a table of the workbook: its name is a sheet's, and its headers are a table's there."""
    sheets = {toolset.tracker._xl_norm(ws.title): ws for ws in wb.worksheets}
    out = []
    for t in tables:
        ws = sheets.get(toolset.tracker._xl_norm(t.sheet))
        if ws is None or not t.headers:
            continue
        try:
            found = _pf_locate(grids[ws.title], t.headers, t.section)
        except ValueError as e:
            notes.append(f"'{t.title}' was left as it is: {e}.")
            continue
        if any(found.header == f.header and ws is w for _, w, f, _ in out):
            notes.append(f"'{t.title}' was left as it is: another section already mirrors that table.")
            continue
        out.append((t, ws, found, [(i, found.cols[toolset.tracker._xl_norm(h)]) for i, h in enumerate(t.headers) if toolset.tracker._xl_norm(h) in found.cols]))
    return out


def _pf_digest(links: list[tuple], book: bool) -> str:
    """A hash of the cells the record and the workbook share, as the workbook (book) or the record holds them."""
    parts = []
    for t, ws, found, shared in links:
        rows = [texts for _, texts, _ in _pf_wb_rows(ws, found, [c for _, c in shared])] if book else \
               [[r[i] for i, _ in shared] for r in t.rows if any(r)]
        parts.append([toolset.tracker._xl_norm(t.title), [toolset.tracker._xl_norm(t.headers[i]) for i, _ in shared], rows])
    return hashlib.sha256(json.dumps(sorted(parts), ensure_ascii=False).encode("utf-8")).hexdigest()[:12]


def _pf_take_in(wb, grids: dict, tables: list[_PfTable], stamp: str, notes: list[str]) -> tuple[bool, bool, dict, list[str]]:
    """First half of bringing a record and its workbook into step. Works out which side was changed by hand since
    the last update (stamp is the hash stored then), then adds to the record every table and column the workbook
    has and the record lacks. Returns (the record changed, the workbook changed, {id of a section: the columns
    just added to it, which the workbook fills}, the names of the tables just added)."""
    links = _pf_links(wb, grids, tables, [])
    file_changed = bool(links) and _pf_digest(links, False) != stamp
    book_changed = not stamp or _pf_digest(links, True) != stamp
    mirrored = {(ws.title, found.header) for _, ws, found, _ in links}
    fresh, added = {}, []
    for ws in wb.worksheets:
        on_sheet = _pf_sheet_tables(grids[ws.title])
        for title, found in on_sheet:
            if (ws.title, found.header) in mirrored:
                continue
            name = f"{ws.title} / {title}" if len(on_sheet) > 1 and title else ws.title
            long = found.last - found.header > PF_MAX_TABLE_ROWS
            if long or any(toolset.tracker._xl_norm(t.title) == toolset.tracker._xl_norm(name) for t in tables):
                notes.append(f"A table on sheet '{ws.title}' (header row {found.header}) is not in the record: "
                             + ("it is too long." if long else f"the record already has a section named '{name}' that does not match it."))
                continue
            cols = sorted(found.cols.values())
            tables.append(_PfTable(name, [found.names[c] for c in cols], [texts for _, texts, _ in _pf_wb_rows(ws, found, cols)]))
            added.append(name)
    for t, ws, found, shared in links:
        for c in sorted(found.cols.values()):
            if t.col(found.names[c]) is None:
                fresh.setdefault(id(t), set()).add(len(t.headers))
                t.headers.append(found.names[c])
                for row in t.rows:
                    row.append("")
    return file_changed, book_changed, fresh, added


def _pf_merge(wb, grids: dict, tables: list[_PfTable], marks: dict, fresh: dict, file_changed: bool, book_changed: bool,
              file_newer: bool, notes: list[str]) -> tuple[dict, list[str], list[str], list[str], str]:
    """Second half: decides cell by cell which side is kept (see the top of this section; marks are the rows this
    call changed, which always win), changes the workbook in memory, and then makes each mirrored section read
    what its workbook table reads, row for row, with the record's own columns beside them. Returns (changes for
    _xl_checked, what the workbook got, what the record took from the workbook, cells where both sides had
    changed, the new hash). ValueError when a row cannot be written; the workbook in memory is then half changed."""
    took, conflicts, gave, plans = [], [], [], []
    for t, ws, found, shared in _pf_links(wb, grids, tables, notes):
        book = _pf_wb_rows(ws, found, [c for _, c in shared])
        mine = [(row, [(marks.get(id(row), (row,))[0] or row)[i] for i, _ in shared]) for row in t.rows if any(row)]
        key = lambda texts, k: tuple(map(_pf_canon, texts[:k]))
        width = next((k for k in (1, 2) if k < len(shared) and all(len({key(texts, k) for texts in side}) == len(side)
                                                                   for side in ([b[1] for b in book], [m[1] for m in mine]))), len(shared))
        waiting: dict = {}
        for b in book:
            waiting.setdefault(key(b[1], width), []).append(b)
        plan = {"t": t, "ws": ws, "found": found, "shared": shared, "updates": {}, "inserts": [], "pairs": []}
        plans.append(plan)
        matched, lone = [], []
        for row, base in mine:
            match = waiting.get(key(base, width))
            matched.append((row, match.pop(0))) if match else lone.append((row, base))
        left = sorted(b for group in waiting.values() for b in group)
        # A row whose key was retyped on one side matches nothing by key. It is the same row as a leftover on the
        # other side when nearly all the rest of its text is still there; taken as new it would leave the old one
        # behind. Rows with little text beside the key are not paired: two of those can agree by chance.
        rest = slice(width, None) if width < len(shared) else slice(None)
        for row, base in list(lone):
            alike = lambda b: sum(len(x) for x, y in zip(base[rest], b[1][rest]) if x and _pf_same(x, y))
            best = max(left, key=alike, default=None)
            size = sum(map(len, base[rest]))
            if best and marks.get(id(row), (row,))[0] is not None and size >= 12 and alike(best) >= 0.8 * size:
                matched.append((row, best))
                left.remove(best)
                lone = [pair for pair in lone if pair[0] is not row]
        for row, _ in lone:
            was, touched = marks.get(id(row), (row, set()))
            if was is None or touched or file_changed or not book_changed:
                plan["inserts"].append(row)
            else:
                took.append(f"- {t.title}: {' | '.join(row).rstrip(' |')} (no longer in the tracker)")
        for row, (r, texts, formulas) in matched:
            touched = marks.get(id(row), (row, set()))[1]
            plan["pairs"].append((row, r))
            for j, (i, c) in enumerate(shared):
                if _pf_same(row[i], texts[j]):
                    continue
                keep_file = i in touched or (i not in fresh.get(id(t), ()) and file_changed and (file_newer or not book_changed))
                if j in formulas:
                    if keep_file:
                        notes.append(f"'{t.headers[i]}' of {row[0] or 'a row'} in '{t.title}' is a formula in the tracker and was left alone; change it in Excel.")
                elif keep_file:
                    plan["updates"][(r, c)] = row[i]
                    if i not in touched and book_changed:
                        conflicts.append(f"{t.title}, {row[0]}, '{t.headers[i]}': kept '{row[i]}' from the record; the tracker had '{texts[j]}'")
                elif i in fresh.get(id(t), ()):
                    continue
                elif file_changed:
                    conflicts.append(f"{t.title}, {row[0]}, '{t.headers[i]}': kept '{texts[j]}' from the tracker; the record had '{row[i]}'")
                else:
                    took.append(f"~ {t.title}, {row[0]}, '{t.headers[i]}': {texts[j]}")
        for r, texts, _ in left:
            if file_changed and not book_changed:
                notes.append(f"A row of '{t.title}' is gone from the record but still in the tracker, so it is back in the record: "
                             f"{' | '.join(texts)}. Rows are never deleted from a workbook; delete it in Excel if it should go.")
            elif book_changed:
                took.append(f"+ {t.title}: {' | '.join(texts)}")

    # Change the workbook, the lowest table of each sheet first so that the row numbers above it stay true.
    changes: dict = {}
    for plan in sorted(plans, key=lambda p: -p["found"].header):
        t, ws, found, shared = plan["t"], plan["ws"], plan["found"], plan["shared"]
        expect, moved = {}, (lambda r: r)
        for (r, c), text in plan["updates"].items():
            cell = toolset.tracker._xl_cell(ws, r, c)
            toolset.tracker._xl_set(cell, toolset.tracker._xl_value(text, cell.value))
            expect[(cell.row, cell.column)] = cell.value
            gave.append(f"~ {t.title}, row {r}, '{found.names[c]}': {text}")
        for r in sorted({r for r, _ in plan["updates"]}):
            if ws.row_dimensions[r].height is not None:
                toolset.tracker._xl_fit_height(ws, r, at_least=ws.row_dimensions[r].height)
        if plan["inserts"]:
            rows = [{found.names[c]: row[i] for i, c in shared if row[i]} for row in plan["inserts"]]
            if not all(rows):
                raise ValueError(f"a new row of '{t.title}' has nothing in the columns the tracker has")
            _, added, moved, _, _, at = toolset.tracker._xl_add_rows(wb, ws, grids[ws.title], found, rows)
            expect = {(moved(r), c): v for (r, c), v in expect.items()} | added
            plan["pairs"] = [(row, moved(r)) for row, r in plan["pairs"]] + list(zip(plan["inserts"], at))
            gave += [f"+ {t.title}: {'; '.join(row.values())}" for row in rows]
            for below in plans:                  # tables further down the same sheet moved with their rows
                if below["ws"] is ws and below["found"].header > found.header:
                    below["pairs"] = [(row, moved(r)) for row, r in below["pairs"]]
        earlier, before = changes.get(ws.title, ({}, lambda r: r))
        changes[ws.title] = ({(moved(r), c): v for (r, c), v in earlier.items()} | expect, lambda r, a=before, b=moved: b(a(r)))
    changes = {title: change for title, change in changes.items() if change[0]}

    for ws in wb.worksheets:
        if ws.title in changes:
            grids[ws.title] = toolset.tracker._xl_rows(ws)
    final = []
    for plan in plans:
        t, ws, shared = plan["t"], plan["ws"], plan["shared"]
        found = _pf_locate(grids[ws.title], t.headers, t.section)
        own = {r: row for row, r in plan["pairs"]}
        t.rows = []
        for r, texts, _ in _pf_wb_rows(ws, found, [c for _, c in shared]):
            row = list(own.get(r) or [""] * len(t.headers))
            for (i, _), text in zip(shared, texts):
                row[i] = text
            t.rows.append(row)
        final.append((t, ws, found, shared))
    return changes, gave, took, conflicts, _pf_digest(final, True)


def _pf_bytes(old_text: str, body: str, enc: str) -> bytes:
    """A record's new text as the bytes to save: in the encoding, with the line ends and the mark at the top that
    the file had."""
    return (("\ufeff" if old_text.startswith("\ufeff") else "") + body).replace("\n", toolset.textio._dominant_newline(old_text) if old_text else "\n").encode(enc)


def _pf_edit(folder: str, edit) -> str:
    """Eustace's own small write to the record of the project in `folder`, with nobody asked: a note the user
    typed, the line a conversation leaves. edit(tables) changes the record's tables and returns "" or why it
    will not. Returns "" when the record is saved (or already says it), else why not. The tracker is not touched,
    and neither is the file's saved time: the tracker workbook counts as newer than the record by that time, and
    this write brings nothing over from it."""
    source, err = security.paths._guard_write(_pf_record(folder))
    if err:
        return err
    if not os.path.isfile(source) or not security.guard._is_under(source, os.path.realpath(folder)):
        return "this project's record cannot be written (it is missing, or is a link out of the folder)"
    before = toolset.textio._read_bytes_or_none(source)
    decoded = toolset.textio._decode_exact(before) if before is not None else None
    if decoded is None:
        return "this project's record is not a text file"
    old_text, enc = decoded
    try:
        meta, preamble, tables = _pf_parse(old_text)
    except ValueError as e:
        return f"this project's record cannot be read: {e}"
    said = edit(tables)
    if said:
        return said
    body = _pf_render(meta, preamble, tables)
    if body == old_text.lstrip("\ufeff").replace("\r\n", "\n"):
        return ""
    if security.paths._check_phi_guardrail(source, body):
        return "the record would hold text that is not allowed in it"
    st = os.stat(source)
    if toolset.textio._read_bytes_or_none(source) != before:
        return "the record was changed by someone else just now; nothing was saved"
    toolset.textio._swap_in(_pf_bytes(old_text, body, enc), source)
    try:
        os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns))
    except OSError:
        pass
    return ""


_PF_CHANGES_SCHEMA = {
    "type": "array",
    "items": {"type": "object",
              "properties": {"table": {"type": "string", "description": "Name of the table, as its '## ' heading in the record or its sheet in the tracker, for example 'Action Tracker'."},
                             "find": {"type": "object", "description": "Optional. Column header and the value that identifies an existing row, for example {\"Field\": \"Blockers\"}. Needed to change the value in a table's first column, or when the first column does not single out a row."},
                             "values": {"type": "object", "description": "Column header and value for each cell to set, for example {\"Action ID\": \"A-07\", \"Status\": \"Closed\"}. An empty string clears a cell."}},
              "required": ["table", "values"]},
    "description": "The changes. Without 'find', a change whose value for the table's first column matches an existing row "
                   "changes that row; otherwise it adds a row. Leave out to only bring the record and the tracker into step.",
}


@toolset.registry.tool(
    "Updating project record",
    path=f"The project folder, or the {PF_NAME} file in it.",
    changes=_PF_CHANGES_SCHEMA,
    tracker="Optional path or file name of the project's tracker workbook. Needed only when the folder has several workbooks.",
    create="Set true to let this call add a table or a column that does not exist yet. Such a table or column is kept in the record only, not in the tracker.",
)
def update_project(path: str, changes: list[dict] | None = None, tracker: str = "", create: bool = False) -> str:
    """Write to a project's record, the PROJECT.md file in its folder, and keep the project's tracker workbook in
    step with it in the same call. The record holds every table of the tracker under the same column headers, so
    this one tool logs a timeline entry, opens, updates or closes an action, corrects a contact or changes an
    overview field: no row numbers, and no separate tracker call. It first takes in anything the user changed in
    the tracker by hand and says what. Called on a folder that has a tracker and no record, it creates the record
    from the tracker. It never deletes a row. Add an action or a schedule step, and name its owner or its dates, only
    when a document, an email, the tracker or the user states it. A next step that is your own idea goes in your reply
    as a suggestion, and into the record only after the user says yes."""
    try:
        changes = changes or []
        if not isinstance(changes, list) or not all(isinstance(c, dict) and isinstance(c.get("values"), dict) and c["values"]
                                                    and isinstance(c.get("find") or {}, dict) for c in changes):
            return "Error: 'changes' must be a list of objects with a 'table' name and a 'values' object."
        if len(changes) > toolset.tracker.XL_MAX_CHANGES:
            return f"Error: more than {toolset.tracker.XL_MAX_CHANGES} changes in one call."
        folder, source, err = _pf_paths(path)
        if not err:
            source, err = security.paths._guard_write(source)
        # A record still under its old name is read from there and saved under the new one: `source` is the file
        # that is read, `target` the file that is written, and they are the same file in every other case.
        target = source
        if not err and _pf_old_name(source):
            target, err = security.paths._guard_write(os.path.join(os.path.dirname(source), PF_NAME))
        if err:
            return err
        moved = target != source
        if not os.path.isdir(folder):
            return f"Error: Folder not found: {folder}"
        before = toolset.textio._read_bytes_or_none(source) if os.path.isfile(source) else None
        decoded = toolset.textio._decode_exact(before) if before is not None else ("", "utf-8")
        if decoded is None:
            return f"Error: '{source}' is not a text file."
        old_text, enc = decoded
        try:
            meta, preamble, tables = _pf_parse(old_text)
            book_path = _pf_find_tracker(folder, str(tracker or "") or meta.get("tracker", ""))
            if book_path and not os.path.isfile(book_path) and not str(tracker or "").strip():
                book_path = _pf_find_tracker(folder, "")       # the workbook the record names was renamed or moved
        except ValueError as e:
            return f"Error: {e}. No changes were made."
        if before is None and not book_path and not changes:
            return f"Error: '{folder}' has no {PF_NAME} and no tracker workbook to make one from. Pass 'changes' to start a record."
        meta.setdefault("project", os.path.basename(folder.rstrip("\\/")) or folder)
        stamp = meta.get("synced", "").split()[-1] if meta.get("synced") else ""

        book, book_changes, marks, notes, added, elsewhere = None, {}, {}, [], [], False
        try:
            if book_path:
                opened = toolset.tracker._xl_open(book_path, None)
                if isinstance(opened, str):
                    return opened
                book_target, book_before, wb, _, lost = opened
                # a tracker the record or the call names by a path of its own is another folder's file
                elsewhere = not security.guard._is_under(book_target, os.path.realpath(folder))
                if elsewhere and not security.paths._confirm_outside_workspace(book_target, "Read project tracker"):
                    return "Operation aborted: User did NOT approve reading the tracker workbook outside the working directory."
                old, grids = toolset.tracker._xl_snapshot(wb), {ws.title: toolset.tracker._xl_rows(ws) for ws in wb.worksheets}
                newer = before is not None and os.path.getmtime(source) >= os.path.getmtime(book_target)
                file_changed, book_changed, fresh, added = _pf_take_in(wb, grids, tables, stamp, notes)
                actions = _pf_role(tables, _PF_HOLDER) if before is None else None
                if actions and actions.find(*_PF_OPENED) is None:      # kept in the record only; waiting time is counted from it
                    actions.headers.append("Opened")
                    for row in actions.rows:
                        row.append("")
                made = _pf_apply(tables, changes, create, marks, notes)
                book_changes, gave, took, conflicts, stamp_now = _pf_merge(wb, grids, tables, marks, fresh, file_changed, book_changed, newer, notes)
                book = toolset.tracker._xl_checked(wb, old, book_changes) if book_changes else None
                if before is not None:
                    took = [f"+ table '{name}'" for name in added] + took
                rel = os.path.relpath(book_target, folder)
                meta["tracker"] = book_target if rel.startswith("..") or os.path.isabs(rel) else rel
            else:
                made, gave, took, conflicts, stamp_now = _pf_apply(tables, changes, create, marks, notes), [], [], [], ""
                if meta.pop("tracker", None):
                    notes.append("The tracker workbook this record names is no longer in the folder, so only the record was changed.")
        except ValueError as e:
            return f"Error: {e}. No changes were made."
        notes = list(dict.fromkeys(notes + _pf_unused_old(folder, source)))

        if stamp_now != stamp or not meta.get("synced"):
            meta.pop("synced", None)
            if stamp_now:
                meta["synced"] = f"{datetime.now():%Y-%m-%d %H:%M} {stamp_now}"
        body = _pf_render(meta, preamble, tables)
        unstamped = lambda text: re.sub(r"(?m)^synced:.*\n", "", text, count=1)
        if before is not None and not book and stamp_now == stamp and unstamped(body) == unstamped(old_text.lstrip("\ufeff").replace("\r\n", "\n")):
            return "\n".join([f"Nothing to change: the record and the tracker already agree ({source}).", *notes])
        phi_err = security.paths._check_phi_guardrail(target, body)
        if phi_err:
            return phi_err
        out = _pf_bytes(old_text, body, enc)

        name = os.path.basename(book_path) if book_path else ""
        detail = [f"Record:   {target}" + ("" if before is not None else "  (new)")]
        if moved:
            detail.append(f"Renamed:  from {PF_OLD_NAME}, the record's name until now. The old file is removed.")
        if book_path:
            detail.append(f"Tracker:  {book_target}" + ("" if book else "  (not changed)"))
        for label, lines in (("Asked for now", made), (f"Taken from {name}, changed there by hand", took),
                             ("Both had changed; check these", conflicts), (f"Written to {name}", gave if book else []),
                             ("Check", [n for n in notes if n.startswith("Check the schedule")])):
            if lines:
                detail += [f"\n{label} ({len(lines)}):", *("  " + line for line in lines[:40])] + ([f"  ... and {len(lines) - 40} more"] if len(lines) > 40 else [])
        if book:
            detail.append("\nNote:     the whole workbook is rewritten. Content the library does not model (shapes, form controls, "
                          "some formatting) can be lost; keep a copy of anything important.")
            detail += [f"Note:     {text}" for text in lost]
        diffs = [security.paths.build_unified_diff(old_text.lstrip("﻿").replace("\r\n", "\n"), body, target)]
        if book:
            diffs += [security.paths.build_unified_diff(toolset.tracker._xl_sheet_text(old[title][0]), toolset.tracker._xl_sheet_text(book[1][title][0]), f"{name} [{title}]") for title in book_changes]
        action = f"{'Update' if before is not None else 'Create'} project record{' and tracker' if book else ''}: {target}"
        # a note is read into every later conversation held in the project: the user sees each one before it is kept
        # ... whichever road it comes by: asked for in this call, or taken from a sheet of that name in the tracker
        noted = (toolset.tracker._xl_norm(PF_NOTES), toolset.tracker._xl_norm(f"table '{PF_NOTES}'"))
        noting = any(toolset.tracker._xl_norm(line[2:]).startswith(noted) for line in list(made) + list(took))
        err = security.paths._approve_and_recheck(target, action, "[cyan]" + escape(security.paths._visible_controls("\n".join(detail))) + "[/cyan]", "\n".join(d for d in diffs if d),
                                                  careful="it adds or changes a note that Eustace reads in later conversations" if noting else "")
        if not err and book and elsewhere and not security.permissions._permission(
                "write", f"Update tracker workbook: {book_target}",
                "[cyan]" + escape(security.paths._visible_controls(f"The record is in {folder}; its tracker is in another folder.")) + "[/cyan]",
                target=book_target):
            # the first question was decided for the record's path: a rule, auto mode or a plan that covers that
            # folder says nothing about a workbook somewhere else
            err = "Operation aborted: User did NOT approve changing the tracker workbook."
        if not err and book:
            err = security.paths._recheck_after_approval(book_target, True)
        if err:
            return err
        if (toolset.textio._read_bytes_or_none(source) if os.path.isfile(source) else None) != before or (moved and os.path.exists(target)) \
                or (book and toolset.textio._read_bytes_or_none(book_target) != book_before):
            return "Security Error: a file changed between preview and write; nothing was saved. Re-run to see the new diff."
        if moved:
            err = security.paths._recheck_after_approval(source, True)
            if err:
                return err
            security.checkpoints._checkpoint(source)      # /undo puts the record back under its old name
        if book:
            security.checkpoints._checkpoint(book_target)
            toolset.textio._swap_in(book[0], book_target)
        toolset.textio._swap_in(out, target)
        if moved:
            try:
                os.remove(source)
                notes.append(f"The record was named {PF_OLD_NAME} until now. It is saved as {PF_NAME}, and the old file is removed. Tell the user in a line.")
            except OSError as e:
                notes.append(f"The record is saved as {PF_NAME}, but its old file {PF_OLD_NAME} could not be removed ({e.strerror or e}). "
                             "Tell the user to delete the old file: it is no longer read.")

        core.term.console.print(f"[bold green]✓ Project record {'updated' if before is not None else 'created'}: {escape(target)}[/bold green]"
                      + (f"\n[bold green]✓ Tracker updated: {escape(book_target)}[/bold green]" if book else "") + "\n")
        _PF_DONE.extend(made)
        result = [f"Success: project record {'updated' if before is not None else 'created'}: {target}"]
        if book_path:
            result.append(f"Tracker {name}: " + (f"{len(gave)} change(s) written, checked before saving." if book else "not changed."))
        for label, lines in (("Done", made), ("Taken from the tracker, where the user had changed it by hand; tell them", took),
                             ("Both the record and the tracker had changed; tell the user which was kept", conflicts)):
            if lines:
                result += [f"{label}:", *lines[:40]] + ([f"... and {len(lines) - 40} more"] if len(lines) > 40 else [])
        if before is None:
            result.append("Tables: " + "; ".join(f"{t.title} ({len(t.rows)} rows)" for t in tables))
            result.append("Next: call project_status on this folder with view 'check'. It compares the new record with the documents "
                          "in the folder and lists what to correct.")
        return "\n".join(result + notes)
    except toolset.files.ToolUnavailable as e:
        return f"Error: {e}"
    except Exception as e:
        return f"Error updating the project record '{path}': {e}"


# ---------------------------------------------------------------------
# Reading a project record: what project_status works out and shows.
# ---------------------------------------------------------------------

def _pf_flag(idle: int | None, overdue: int) -> str:
    """RED: nothing logged for PF_RED_IDLE days, or an open action PF_RED_OVERDUE days past its suspense.
    AMBER: nothing logged for PF_AMBER_IDLE days, or any open action past its suspense. Otherwise GREEN."""
    idle = idle or 0
    return "RED" if idle >= PF_RED_IDLE or overdue >= PF_RED_OVERDUE else "AMBER" if idle >= PF_AMBER_IDLE or overdue > 0 else "GREEN"


def _pf_days(n: int) -> str:
    return f"{n} day{'' if n == 1 else 's'}"


def _pf_role(tables: list[_PfTable], *groups: tuple) -> _PfTable | None:
    """The first table that has, for each group of words, a column whose header contains one of them."""
    return next((t for t in tables if t.headers and all(t.find(*g) is not None for g in groups)), None)


_PF_STEP_NAME, _PF_STEP_DONE = ("name", "task", "milestone", "title"), ("done", "actual", "complete")


def _pf_schedule(tables: list[_PfTable]) -> tuple[_PfTable | None, dict]:
    """(the record's schedule, {what a column holds: where it is}): the first table with a Start and an End column."""
    t = _pf_role(tables, ("start",), ("end", "finish"))
    if not t:
        return None, {}
    return t, {"name": t.find(*_PF_STEP_NAME), "phase": t.find("phase", "gate"), "owner": t.find("owner", "shop", "office", "poc"),
               "start": t.find("start"), "end": t.find("end", "finish"), "done": t.find(*_PF_STEP_DONE),
               "after": t.find("depends", "after", "predecessor", "needs")}


def _pf_steps(tables: list[_PfTable], today) -> list[dict]:
    """The schedule's steps in the order written, each with its dates, whether it is done, how late it is, and the
    steps it depends on: `after` (all of them), `waits` (the unfinished ones), `early` (the ones planned to end
    after it starts) and `unknown` (what its Depends on cell names that is not a step)."""
    t, col = _pf_schedule(tables)
    if not t:
        return []
    cell = lambda row, key: row[col[key]] if col[key] is not None else ""
    steps = [{"n": row[0], "name": row[col["name"] if col["name"] is not None else min(1, len(row) - 1)], "phase": cell(row, "phase"),
              "owner": cell(row, "owner"), "start": _pf_day(cell(row, "start")), "end": _pf_day(cell(row, "end")),
              "done": toolset.tracker._xl_norm(cell(row, "done")) not in _PF_NOT_DONE, "row": row} for row in t.rows]
    named = {}
    for s in steps:
        for key in (toolset.tracker._xl_norm(s["n"]), toolset.tracker._xl_norm(s["name"])):
            if key:
                named.setdefault(key, s)
    key_of = lambda word: toolset.tracker._xl_norm(word.strip(" .")) if toolset.tracker._xl_norm(word.strip(" .")) in named else toolset.tracker._xl_norm(re.sub(r"^\s*steps?\b[\s#:]*", "", word, flags=re.I).strip(" .#"))
    for s in steps:
        s["state"] = "done" if s["done"] else "planned" if not s["start"] or s["start"].date() > today else "now"
        s["late"] = max((today - s["end"].date()).days, 0) if s["end"] and not s["done"] else 0
        s["after"], s["unknown"] = [], []
        for part in re.split(r"[,;]", cell(s["row"], "after")):
            words = [part] if key_of(part) in named else re.split(r"\band\b|&|\+", part)      # "Test and certify" is one step's name
            for word in words:
                if key_of(word) in ("", "-", "none", "n/a", "na", "nothing"):
                    continue
                hit = named.get(key_of(word))
                if hit is None:
                    s["unknown"].append(" ".join(word.split()))
                elif hit not in s["after"]:
                    s["after"].append(hit)
    for s in steps:
        s["waits"] = [d for d in s["after"] if not d["done"] and d is not s] if not s["done"] else []
        s["early"] = [d for d in s["waits"] if s["start"] and d["end"] and s["start"] < d["end"]]
    return steps


def _pf_step(s: dict) -> str:
    return f"Step {s['n']}" + (f" ({s['name']})" if s["name"] and s["name"] != s["n"] else "")


def _pf_schedule_problems(tables: list[_PfTable], today) -> list[tuple[list | None, bool, str]]:
    """What is wrong with the record's schedule, as (the step's row or None for the whole table, whether it has to
    be corrected before the schedule is saved, the sentence that says so). What only needs pointing out is a
    step that will show as late or out of order although nothing written is impossible."""
    t, col = _pf_schedule(tables)
    if not t:
        return []
    steps, out = _pf_steps(tables, today), []
    log = _pf_role(tables, ("date",), ("milestone", "event", "entry", "what"))
    logged = [d.date() for row in log.rows if (d := _pf_day(row[log.find("date")]))] if log else []
    first = min(logged, default=None)
    if col["done"] is None:
        out.append((None, False, "it has no 'Done' column, so every step whose End has passed shows as late. Add the column with "
                                 "update_project (create=true) and put in it the date each finished step finished."))
    for s in steps:
        for key in ("start", "end"):
            raw = s["row"][col[key]]
            if raw.strip() and not s[key]:
                out.append((s["row"], True, f"{_pf_step(s)}: {t.headers[col[key]]} '{raw}' is not a date. Write it like 2027-01-11, or leave it empty."))
        if s["start"] and s["end"] and s["end"] < s["start"]:
            out.append((s["row"], True, f"{_pf_step(s)} ends {s['end']:%Y-%m-%d}, before it starts ({s['start']:%Y-%m-%d}). Check both dates and their years."))
        elif s["end"] and first and not s["done"] and s["end"].date() < first:
            out.append((s["row"], True, f"{_pf_step(s)} ends {s['end']:%Y-%m-%d}, before the project's first logged event ({first:%Y-%m-%d}), and is "
                                        "not marked done. Check the year against the source. If the step did finish then, put that date in Done."))
        if s["unknown"]:
            out.append((s["row"], True, f"{_pf_step(s)} depends on '{'; '.join(s['unknown'])}', which is not a step. Name steps by their "
                                        f"{t.headers[0]}: {'; '.join(x['n'] for x in steps)}."))
        if s in s["after"]:
            out.append((s["row"], True, f"{_pf_step(s)} depends on itself."))
        for d in s["early"]:
            out.append((s["row"], False, f"{_pf_step(s)} starts {s['start']:%Y-%m-%d}, before {_pf_step(d)}, which it depends on, is planned to end ({d['end']:%Y-%m-%d})."))
    seen, loop = {}, None

    def walk(s, path):                                   # a step that, through the steps it depends on, depends on itself
        nonlocal loop
        seen[id(s)] = 1
        for d in s["after"]:
            if d is s or loop:
                continue
            if seen.get(id(d)) == 1:
                loop = path[[id(x) for x in path].index(id(d)):] + [d]
            elif not seen.get(id(d)):
                walk(d, path + [d])
        seen[id(s)] = 2

    for s in steps:
        if not seen.get(id(s)) and not loop:
            walk(s, [s])
    if loop:
        out.append((None, True, f"These steps depend on each other in a circle: {' > '.join(x['n'] for x in loop)}."))
    late = [s for s in steps if s["late"] and col["done"] is not None]
    if late:
        out.append((None, False, f"{len(late)} step{'' if len(late) == 1 else 's'} ended before today and {'is' if len(late) == 1 else 'are'} not marked "
                                 f"done: {'; '.join(s['n'] for s in late[:20])}. Put the date each finished in Done, or leave it when it is truly late."))
    return out


def _pf_facts(meta: dict, tables: list[_PfTable], today) -> dict:
    """What the views show, worked out from a parsed record: its open actions with days waiting and overdue, the
    schedule's steps, the last logged day, and the flag."""
    cell = lambda row, i: row[i] if i is not None else ""
    ago = lambda text: (today - _pf_day(text).date()).days if _pf_day(text) else None

    actions = []
    t = _pf_role(tables, _PF_HOLDER) or _pf_role(tables, ("owner", "poc", "who", "assigned"), ("suspense", "due", "target"))
    if t:
        holder, who, task = t.find(*_PF_HOLDER), t.find("poc", "contact", "owner", "who", "assigned"), t.find("task", "action item", "what", "description")
        if who == holder and holder is not None:
            # "Action Owner" says whose move it is; the person is in another column ("Assigned To"). A column that says when
            # or by whom ("Date Assigned", "Assigned By") is not that column.
            parts = lambda h: re.findall(r"[a-z0-9]+", toolset.tracker._xl_norm(h))
            who = next((i for w in ("poc", "contact", "owner", "who", "assigned") for i, h in enumerate(t.headers)
                        if i != holder and any(part.startswith(w) for part in parts(h)) and not {"date", "by", "on", "when"} & set(parts(h))), None)
        opened, due, status = t.find(*_PF_OPENED), t.find("suspense", "due", "target"), t.find("status")
        for row in t.rows:
            if _PF_CLOSED_RE.search(cell(row, holder) + " " + cell(row, status)):
                continue
            late = ago(cell(row, due))
            actions.append({"id": row[0], "mine": bool(_PF_MINE_RE.search(cell(row, holder))), "holder": cell(row, holder),
                            "who": cell(row, who), "task": cell(row, task if task is not None else (1 if len(row) > 1 else 0)),
                            "due": cell(row, due), "waiting": ago(cell(row, opened)), "overdue": max(late or 0, 0)})

    steps = _pf_steps(tables, today)

    last = None
    t = _pf_role(tables, ("date",), ("milestone", "event", "entry", "what"))
    if t:
        when, what = t.find("date"), t.find("milestone", "event", "entry", "what")
        dated = [(d.date(), row[what]) for row in t.rows if (d := _pf_day(row[when])) and d.date() <= today]
        last = max(dated, default=None, key=lambda p: p[0])

    overview = next((t for t in tables if toolset.tracker._xl_norm(t.sheet) == "overview" and len(t.headers) >= 2), None) or _pf_role(tables, ("field",), ("value",))
    idle = (today - last[0]).days if last else None
    worst = max(actions, key=lambda a: a["overdue"], default=None)
    flag = _pf_flag(idle, worst["overdue"] if worst else 0)
    why = []
    if worst and worst["overdue"]:
        why.append(f"{worst['id']} is {_pf_days(worst['overdue'])} past suspense")
    if idle is not None and idle >= PF_AMBER_IDLE:
        why.append(f"nothing logged for {_pf_days(idle)}")
    return {"name": meta.get("project", ""), "flag": flag, "why": "; ".join(why), "actions": actions, "steps": steps, "last": last, "idle": idle,
            "tables": tables, "problems": [text for _, _, text in _pf_schedule_problems(tables, today)],
            "overview": [(r[0], r[1]) for r in overview.rows if r[0] and r[1]] if overview else []}


_PF_COLOR = {"RED": "bold red", "AMBER": "bold yellow", "GREEN": "bold green"}


def _pf_wait(a: dict) -> str:
    return _pf_days(a["waiting"]) if a["waiting"] is not None else ""


def _pf_due(a: dict) -> str:
    return f"overdue {_pf_days(a['overdue'])}" if a["overdue"] else a["due"]


def _pf_show_summary(f: dict) -> list[str]:
    """Prints where a project stands and returns the same as plain lines."""
    lines, shown = [f"{f['name']}: {f['flag']}" + (f" ({f['why']})" if f["why"] else "")], Text()
    shown.append(f["name"], "bold cyan").append("   ").append(f["flag"], _PF_COLOR[f["flag"]]).append(f"  {f['why']}\n" if f["why"] else "\n")

    def line(label: str, text: str, style: str = ""):
        lines.append(f"{label}: {text}")
        shown.append(f"{label:<8} ", "dim").append(text + "\n", style)

    steps = f["steps"]
    if steps:
        done, width = sum(s["done"] for s in steps), 28
        fill = round(width * done / len(steps))
        lines.append(f"Steps: {done} of {len(steps)} done")
        shown.append(f"{'Steps':<9}", "dim").append("█" * fill, "green").append("░" * (width - fill), "dim").append(f"  {done} of {len(steps)} done\n")
        now = next((s for s in steps if not s["done"]), None)
        phases = list(dict.fromkeys(s["phase"] for s in steps if s["phase"]))
        if phases:
            state = {p: "done" if all(s["done"] for s in steps if s["phase"] == p) else "now" if now and now["phase"] == p else "later" for p in phases}
            lines.append("Phases: " + " > ".join(f"{p} ({state[p]})" for p in phases))
            shown.append(f"{'Phases':<9}", "dim")
            for n, p in enumerate(phases):
                shown.append(" > " if n else "", "dim").append(p, {"done": "green", "now": "bold yellow", "later": "dim"}[state[p]])
            shown.append("\n")
        if now:
            line("Now", f"Step {now['n']}, {now['name']}" + (f" ({now['owner']})" if now["owner"] else "")
                 + (f", {_pf_days(now['late'])} past its planned end" if now["late"] else f", planned to end {now['end']:%Y-%m-%d}" if now["end"] else ""),
                 "red" if now["late"] else "")
    acts = f["actions"]
    if acts:
        mine, late = sum(a["mine"] for a in acts), sum(bool(a["overdue"]) for a in acts)
        text = f"{len(acts)} open: {mine} yours, {len(acts) - mine} with others, {late} overdue"
        longest = max((a for a in acts if not a["mine"] and a["waiting"] is not None), key=lambda a: a["waiting"], default=None)
        if longest:
            text += f". Longest wait: {longest['who'] or longest['holder']}, {_pf_days(longest['waiting'])} ({longest['id']})"
        line("Actions", text)
    if f["last"]:
        line("Last log", f"{f['last'][0]:%Y-%m-%d} ({_pf_days(f['idle'])} ago): {f['last'][1]}")
    for field, value in f["overview"][:8]:
        line(field[:40], value if len(value) <= 300 else value[:300] + " ...")
    shown.rstrip()
    core.term.console.print(Panel(shown, box=ui.status._panel_box(), border_style="dim", padding=(0, 1), expand=False))
    return lines


def _pf_show_actions(f: dict) -> list[str]:
    """Prints the open actions by action owner, longest wait first, and returns them as plain lines."""
    acts = sorted(f["actions"], key=lambda a: (not a["mine"], -(a["waiting"] if a["waiting"] is not None else a["overdue"]), a["id"]))
    if not acts:
        core.term.console.print(f"[dim]{escape(f['name'])}: no open actions.[/dim]")
        return [f"{f['name']}: no open actions."]
    grid = Table(box=box.SIMPLE_HEAD, title=f"{f['name']}: open actions", title_justify="left", title_style="bold cyan")
    for head in ("ID", "Action owner", "Who", "What", "Waiting", "Suspense"):
        grid.add_column(head, overflow="fold")
    lines = ["ID | Action owner | Who | What | Waiting | Suspense"]
    for n, a in enumerate(acts):
        if n and a["mine"] != acts[n - 1]["mine"]:
            grid.add_section()
        cells = [a["id"], a["holder"], a["who"], a["task"], _pf_wait(a), _pf_due(a)]
        grid.add_row(*map(escape, cells), style="red" if a["overdue"] else "")
        lines.append(" | ".join(cells))
    mine, late = sum(a["mine"] for a in acts), sum(bool(a["overdue"]) for a in acts)
    lines.append(f"{len(acts)} open: {mine} yours, {len(acts) - mine} with others, {late} overdue.")
    core.term.console.print(grid)
    core.term.console.print(f"[dim]{lines[-1]}[/dim]")
    return lines


def _pf_show_schedule(f: dict, today) -> list[str]:
    """Prints the schedule as one bar per step on a line of weeks and returns the steps as plain lines."""
    steps = [s for s in f["steps"] if s["start"] and s["end"]]
    if not steps:
        text = f"{f['name']}: the record has no schedule (a table with Start and End columns)."
        core.term.console.print(f"[dim]{escape(text)}[/dim]")
        return [text]
    first = min(s["start"] for s in steps).date()
    first -= timedelta(days=first.weekday())
    span = (max(max(s["end"].date() for s in steps), today) - first).days // 7 + 1
    per = math.ceil(span / 60)                   # weeks per character, so the longest project still fits a line
    at = lambda day: (day - first).days // 7 // per
    grid = Table(box=box.SIMPLE_HEAD, title=f"{f['name']}: schedule, one character = {per} week{'' if per == 1 else 's'} from {first:%Y-%m-%d}",
                 title_justify="left", title_style="bold cyan")
    linked = any(s["after"] for s in steps)
    for head in ("#", "Step", "Owner", *(["After"] if linked else []), ""):
        grid.add_column(head, no_wrap=head == "")
    lines = ["# | Step | Owner | Start | End | State"]
    for s in steps:
        a, b = at(s["start"].date()), at(s["end"].date())
        bar = Text(" " * a)
        bar.append("█" * (b - a + 1), {"done": "green", "now": "yellow", "planned": "dim"}[s["state"]])
        if s["late"]:
            bar.append("!" * max(at(today) - b, 0), "bold red")
        bar.pad_right(max(at(today) + 1 - len(bar), 0))
        if at(today) < len(bar) and bar.plain[at(today)] == " ":
            bar = Text.assemble(bar[:at(today)], ("|", "dim"), bar[at(today) + 1:])
        if s["waits"]:
            bar.append(" < " + ", ".join(d["n"] for d in s["waits"]), "bold red" if s["early"] or s["state"] == "now" else "dim")
        after = Text(", ".join(d["n"] for d in s["after"]), "red" if s["waits"] else "green")
        grid.add_row(escape(s["n"]), escape(s["name"]), escape(s["owner"]), *([after] if linked else []), bar)
        state = "done" if s["done"] else f"{_pf_days(s['late'])} past its planned end" if s["late"] else "in progress" if s["state"] == "now" else "not started"
        if s["waits"]:
            state += ", waiting on " + ", ".join(_pf_step(d).replace("Step ", "step ", 1) for d in s["waits"])
        lines.append(f"{s['n']} | {s['name']} | {s['owner']} | {s['start']:%Y-%m-%d} | {s['end']:%Y-%m-%d} | {state}")
    core.term.console.print(grid)
    core.term.console.print(f"[dim]█ planned weeks (green done, yellow under way)   ! past the planned end   | today, {today:%Y-%m-%d}"
                  + ("   < the unfinished steps a step waits on" if any(s["waits"] for s in steps) else "") + "[/dim]")
    if f["problems"]:
        core.term.console.print("[yellow]" + escape("\n".join("Check the schedule: " + text for text in f["problems"])) + "[/yellow]")
        lines += ["Check the schedule: " + text for text in f["problems"]]
    return lines


def _pf_money(text: str) -> set[int]:
    """The exact dollar figures in a text, in cents. A rounded one ($40K, $1.5M) is not a figure to compare."""
    return {int(m.group(1).replace(",", "")) * 100 + int(m.group(2) or 0) for m in _PF_MONEY_RE.finditer(text)
            if not _PF_MONEY_NOT_RE.match(text, m.end())}


def _pf_money_close(a: int, b: int) -> bool:
    """Whether one figure could be a slip of the other: one or two digits apart, or within a tenth."""
    x, y = str(a), str(b)
    return (len(x) == len(y) and sum(i != j for i, j in zip(x, y)) <= 2) or abs(a - b) * 10 <= max(a, b)


def _pf_not_a_document(name: str) -> bool:
    """True for a file that is nobody's document: hidden, an Office lock file, or one Windows keeps for itself."""
    return name.startswith((".", "~$")) or ":" in name or name.lower() in ("desktop.ini", "thumbs.db", PF_FACTS.lower())


def _pf_loose(folder: str, tracker: str) -> list[str]:
    """The loose files in a project's root, by name: what _pf_documents gives as its second list, from one look
    at the root alone."""
    skip = {os.path.normcase(PF_NAME), os.path.normcase(PF_OLD_NAME), os.path.normcase(tracker)}
    try:
        return sorted(n for n in os.listdir(folder) if os.path.isfile(os.path.join(folder, n)) and not _pf_not_a_document(n) and os.path.normcase(n) not in skip)
    except OSError:
        return []


def _pf_unlogged(tables: list[_PfTable], loose: list[str]) -> list[str]:
    """The loose files that the record names nowhere, by whole name or by a name long enough to mean something."""
    chats = toolset.tracker._xl_norm(PF_CHATS)      # the line a conversation leaves names the files it changed: that is not filing them
    text = toolset.tracker._xl_norm(_pf_render({}, [], [t for t in tables if toolset.tracker._xl_norm(t.title) != chats]))
    stem = lambda n: toolset.tracker._xl_norm(os.path.splitext(n)[0])
    return [n for n in loose if toolset.tracker._xl_norm(n) not in text and (len(stem(n)) < 6 or stem(n) not in text)]      # a short name is in any text


def _pf_documents(folder: str, skip: set[str]) -> tuple[list[str], list[str]]:
    """(the documents under a project folder that the check reads, the loose files in its root), as paths from
    the folder. Hidden files, Office lock files, the record and the tracker are neither."""
    docs, loose = [], []
    for here, dirs, names in os.walk(folder):
        rel = os.path.relpath(here, folder)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        dirs[:] = sorted(d for d in dirs if not d.startswith((".", "~"))) if depth < PF_CHECK_DEPTH else []
        for name in sorted(names):
            path = name if rel == "." else os.path.join(rel, name)
            if _pf_not_a_document(name) or os.path.normcase(path) in skip:
                continue
            if depth == 0:
                loose.append(path)
            if name.lower().endswith(PF_CHECK_EXTS):
                docs.append(path)
    return sorted(docs), loose


def _pf_document_text(folder: str, rel: str) -> str | None:
    """The text of one document of a project folder, or None when it is not to be read: it passes the checks
    read_file makes (protected paths, links out of the folder, and PHI, by name and by content) or it is left."""
    try:
        target, err = security.paths._resolve_model_path(os.path.join(folder, rel))
        if err or security.paths._is_sensitive_canon(target) or not security.guard._is_under(target, folder) or security.paths._check_phi_guardrail(target) \
                or os.path.getsize(target) > PF_CHECK_MAX_BYTES:
            return None
        ext = os.path.splitext(target)[1].lower()
        if ext in toolset.files._DOC_READERS:
            text = toolset.files._DOC_READERS[ext](target)
        else:
            with toolset.textio._open_text_lenient(target) as f:
                text = f.read()
        return None if security.paths._check_phi_guardrail(target, text) else text
    except Exception:
        return None


def _pf_document_money(folder: str, docs: list[str]) -> tuple[dict[int, list[str]], int, list[str]]:
    """({a dollar figure in cents: the documents that state it}, how many documents were read, what was left
    unread and why). Only figures leave this function, never a document's text. Every document passes the checks
    read_file makes: protected paths, links out of the folder, and PHI, by name and by content."""
    found, read, unread = {}, 0, []
    emails = [d for d in docs if d.lower().endswith(".msg")]
    if emails and toolset.outlook._dev_mode_gate("the dollar figures in this folder's saved emails"):
        docs = [d for d in docs if d not in emails]
        unread.append(f"{len(emails)} saved email(s): not approved in dev mode")
    if len(docs) > PF_CHECK_MAX_FILES:
        unread.append(f"{len(docs) - PF_CHECK_MAX_FILES} document(s) past the first {PF_CHECK_MAX_FILES}")
    blocked = 0
    for rel in docs[:PF_CHECK_MAX_FILES]:
        text = _pf_document_text(folder, rel)
        if text is None:
            blocked += 1
            continue
        read += 1
        for cents in _pf_money(text):
            found.setdefault(cents, []).append(rel)
    if blocked:
        unread.append(f"{blocked} document(s) that are protected, too large or could not be opened")
    return found, read, unread


def _pf_show_check(folder: str, f: dict, tracker: str) -> list[str]:
    """Compares a record with the folder around it and with itself, prints what to correct, and returns the same
    as plain lines: dollar figures no document states, loose files the record never names, open actions with no
    day to count the wait from, and what is wrong with the schedule."""
    tables, found = f["tables"], []
    docs, loose = _pf_documents(folder, {os.path.normcase(PF_NAME), os.path.normcase(PF_OLD_NAME), os.path.normcase(tracker)})
    stated, read, unread = _pf_document_money(folder, docs)
    if stated:
        held = {}
        for t in tables:
            for row in t.rows:
                for cents in sorted({c for cell in row for c in _pf_money(cell)}):
                    held.setdefault(cents, f"{t.title}, row '{row[0]}'")
        for cents, where in held.items():
            if cents in stated:
                continue
            close = sorted((c for c in stated if _pf_money_close(c, cents)), key=lambda c: (-len(stated[c]), abs(c - cents)))[:3]
            names = lambda c: stated[c][0] + (f" and {len(stated[c]) - 1} more" if len(stated[c]) > 1 else "")
            found.append(f"Figure: the record has ${cents / 100:,.2f} ({where}). No document in the folder states that figure."
                         + (" Close to it: " + "; ".join(f"${c / 100:,.2f} in {names(c)}" for c in close) + "." if close else "")
                         + " Read the source, correct the record if it is wrong, and tell the user either way.")
    unlogged = _pf_unlogged(tables, loose)
    if unlogged:
        found.append(f"Not logged: {len(unlogged)} file(s) in the project root are not named anywhere in the record: {'; '.join(unlogged[:20])}"
                     + (" ..." if len(unlogged) > 20 else "") + ". Read each, log what it changes with update_project (name the file in the "
                     "source column), then offer to file it.")
    actions = _pf_role(tables, _PF_HOLDER)
    blind = [a["id"] for a in f["actions"] if a["waiting"] is None]
    if actions and blind:
        found.append(f"No opened date: {len(blind)} open action(s) have no date in '{actions.headers[actions.find(*_PF_OPENED)] if actions.find(*_PF_OPENED) is not None else 'Opened'}', "
                     f"so the days they have waited are not counted: {'; '.join(blind[:20])}. Set it to the day each was asked (its source says when)"
                     + ("" if actions.find(*_PF_OPENED) is not None else ", with create=true, which adds the column to the record only") + ".")
    found += ["Schedule: " + text for text in f["problems"]]
    scope = f"Compared with {read} document(s) in the folder" + (f"; not read: {'; '.join(unread)}" if unread else "") + "."
    lines = [f"{f['name']}: {len(found)} thing(s) to check." if found else f"{f['name']}: nothing to correct.", *found, scope]
    shown = Text()
    shown.append(f["name"], "bold cyan").append("   ").append(f"{len(found)} to check" if found else "nothing to correct", "bold yellow" if found else "bold green")
    for line in found:
        label, _, rest = line.partition(": ")
        shown.append("\n").append(label, "yellow").append("  " + rest)
    shown.append("\n" + scope, "dim")
    core.term.console.print(Panel(shown, box=ui.status._panel_box(), border_style="dim", padding=(0, 1), expand=False))
    return lines


_PF_ASIDE_RE = re.compile(r"\([^()]*\)")   # an aside in brackets: an office, a phone number


PF_WIDE = {1: 30, 5: 24}     # the most cells a project's name and who it waits on get in the table of all projects
PF_NARROW = ((5, 14), (1, 16), (5, 8), (1, 10))   # and the least, in the order they give way in a narrow window
PF_WHY = 28                  # the reason is a column when it can have this many cells (or all it needs)


class _Portfolio:
    """The table of all projects, laid out when it is drawn, for the width it is drawn at: the Textual view draws
    a print again whenever the conversation changes width (the side panel opening is enough). Rich left to
    itself shrinks every column alike, the flag included. Here a project is one line whatever the window, the
    flag and the day counts are whole, and a long name or a long list of people ends in "…". The reason is the
    last column where there is room for it, and a line per project under the table where there is not."""

    HEADS = ("", "Project", "Last log", "Overdue", "Open", "Waiting on", "Why")

    def __init__(self, title: str, rows: list[list[str]]):
        self.title, self.rows = title, rows

    def __rich_console__(self, console, options):
        rows = self.rows
        widths = [max(cell_len(self.HEADS[n]), *(cell_len(row[n]) for row in rows)) for n in range(7)]
        widths = [min(w, PF_WIDE.get(n, w)) for n, w in enumerate(widths)]
        spare = lambda columns: options.max_width - sum(widths[:6]) - 3 * columns - 1   # SIMPLE_HEAD: three cells between two columns, two at each end
        why = min(widths[6], spare(7)) if widths[6] and spare(7) >= min(widths[6], PF_WHY) else 0
        for n, least in PF_NARROW:
            widths[n] -= max(min(-spare(6), widths[n] - least), 0)
        grid = Table(box=box.SIMPLE_HEAD, title=self.title, title_justify="left", title_style="bold cyan")
        for n in range(6):
            grid.add_column(self.HEADS[n], no_wrap=True, overflow="ellipsis", width=widths[n])
        if why:
            grid.add_column(self.HEADS[6], overflow="fold", width=why)
        for row in rows:
            grid.add_row(Text(row[0], _PF_COLOR[row[0]]), *map(escape, row[1:7 if why else 6]))
        yield grid
        for row in rows if not why else ():
            if row[6]:
                yield Text(" ").append(row[0], _PF_COLOR[row[0]]).append(f" {row[1]}: ", "bold").append(row[6])


def _pf_show_portfolio(folder: str, records: list[dict], missing: list[str]) -> list[str]:
    """Prints one row per project, the ones that need attention first, and returns them as plain lines, in which
    the model gets every cell whole."""
    rank = {"RED": 0, "AMBER": 1, "GREEN": 2}
    records = sorted(records, key=lambda f: (rank[f["flag"]], -(f["idle"] or 0), f["name"]))
    lines = ["Flag | Project | Last log | Worst overdue | Open actions | Waiting on | Why"]
    rows = []
    for f in records:
        acts = f["actions"]
        worst = max((a["overdue"] for a in acts), default=0)
        oldest = max(acts, key=lambda a: (a["overdue"], a["waiting"] or 0), default=None)
        cells = [f["name"], f"{_pf_days(f['idle'])} ago" if f["idle"] is not None else "", _pf_days(worst) if worst else "none", str(len(acts)),
                 ("you" if oldest["mine"] else oldest["who"] or oldest["holder"]) if oldest else "", f["why"]]
        lines.append(" | ".join([f["flag"], *cells]))
        rows.append([f["flag"], *cells[:4], " ".join(_PF_ASIDE_RE.sub(" ", cells[4]).split()) or cells[4], cells[5]])   # "(374 CS/SCX)" is for the record
    need = sum(f["flag"] != "GREEN" for f in records)
    lines.append(f"{need} of {len(records)} projects need attention.")
    if missing:
        lines.append(f"No {PF_NAME} yet: {', '.join(missing)}.")
    core.term.console.print(_Portfolio(f"Projects in {os.path.basename(folder.rstrip(chr(92) + '/')) or folder}", rows))
    core.term.console.print("[dim]" + escape("\n".join(lines[len(records) + 1:])) + "[/dim]")
    return lines


def _pf_read(folder: str, today) -> dict | str:
    """The facts of the project in `folder`, or the error to hand to the model."""
    target, err = security.paths._resolve_model_path(_pf_record(folder))
    if err or security.paths._is_sensitive_canon(target) or not security.guard._is_under(target, folder):     # a link out of the folder is not followed
        return err or f"Security Error: '{target}' is protected or is not inside its project folder, and will not be read."
    raw = toolset.textio._read_bytes_or_none(target)
    decoded = toolset.textio._decode_exact(raw) if raw is not None else None
    if decoded is None:
        return f"Error: '{target}' is not a text file." if raw is not None else f"Error: File not found: {target}"
    phi_err = security.paths._check_phi_guardrail(target, decoded[0])
    if phi_err:
        return phi_err
    try:
        meta, _, tables = _pf_parse(decoded[0])
    except ValueError as e:
        return f"Error: {target} cannot be read: {e}."
    meta.setdefault("project", os.path.basename(folder))
    facts = _pf_facts(meta, tables, today)
    facts["tracker"] = meta.get("tracker", "")
    book = os.path.join(folder, meta["tracker"]) if meta.get("tracker") else ""
    try:
        facts["stale"] = bool(book) and os.path.getmtime(book) > os.path.getmtime(target) + 2
    except OSError:
        facts["stale"] = False
    return facts


@toolset.registry.tool(
    "Checking project status",
    path=f"A project folder (or the {PF_NAME} in it) for one project, or the folder that holds the project folders for all of them at once.",
    view="For one project: 'summary' (default: where it stands), 'actions' (open actions by action owner, with days "
         "waiting and overdue), 'schedule' (a bar per step, with the steps each one waits on) or 'check' (what to correct: dollar "
         "figures in the record that no document in the folder states, loose files not yet logged, actions with no opened date, "
         "schedule dates that cannot be right). Ignored for a folder of projects, which always gets one row per project.",
)
def project_status(path: str, view: str = "summary") -> str:
    """Answer a question about where a project stands ("where is this project?", "who owes me what?", "what's
    stalled?") from its record, the PROJECT.md file in the project folder. Shows the user a small table or
    chart in the conversation and returns the same facts as text, with the day counts already worked out. Use it
    instead of reading the tracker for status questions. Reads only; saves nothing."""
    try:
        view = toolset.tracker._xl_norm(view or "summary")
        if view not in PF_VIEWS:
            return f"Error: 'view' must be one of: {', '.join(PF_VIEWS)}."
        folder, target, err = _pf_paths(path)
        if err:
            return err
        if not os.path.isdir(folder):
            return f"Error: Folder not found: {path}"
        if not security.paths._confirm_outside_workspace(folder, "Read project records"):
            return "Operation aborted: User did NOT approve reading a folder outside the working directory."
        today = _pf_today()
        seen = "\n[The user has been shown this as a table. Do not repeat it: answer in a sentence or two and add only what they asked beyond it.]"
        if os.path.isfile(target):
            facts = _pf_read(folder, today)
            if isinstance(facts, str):
                return facts
            lines = (_pf_show_summary(facts) if view == "summary" else _pf_show_actions(facts) if view == "actions"
                     else _pf_show_schedule(facts, today) if view == "schedule" else _pf_show_check(folder, facts, facts["tracker"]))
            if facts["stale"]:
                lines.append("The tracker workbook was saved after this record. Call update_project on the folder to take in what changed there.")
            lines += _pf_unused_old(folder, target)
            if view == "check":
                return "\n".join(lines) + ("\n[The user has been shown this list. Do not repeat it. Correct what the documents settle with update_project, "
                                           "and ask the user about anything they do not settle.]" if len(lines) > 2 else "")
            return "\n".join(lines) + seen
        inside = sorted(n for n in os.listdir(folder) if os.path.isdir(os.path.join(folder, n)))
        have = [n for n in inside if os.path.isfile(_pf_record(os.path.join(folder, n)))]
        if not have:
            return (f"Error: '{folder}' has no {PF_NAME}, and no folder inside it has one. "
                    "Call update_project on a project folder to create its record from its tracker.")
        records, problems = [], []
        for n in have:
            facts = _pf_read(os.path.join(folder, n), today)
            records.append(facts) if isinstance(facts, dict) else problems.append(f"{n}: {facts}")
        # A folder named with a leading underscore or dot holds what the projects share (slides, templates), not a project
        lines = _pf_show_portfolio(folder, records, [n for n in inside if n not in have and not n.startswith(("_", "."))]) if records else []
        return "\n".join(lines + problems) + (seen if records else "")
    except Exception as e:
        return f"Error reading project status for '{path}': {e}"
