"""Your list: the user's own to-dos."""

import json
import os
import re
from rich.markup import escape
from rich.panel import Panel
from rich.text import Text

import eustace.toolset.charts  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, security, toolset, ui

# =====================================================================
# YOUR LIST: the user's own to-dos. The checklist above is Eustace's progress on one plan and ends with the
# conversation; this list is the user's, is kept in the settings folder, and is there after a restart, /new
# or /resume. It is changed by one tool (when the user asks) and by /todo (with no request to the model).
# =====================================================================

# in the settings folder: {"items": [{"text", "done"}], "before": the list before the last change}. An item the
# model wrote while the conversation held text from outside (an email, a web page) also has "outside": true. The
# list outlives the conversation, so such an item would otherwise carry that text into one that never read it.
TODO_FILE = "todo.json"
MAX_TODO_ITEMS = 100
MAX_TODO_TEXT = 200
TODO_PRINT_ROWS = 12               # items shown in the conversation after a change; /todo shows all of them
TODO_ACTIONS = ("add", "done", "reopen", "edit", "remove", "list")
# items/before: the list and the one before its last change. stamp: the file as last read or written, so a
# change made in another Eustace window is picked up. seen: the list as the model was last shown it in this
# conversation (None: not yet), so a number it sends always means the item it read beside that number.
_TODO: dict = {"items": [], "before": None, "stamp": None, "seen": None}

TODO_GUIDANCE = (
    "\n# The user's to-do list\n"
    "- `update_todo_list` holds what the user has to do. It is not your checklist: `update_tasks` tracks your "
    "steps on a plan. After a change, confirm in one short line and do not write the list out again: it is "
    "already on their screen.\n"
)

def _todo_path() -> str:
    return os.path.join(core.env.EUSTACE_HOME, TODO_FILE)


def _todo_stamp() -> tuple:
    path = _todo_path()
    try:
        found = os.stat(path)
        return path, found.st_mtime_ns, found.st_size
    except OSError:
        return path, None, None


def _clean_todos(raw) -> list[dict]:
    """What a list read from the file is trusted to hold: one line of text and whether it is done, with what
    is left to do first (the order every change keeps, so an item's number is its row on the screen)."""
    items = [{"text": toolset.plan._clean_line(t["text"], MAX_TODO_TEXT), "done": t.get("done") is True,
              **({"outside": True} if t.get("outside") is True else {})}
             for t in (raw if isinstance(raw, list) else []) if isinstance(t, dict) and str(t.get("text") or "").strip()]
    return sorted(items[:MAX_TODO_ITEMS], key=lambda t: t["done"])


def todo_items() -> list[dict]:
    """The user's list, read again whenever its file is not the one last read or written (first use, another
    Eustace window, an edit by hand). A file that cannot be read as a list is set aside, never written over."""
    stamp = _todo_stamp()   # taken before the read: a write that lands in between is picked up by the next call
    if stamp == _TODO["stamp"]:
        return _TODO["items"]
    data: dict = {}
    if stamp[1] is not None:
        try:
            with open(stamp[0], "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                raise ValueError("not a to-do list")
        except OSError:
            return _TODO["items"]   # there but not readable right now: keep what is known and look again next time
        except ValueError:
            data = {}
            try:
                os.replace(stamp[0], stamp[0] + ".unreadable")
            except OSError:
                pass
            stamp = _todo_stamp()
    before = data.get("before")
    _TODO.update(items=_clean_todos(data.get("items")), before=_clean_todos(before) if isinstance(before, list) else None,
                 stamp=stamp)
    return _TODO["items"]


def todo_open() -> int:
    return sum(not t["done"] for t in todo_items())


def _set_todos(items: list[dict]) -> str | None:
    """Makes items the list and keeps the one before it for /todo undo. Returns what went wrong, or None."""
    before = [dict(t) for t in todo_items()]
    try:
        core.config._write_json_atomic(_todo_path(), {"items": items, "before": before})
    except OSError as e:
        return f"the list could not be saved ({e.strerror or e})"
    _TODO.update(items=items, before=before, stamp=_todo_stamp())
    if ui.view.SCREEN is not None:
        ui.view.SCREEN.invalidate()
    return None


def _pick_todos(numbers, words, prefer=None) -> tuple[list[int], str | None]:
    """The places in the list that numbers (counted from 1) and words (a few words from an item, in any case)
    point at, in list order; or what is wrong. Words that fit several items choose the one prefer is true
    for (the one still to do, for checking off) when that settles it."""
    items, picked = todo_items(), set()
    for n in numbers:
        if not 1 <= n <= len(items):
            return [], f"there is no item {n}" + (f"; the list has {len(items)}" if items else "; the list is empty")
        picked.add(n - 1)
    for phrase in words:
        wanted = " ".join(str(phrase).casefold().split())
        fits = [i for i, t in enumerate(items) if wanted and wanted in t["text"].casefold()]
        for narrower in (lambda i: items[i]["text"].casefold() == wanted, lambda i: prefer is not None and prefer(items[i])):
            fits = [i for i in fits if narrower(i)] or fits
        if len(fits) != 1:
            shown = toolset.plan._clean_line(phrase, 60)
            return [], (f"nothing on the list matches \"{shown}\"" if not fits else
                        f"\"{shown}\" matches items {', '.join(str(i + 1) for i in fits)}; say which by number")
        picked.add(fits[0])
    if not picked:
        return [], "say which item, by its number or by a few of its words"
    return sorted(picked), None


def _named(items: list[dict], what: str) -> str:
    """One item by its text, several by their count."""
    return items[0]["text"] if len(items) == 1 else f"{len(items)} {what}"


def change_todos(action: str, texts=(), numbers=(), words=(), outside: bool = False) -> tuple[bool, str]:
    """One change to the user's list, for the tool and for /todo alike: (whether it was made, what to say).
    Nothing is half done: a change that names one wrong item changes none. `outside` marks the wording of an
    added or edited item as written while the conversation held text from outside; the user's own /todo never is."""
    mark = {"outside": True} if outside else {}
    current = todo_items()
    items = [dict(t) for t in current]
    if action == "add":
        have = {t["text"].casefold() for t in items if not t["done"]}
        new = []
        for raw in texts:
            line = toolset.plan._clean_line(raw, MAX_TODO_TEXT)
            if line and line.casefold() not in have:   # asked twice, added once
                have.add(line.casefold())
                new.append({"text": line, "done": False, **mark})
        if not new:
            return False, "that is already on the list" if any(str(t).strip() for t in texts) else "say what to add"
        if len(items) + len(new) > MAX_TODO_ITEMS:
            return False, (f"the list holds at most {MAX_TODO_ITEMS} items and has {len(items)}; "
                           "/todo clear removes the ones checked off")
        note, items = f"Added: {_named(new, 'items')}", items + new
    elif action in ("done", "reopen"):
        done = action == "done"
        picked, err = _pick_todos(numbers, words, prefer=lambda t: t["done"] != done)
        if err:
            return False, err
        changed = [items[i] for i in picked if items[i]["done"] != done]
        if not changed:
            return False, "already checked off" if done else "not checked off"
        for t in changed:
            t["done"] = done
        note = f"{'Checked off' if done else 'Back on the list'}: {_named(changed, 'items')}"
    elif action == "edit":
        picked, err = _pick_todos(numbers, words)
        line = toolset.plan._clean_line(texts[0], MAX_TODO_TEXT) if len(texts) == 1 else ""
        if err or len(picked) != 1 or not line:
            return False, err or "an edit takes one item and its new wording"
        items[picked[0]] = {"text": line, "done": items[picked[0]]["done"], **mark}
        note = f"Item {picked[0] + 1} now reads: {line}"
    elif action == "remove":
        picked, err = _pick_todos(numbers, words)
        if err:
            return False, err
        note = f"Removed: {_named([items[i] for i in picked], 'items')}"
        items = [t for i, t in enumerate(items) if i not in picked]
    elif action == "move":
        if len(numbers) != 2 or not all(1 <= n <= len(items) for n in numbers):
            return False, "a move takes the item's number and the place to put it"
        moved = items.pop(numbers[0] - 1)
        items.insert(numbers[1] - 1, moved)
        note = f"Moved to place {numbers[1]}: {moved['text']}"
    elif action == "clear":
        gone = [t for t in items if t["done"]]
        if not gone:
            return False, "nothing is checked off"
        note, items = f"Cleared {len(gone)} checked-off item{'' if len(gone) == 1 else 's'}", [t for t in items if not t["done"]]
    elif action == "undo":
        if _TODO["before"] is None:
            return False, "there is no change to take back"
        note, items = "Took back the last change", [dict(t) for t in _TODO["before"]]
    else:
        return False, f"'{action}' is not something the list does"
    items.sort(key=lambda t: t["done"])   # what is left to do stays on top; a checked-off item drops below it
    if items == current:
        return False, "that changes nothing"
    failed = _set_todos(items)
    return (False, failed) if failed else (True, note)


def _todo_lines(items: list[dict]) -> str:
    """The list as the model reads it. The numbers are the ones the user sees."""
    if not items:
        return "The user's to-do list is empty."
    left = sum(not t["done"] for t in items)
    return (f"The user's to-do list ({left} to do, {len(items) - left} done):\n"
            + "\n".join(f"{n}. {'(done) ' if t['done'] else ''}{t['text']}" for n, t in enumerate(items, 1)))


def _render_todos(items: list[dict], limit: int | None = None) -> Text:
    """The list for the conversation, each item with its number."""
    width, out = len(str(len(items))), Text()
    shown = items if limit is None or len(items) <= limit else items[:limit - 1]
    for n, t in enumerate(shown, 1):
        out.append(f"{n:>{width}} ", style="green" if t["done"] else "cyan")
        out.append(("✓ " if t["done"] else "") + t["text"] + "\n", style="dim" if t["done"] else "")
    if len(shown) < len(items):
        out.append(f"and {len(items) - len(shown)} more: /todo shows them all\n", style="dim")
    out.rstrip()
    return out


def _print_todos(limit: int | None = None) -> None:
    items = todo_items()
    if not items:
        core.term.console.print("  [dim]Your list is empty. Ask Eustace to add something, or type /todo followed by what you need to do.[/dim]")
        return
    left = sum(not t["done"] for t in items)
    core.term.console.print(Panel(_render_todos(items, limit), title=f"[cyan]Your list · {left} to do[/cyan]" if left else "[green]Your list · all done[/green]",
                        title_align="left", border_style="dim cyan", box=ui.status._panel_box(), padding=(0, 1)))


def _show_todo_change(note: str, undoable: bool = False) -> None:
    """One line in the conversation for a change to the list. The side panel shows the list itself; when it is
    hidden (a narrow window, Ctrl+B, the plain prompt) the list follows the line."""
    core.term.console.print(f"  [green]✓[/green] [dim]Your list ·[/dim] {escape(note)}" + (" [dim](/todo undo puts it back)[/dim]" if undoable else ""))
    if ui.view.SCREEN is None or not ui.view.SCREEN.side_shown():
        _print_todos(TODO_PRINT_ROWS)


def _whole_numbers(raw) -> list[int] | None:
    """Item numbers as a model sends them (3, "3", 3.0), or None when any is something else."""
    out = []
    for n in raw if isinstance(raw, list) else [raw]:
        if isinstance(n, bool) or not re.fullmatch(r"\d{1,6}(\.0)?", str(n).strip()):
            return None
        out.append(int(float(n)))
    return out


toolset.registry.OWN_SHAPES.update({"update_todo_list.items", "update_todo_list.numbers"})   # one item or number sent bare is read
@toolset.registry.tool(
    "Updating your list",
    action={"type": "string", "enum": list(TODO_ACTIONS),
            "description": "add: put items on the list. done: check items off. reopen: uncheck them. edit: reword "
                           "one item. remove: take items off. list: read the list and change nothing."},
    items={"type": "array", "items": {"type": "string"},
           "description": "add: the things to do, one short line each. edit: the one new wording. done, reopen, "
                          "remove: a few words from each item, when you have no numbers for them."},
    numbers={"type": "array", "items": {"type": "integer"},
             "description": "done, reopen, edit, remove: the items' numbers, as this tool last showed them."},
)
def update_todo_list(action: str, items: list[str] | None = None, numbers: list[int] | None = None) -> str:
    """Change or read the user's own to-do list, which is saved on this PC and shown on their screen. Use it only
    when the user asks for a to-do list or action items, asks to add, check off, change, or remove something on
    their list, or asks what is on it. Never change it on your own. Needs no approval. Returns the list."""
    action = str(action).strip().lower()
    texts = [items] if isinstance(items, str) else items or []
    picks = _whole_numbers(numbers or [])
    if action not in TODO_ACTIONS:
        return f"Error: action must be one of {', '.join(TODO_ACTIONS)}."
    if picks is None or not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
        return "Error: items must be a list of strings and numbers a list of whole numbers. Nothing was changed."
    current = todo_items()
    snapshot = [dict(t) for t in current]
    if action == "list":
        _TODO["seen"] = snapshot
        return _todo_lines(current)
    if picks and action != "add" and _TODO["seen"] != snapshot:
        # The user changes the list too (/todo, another window), and a resumed conversation may show an old
        # one. A number is only acted on when it was read from the list as it is now.
        _TODO["seen"] = snapshot
        return ("Nothing was changed: the list is not as you last saw it, so those numbers may point at other "
                f"items. Call again with the numbers below.\n{_todo_lines(current)}")
    as_words = action in ("done", "reopen", "remove")
    made, note = change_todos(action, texts=[] if as_words else texts, numbers=picks, words=texts if as_words else [],
                              outside=bool(security.permissions._UNTRUSTED["sources"]))
    current = todo_items()
    _TODO["seen"] = [dict(t) for t in current]
    if not made:   # not worded as an error: the audit log keeps the start of those, and what is on the list stays out of it
        return f"Nothing was changed: {note}.\n{_todo_lines(current)}"
    _show_todo_change(note, undoable=action == "remove")
    return f"{note}\n{_todo_lines(current)}\nThe user sees the list on their screen. Confirm in one short line; do not repeat the list."
