"""Diff rendering, menus, the line prompt, and completions."""

import os
import re
import sys
from rich.cells import cell_len, set_cell_size
from rich.text import Text

import eustace.agent.connections  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, security, toolset, ui

# =====================================================================
# TERMINAL UI: diff rendering, approval menu, input box, slash commands
# =====================================================================

UI_FEATURE = "The interactive input box"
_UI_IO: dict = {"input": None, "output": None}  # tests substitute a pipe input and a dummy output
_DEL_STYLE, _ADD_STYLE = "#ffc1c5 on #4a1519", "#b9f0c0 on #12361a"
_UI_STYLE = {
    "frame.border": "#6a6a6a", "prompt": "bold ansicyan", "status": "#8f8f8f",
    # Not "menu.*": prompt_toolkit styles its own "menu" class white on gray, and these would inherit that
    # background (the descriptions in the / list were gray on gray).
    "pick.current": "bg:#1f3a3a #ffffff", "pick.meta": "#a8a8a8", "question": "bold", "current": "ansicyan",
    "auto": "bold ansiyellow", "admin": "bg:ansired #0c0c0c bold", "flash": "ansiyellow",
}
ADMIN_BADGE = " ! ADMIN "
AUTO_BADGE = ">> AUTO "  # plain characters: the arrows used before are in neither Consolas nor Cascadia Mono


def _ui_enabled() -> bool:
    """True when the full-screen view can be shown: a real console on both ends, not switched off with
    EUSTACE_PLAIN=1, and the view's library loadable. Otherwise Eustace uses plain typed prompts."""
    if core.env.HEADLESS or os.environ.get("EUSTACE_PLAIN", "").strip() not in ("", "0"):
        return False
    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            return False
        return ui.view._view_class().available()
    except Exception:
        return False


def _diff_rows(diff_text: str) -> list[tuple]:
    """Parses a unified diff into display rows (kind, old_no, old_text, new_no, new_text):
    'ctx' is an unchanged line, 'chg' pairs a removed line with an added one (either side may be None),
    'sep' separates hunks, and 'note' carries a remark in old_text."""
    rows, dels, adds = [], [], []
    old_no = new_no = 1
    seen_hunk = False

    def flush():
        for i in range(max(len(dels), len(adds))):
            d = dels[i] if i < len(dels) else (None, None)
            a = adds[i] if i < len(adds) else (None, None)
            rows.append(("chg", d[0], d[1], a[0], a[1]))
        dels.clear()
        adds.clear()

    for line in diff_text.split("\n"):
        hunk = re.match(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
        if hunk:
            flush()
            if seen_hunk:
                rows.append(("sep", None, None, None, None))
            seen_hunk = True
            old_no, new_no = max(int(hunk.group(1)), 1), max(int(hunk.group(2)), 1)
        elif not seen_hunk and line.startswith(("--- ", "+++ ")):
            continue
        elif line.startswith("-"):
            dels.append((old_no, line[1:]))
            old_no += 1
        elif line.startswith("+"):
            adds.append((new_no, line[1:]))
            new_no += 1
        elif line.startswith("\\"):
            flush()
            rows.append(("note", None, line[1:].strip(), None, None))
        elif line:
            flush()
            text = line[1:] if line.startswith(" ") else line
            rows.append(("ctx", old_no, text, new_no, text))
            old_no += 1
            new_no += 1
    flush()
    return rows


def _render_diff(rows: list[tuple], width: int) -> Text:
    """Draws diff rows. Side by side (before | after) when the window is at least 100 columns, there is a
    'before' to show, and every changed line fits in half the width; otherwise stacked with line numbers."""
    numbers = [n for r in rows for n in (r[1], r[3]) if n is not None]
    num_w = max(len(str(max(numbers, default=0))), 2)
    col_w = (width - 2 * (num_w + 1) - 3) // 2
    changed = [r for r in rows if r[0] == "chg"]
    has_before = any(r[0] == "ctx" for r in rows) or any(r[2] is not None for r in changed)
    fits = all(cell_len(t) <= col_w for r in changed for t in (r[2], r[4]) if t is not None)
    out = Text(no_wrap=True, overflow="crop")

    def number(n) -> str:
        return f"{'' if n is None else n:>{num_w}} "

    if width >= 100 and has_before and fits:
        out.append(f"{'':>{num_w}} {set_cell_size('before', col_w)} │ {'':>{num_w}} after\n", style="dim")
        for kind, old_no, old, new_no, new in rows:
            if kind == "sep":
                out.append(f"{'':>{num_w}} {set_cell_size('…', col_w)} │ {'':>{num_w}} …\n", style="dim")
            elif kind == "note":
                out.append(f"{'':>{num_w}} {old}\n", style="dim")
            else:
                left_style = _DEL_STYLE if kind == "chg" and old is not None else ""
                right_style = _ADD_STYLE if kind == "chg" and new is not None else ""
                out.append(number(old_no), style=left_style or "dim")
                out.append(set_cell_size(old or "", col_w), style=left_style)
                out.append(" │ ", style="dim")
                out.append(number(new_no), style=right_style or "dim")
                out.append(set_cell_size(new or "", col_w), style=right_style)
                out.append("\n")
    else:
        out.no_wrap, out.overflow = False, "fold"
        pad = max(width - num_w - 3, 1)
        for kind, old_no, old, new_no, new in rows:
            if kind == "sep":
                out.append(f"{'':>{num_w}}   …\n", style="dim")
            elif kind == "note":
                out.append(f"{'':>{num_w}}   {old}\n", style="dim")
            elif kind == "ctx":
                out.append(number(new_no), style="dim")
                out.append(f"  {new}\n")
            else:
                if old is not None:
                    out.append(f"{number(old_no)}- {old}".ljust(pad + num_w + 3) + "\n", style=_DEL_STYLE)
                if new is not None:
                    out.append(f"{number(new_no)}+ {new}".ljust(pad + num_w + 3) + "\n", style=_ADD_STYLE)
    out.rstrip()
    return out


MENU_ROWS = 10   # choices shown at once; a longer list (saved sessions, models) scrolls under the highlight


def _menu_window(count: int, current: int | None, rows: int = MENU_ROWS) -> tuple[int, int]:
    """Which choices of a list to show, as (first, one past the last): all of a short list, and for a long one
    the stretch around the highlighted choice."""
    if count <= rows:
        return 0, count
    first = max(min((current or 0) - rows // 2, count - rows), 0)
    return first, first + rows


MENU_NOTE_ROWS = 3   # rows under a list for what is known about the highlighted choice


def _menu_note_rows(notes: dict | None, options: list[tuple[str, str]], index: int | None, room: int) -> list[str]:
    """The rows under a list that describe its highlighted choice: none for a list without notes, else always
    MENU_NOTE_ROWS of them (blank where there is nothing to say), so the list keeps its place as the highlight
    moves. A row too long for the window ends in …"""
    if not notes:
        return []
    rows = str(notes.get(options[index][0], "")).split("\n") if index is not None and 0 <= index < len(options) else []
    rows = [r if cell_len(r) <= room else set_cell_size(r, max(room - 1, 1)).rstrip() + "…" for r in rows[:MENU_NOTE_ROWS]]
    return rows + [""] * (MENU_NOTE_ROWS - len(rows))


def _ask_menu(question: str, options: list[tuple[str, str]], allow_view: bool = False, index: int | None = None,
              notes: dict[str, str] | None = None) -> str | None:
    """Arrow-key menu. Returns the chosen option's key, "view" (V, when allowed), or None when cancelled.
    notes gives, for an option's key, up to MENU_NOTE_ROWS lines shown under the list while it is highlighted.

    Nothing is highlighted at first and only Enter confirms, so neither a stray key nor text typed before the
    menu appeared can choose an option. A list the user asked for by name (/resume, /model) passes index to start
    on a choice: Enter then takes it. Menus belong to the full-screen view; without it nothing is chosen, and
    every caller asks its question as a typed line instead."""
    if ui.view.SCREEN is not None:
        return ui.view.SCREEN.ask_menu(question, options, allow_view, index, notes)
    return None


def _ask_line(prompt_text: str) -> str:
    """One line of free text ("" if cancelled)."""
    if ui.view.SCREEN is not None:
        return ui.view.SCREEN.ask_line(prompt_text)
    core.term.forget_typed_ahead()
    return input("  " + prompt_text).strip()


# --- Files dragged in. The console types a file's full path when the file is dropped on its window, in double
# quotes when the path has a space in it. The view takes such a path out of the box and shows the file's name
# above it; the paths travel at the end of the message, in one line the model reads and the screen shows as names.
DROPPED_MARK = "[Files the user dropped into Eustace for this request: "
MAX_DROPPED = 10
_DROPPED_TOKENS = re.compile(r'"([^"\r\n]+)"|([^\s"]+)')
_DROPPED_LINE = re.compile(r"\n\n" + re.escape(DROPPED_MARK) + r'("[^"\n]+"(?:, "[^"\n]+")*)\]\s*\Z')


def dropped_paths(text: str) -> list[str]:
    """The files and folders text names, when it is nothing but full paths of things that exist (one, or several
    with spaces between them); [] for anything else, so a sentence with a path in it stays a sentence."""
    text = text.strip()
    if not text or len(text) > 4000 or not re.fullmatch(r'(?:(?:"[^"\r\n]+"|[^\s"]+)\s*)+', text):
        return []
    found = []
    for quoted, bare in _DROPPED_TOKENS.findall(text):
        path = quoted or bare
        drive = os.path.splitdrive(path)[0]
        if not os.path.isabs(path) or (os.name == "nt" and (not drive or path.startswith(("\\\\?\\", "\\\\.\\")))):
            return []
        try:
            if not os.path.exists(path):
                return []
        except (OSError, ValueError):
            return []
        path = os.path.normpath(path)
        if path not in found:
            found.append(path)
    return found if len(found) <= MAX_DROPPED else []


def with_dropped(typed: str, paths: list[str]) -> str:
    """The message to send: what was typed, then the line that names the dropped files."""
    return typed + ("\n\n" + DROPPED_MARK + ", ".join(f'"{path}"' for path in paths) + "]" if paths else "")


def split_dropped(text: str) -> tuple[str, list[str]]:
    """(what was typed, the dropped files) of a message made by with_dropped; (text, []) for any other."""
    found = _DROPPED_LINE.search(text)
    if not found:
        return text, []
    return text[:found.start()], re.findall(r'"([^"\n]+)"', found.group(1))


def dropped_label(path: str) -> str:
    """A dropped file as the screen names it: its name, and the folder it is in the way a person would say it."""
    path = path.rstrip("\\/") or path
    name, folder = os.path.basename(path) or path, os.path.dirname(path)
    return name + (f" (in {security.checkpoints._friendly_folder(folder)})" if folder and folder != path else "")


def _complete_paths(fragment: str, limit: int = 50) -> list[str]:
    """Files and folders under the working directory matching a partly typed relative path. Shown to the user
    only, but protected files and ignored folders are still left out so they are never suggested."""
    fragment = fragment.replace("/", os.sep)
    folder, _, prefix = fragment.rpartition(os.sep)
    if os.path.isabs(fragment) or ".." in fragment.split(os.sep) or ":" in fragment:
        return []
    base = os.path.join(os.getcwd(), folder)
    found = []
    try:
        entries = sorted(os.scandir(base), key=lambda e: (not e.is_dir(), e.name.lower()))
    except OSError:
        return []
    for entry in entries:
        if not entry.name.lower().startswith(prefix.lower()) or entry.name in security.guard.IGNORE_DIRS:
            continue
        try:
            if security.paths._is_sensitive_canon(security.paths._canonical_path(entry.path)):
                continue
        except ValueError:
            continue
        shown = os.path.join(folder, entry.name) if folder else entry.name
        found.append(shown + (os.sep if entry.is_dir() else ""))
        if len(found) >= limit:
            break
    return found


def _complete_folders(fragment: str, limit: int = 50) -> list[str]:
    """Folders matching a partly typed path for /cd: from the working folder, a full path, or one that starts
    with ~. Each keeps the spelling it was typed in. Protected and ignored folders are left out."""
    fragment = fragment.lstrip().lstrip("\"'").replace("/", os.sep)
    folder, _, prefix = fragment.rpartition(os.sep)
    if fragment.startswith(os.sep * 2):
        return []   # a network path by server name: /cd does not go there
    lead = folder + os.sep if os.sep in fragment else ""
    found = []
    try:
        entries = sorted(os.scandir(os.path.abspath(os.path.expanduser(lead or "."))), key=lambda e: e.name.lower())
    except OSError:
        return []
    for entry in entries:
        try:
            if (not entry.name.lower().startswith(prefix.lower()) or entry.name in security.guard.IGNORE_DIRS
                    or not entry.is_dir() or security.paths._is_sensitive_canon(security.paths._canonical_path(entry.path))):
                continue
        except (OSError, ValueError):
            continue
        found.append(lead + entry.name + os.sep)
        if len(found) >= limit:
            break
    return found


def _completions_for(text: str) -> list[tuple[str, int, str]]:
    """Completions for the text before the cursor as (replacement, start offset, description): slash commands
    while typing the first word, file paths after an @."""
    if text.startswith("/") and not any(c.isspace() for c in text):
        typed_text = text.lower()
        rows = [(name, -len(text), desc) for name, (desc, _) in ui.tips.COMMANDS.items() if name.startswith(typed_text)]
        rows += [(f"/{n}", -len(text), f"Skill: {s['description'][:70]}") for n, s in agent.skills.SKILLS.items()
                 if f"/{n}".startswith(typed_text)]
        return rows
    cd = re.fullmatch(r"/cd[ \t]+(.*)", text, re.IGNORECASE)
    if cd:   # the whole rest of the line is the folder, spaces and all
        return [(path, -len(cd.group(1)), "") for path in _complete_folders(cd.group(1))]
    preview = re.fullmatch(r"/preview[ \t]+(.*)", text, re.IGNORECASE)
    if preview:   # a file the pane can draw, or a folder on the way to one
        return [(path, -len(preview.group(1)), "") for path in _complete_paths(preview.group(1))
                if path.endswith(os.sep) or ui.preview.kind_of(path)]
    at = re.search(r"(?:^|\s)@([^\s@]*)$", text)
    if at:
        return [(path, -len(at.group(1)), "") for path in _complete_paths(at.group(1))]
    return []
