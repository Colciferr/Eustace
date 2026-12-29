"""Checkpoints (/undo): the bytes of every file a write tool is about to change."""

from datetime import datetime, timezone
import hashlib
import json
import os
import re
import shutil
import time
from rich.markup import escape
from rich.panel import Panel
from rich.text import Text

import eustace.security.permissions  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, security, toolset, ui

# ---------------------------------------------------------------------
# CHECKPOINTS (/undo): the bytes of every file a write tool is about to change, saved per turn.
# ---------------------------------------------------------------------

_TURN = {"id": 0, "actions": 0, "tokens": 0}  # id: incremented at the start of each agent turn
# What the current request has touched, for the side panel, the result card and /open:
# "using" = documents read (paths), "changed" = (path, existed before) for every file a write tool was cleared to change.
_ACTIVITY: dict = {"using": [], "changed": []}
READING_TOOLS = {"read_file": ("path",), "fill_docx_template": ("template_path",), "write_pptx": ("template_path",),
                 "edit_pptx": ("path",), "edit_docx": ("path",), "update_excel": ("path",), "insert_tracker_row": ("path",), "update_tracker_row": ("path",),
                 "update_project": ("path",), "project_status": ("path",)}


def _friendly_folder(folder: str) -> str:
    """A folder the way a person would say it: "Downloads", or a path from the home folder ("~\\Projects\\Q3")."""
    home = os.path.expanduser("~")
    folder = folder.rstrip("\\/") or folder
    if os.path.normcase(folder) == os.path.normcase(home):
        return "your home folder"
    if os.path.normcase(folder).startswith(os.path.normcase(home) + os.sep):
        inside = folder[len(home) + 1:]
        return inside if os.sep not in inside else "~" + os.sep + inside
    return folder


def _note_reading(fn_name: str, fn_args: dict, result: str) -> None:
    """Remembers a document a tool just read, unless the read was refused or failed."""
    if str(result).startswith(("Error", "Security Error", "Operation aborted")):
        return
    for key in READING_TOOLS.get(fn_name, ()):
        raw = str(fn_args.get(key) or "").strip()
        if raw and not any(os.path.normcase(raw) == os.path.normcase(u) for u in _ACTIVITY["using"]):
            _ACTIVITY["using"].append(raw)
MAX_CHECKPOINT_FILE_BYTES = 100 * 1024 * 1024
CHECKPOINT_MAX_AGE_DAYS = 7
CHECKPOINT_MAX_TOTAL_BYTES = 200 * 1024 * 1024


def _checkpoints_base() -> str:
    return os.path.join(core.env.EUSTACE_HOME, "checkpoints")


def _checkpoints_root() -> str:
    """This run's checkpoints (one folder per Eustace run, named for when it started)."""
    return os.path.join(_checkpoints_base(), agent.sessions.RUN_NAME)


def _turn_dir(turn: int) -> str:
    return os.path.join(_checkpoints_root(), f"turn_{turn:05d}")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load_manifest(turn_dir: str) -> dict | None:
    try:
        with open(os.path.join(turn_dir, "manifest.json"), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) and isinstance(data.get("files"), list) else None
    except (OSError, ValueError):
        return None


def _checkpoint(target: str) -> None:
    """Saves target's current bytes (or the fact that it does not exist yet) before a write tool changes it.
    Only the first write to a file in a turn is recorded, which is the state /undo should return to. Failure
    to save is reported, never fatal."""
    if target.lower().endswith(security.permissions._SCRIPT_EXTENSIONS):
        security.permissions._SESSION_WRITTEN_SCRIPTS.add(os.path.basename(target).lower())
    if os.path.isdir(target):
        return
    turn_dir = _turn_dir(_TURN["id"])
    try:
        manifest = _load_manifest(turn_dir) or {
            "turn": _TURN["id"], "created": datetime.now(timezone.utc).isoformat(),
            "request": _TURN.get("request", ""), "files": []}
        key = os.path.normcase(target)
        if any(os.path.normcase(f.get("path", "")) == key for f in manifest["files"]):
            ui.preview.watch(target)
            return
        entry = {"path": target, "existed": os.path.isfile(target)}
        _ACTIVITY["changed"].append((target, entry["existed"]))
        if entry["existed"]:
            if os.path.getsize(target) > MAX_CHECKPOINT_FILE_BYTES:
                raise OSError(f"larger than {MAX_CHECKPOINT_FILE_BYTES // (1024 * 1024)} MB")
            data = toolset.textio._read_bytes_or_none(target)
            if data is None:
                raise OSError("could not read it")
            entry["blob"] = f"{len(manifest['files']):04d}.bin"
            entry["sha256_before"] = _sha256(data)
            os.makedirs(turn_dir, exist_ok=True)
            with open(os.path.join(turn_dir, entry["blob"]), "wb") as f:
                f.write(data)
            ui.preview.watch(target, before=os.path.join(turn_dir, entry["blob"]))   # the pane marks what changes against these bytes
        else:
            ui.preview.watch(target, before="")
        manifest["files"].append(entry)
        core.config._write_json_atomic(os.path.join(turn_dir, "manifest.json"), manifest)
    except (OSError, ValueError) as e:
        core.term.console.print(f"  [yellow]Could not save an undo checkpoint for {escape(target)} ({escape(str(e))}); "
                      "/undo will not restore this file.[/yellow]")


def _finalize_checkpoints(turn: int) -> None:
    """Records what each checkpointed file looks like after the turn, so /undo can tell when it was changed
    again afterwards."""
    turn_dir = _turn_dir(turn)
    manifest = _load_manifest(turn_dir)
    if not manifest:
        return
    for entry in manifest["files"]:
        data = toolset.textio._read_bytes_or_none(entry["path"]) if os.path.isfile(entry["path"]) else None
        entry["sha256_after"] = _sha256(data) if data is not None else None
    try:
        core.config._write_json_atomic(os.path.join(turn_dir, "manifest.json"), manifest)
    except OSError:
        pass


def checkpoint_history(limit: int = 9) -> list[tuple[str, dict]]:
    """Turns with file changes on record, newest first, from this run and earlier ones (pruning keeps 7 days)."""
    base = _checkpoints_base()
    found = []
    try:
        runs = os.listdir(base)
    except OSError:
        return []
    for run in runs:
        try:
            names = os.listdir(os.path.join(base, run))
        except OSError:
            continue
        for name in names:
            if not re.fullmatch(r"turn_\d{5}", name):
                continue
            turn_dir = os.path.join(base, run, name)
            manifest = _load_manifest(turn_dir)
            if manifest and manifest["files"]:
                # run folders are named by start time, so (run, turn) orders turns even when "created" is missing
                found.append(((str(manifest.get("created", "")), run, name), turn_dir, manifest))
    found.sort(key=lambda f: f[0], reverse=True)
    return [(d, m) for _, d, m in found[:limit]]


def _change_label(manifest: dict) -> str:
    """How a turn is named to the user: when it happened and what they asked for."""
    when = ""
    try:
        when = datetime.fromisoformat(manifest["created"]).astimezone().strftime("%b %d %I:%M %p").replace(" 0", " ")
    except (KeyError, TypeError, ValueError):
        pass
    request = toolset.plan._clean_line(manifest.get("request") or "", 60)
    what = f"\u201c{request}\u201d" if request else "an earlier request"
    n = len(manifest["files"])
    return f"{when + '  ' if when else ''}{what}  ({n} file{'s' if n != 1 else ''})"


def undo_last_turn() -> str | None:
    """Puts back the files the most recent request changed, after one confirmation."""
    return undo_changes(1)


def undo_changes(count: int, history: list[tuple[str, dict]] | None = None) -> str | None:
    """Goes back to before the count-th most recent request that changed files: that request's changes and every
    newer one are reverted together, after one confirmation. Each file returns to how it was before the oldest
    of those requests touched it. Returns a note for the model, or None when nothing was undone."""
    history = checkpoint_history(max(count, 1)) if history is None else history
    if not history:
        core.term.console.print("[dim yellow]Nothing to undo: Eustace has no file changes on record from the last "
                      f"{CHECKPOINT_MAX_AGE_DAYS} days.[/dim yellow]")
        return None
    outcome = revert_turns(history[:max(1, min(count, len(history)))])
    if outcome is None:
        core.term.console.print("[dim]Undo cancelled.[/dim]")
        return None
    _print_reverted(*outcome)
    if not outcome[0]:
        return None
    return "The user ran /undo, which reverted these file changes: " + "; ".join(outcome[0]) + "."


def _print_reverted(done: list[str], failed: list[str]) -> None:
    for line in done:
        verb, _, path = line.partition(" ")
        if getattr(ui.view.SCREEN, "cards", False):   # the window: the file by its name, as its Saved card named it
            path = "Project notes" if os.path.basename(path) == "PROJECT.md" else os.path.basename(path)
        shown = ("Put back " if verb == "restored" else "Removed ") + path
        core.term.console.print(f"  [green]✓ {escape(security.paths._visible_controls(shown))}[/green]")
    for line in failed:
        core.term.console.print(f"  [bold red]× {escape(security.paths._visible_controls(line))}[/bold red]")


def revert_turns(chosen: list[tuple[str, dict]]) -> tuple[list[str], list[str]] | None:
    """Reverts the file changes of these requests (checkpoint_history entries, newest first) together, after
    one confirmation. Each file returns to how it was before the oldest of them touched it. Returns what was
    done ("restored <path>", "deleted <path>") and what could not be ("<path>: why"), or None when the user
    said no."""

    # Per file: the oldest chosen entry says what to restore; the newest says what Eustace last left there.
    # A file that differs from what Eustace left, or that changed between two requests, was edited by someone else.
    plan: dict[str, dict] = {}
    for _, manifest in chosen:
        for entry in reversed(manifest["files"]):
            key = os.path.normcase(entry["path"])
            item = plan.setdefault(key, {"path": entry["path"], "newest": entry, "drifted": False})
            if item.get("oldest") is not None and "sha256_after" in entry and \
                    item["oldest"].get("sha256_before") != entry["sha256_after"]:
                item["drifted"] = True  # changed between this request and the next one that touched it
            item["oldest"] = entry
    lines, changed_since, named = [], 0, []
    for item in plan.values():
        now = toolset.textio._read_bytes_or_none(item["path"]) if os.path.isfile(item["path"]) else None
        newest = item["newest"]
        if "sha256_after" in newest and (_sha256(now) if now is not None else None) != newest["sha256_after"]:
            item["drifted"] = True
        changed_since += item["drifted"]
        item["exists_now"] = now is not None
        action = ("put back" if item["oldest"]["existed"] else
                  "remove (Eustace created it)" if now is not None else "already gone")
        base = os.path.basename(item["path"])
        named.append(("Project notes" if base == toolset.project.PF_NAME else base,
                      "put back" if item["oldest"]["existed"] else "removed (Eustace made it)" if now is not None else "already gone"))
        lines.append(f"{action:<28} {item['path']}" + ("   [edited since Eustace changed it; those edits will be lost]"
                                                       if item["drifted"] else ""))
    detail = "[dim]" + escape(security.paths._visible_controls("\n".join(lines))) + "[/dim]"
    if changed_since:
        detail += f"\n[bold yellow]{changed_since} file(s) changed after Eustace wrote them.[/bold yellow]"
    title = (f"Undo changes from {_change_label(chosen[0][1])}" if len(chosen) == 1 else
             f"Go back to before {_change_label(chosen[-1][1])} and the {len(chosen) - 1} newer request(s)")
    handler = security.paths.APPROVAL_HANDLER
    previous_tool, previous_context = getattr(handler, "current_tool", ""), getattr(handler, "context", None)
    handler.current_tool = ""
    # the full-screen views ask on their plain card, as for any other change: what goes back, by name, and Undo or not
    handler.context = {"kind": "undo", "target": None, "command": None, "files": named, "lost": changed_since}
    try:
        ok = handler.request_approval(title, detail_text=detail, always_ask=True)
    finally:
        handler.current_tool, handler.context = previous_tool, previous_context
        handler.last_feedback = ""   # nothing typed at this question is for the model
    if not ok:
        return None

    blob_dirs = {id(e): d for d, m in chosen for e in m["files"]}
    done, failed, settled = [], [], set()
    for key, item in plan.items():
        path, entry = item["path"], item["oldest"]
        try:
            if security.paths._has_link_component(path) or security.paths._is_protected_path(path) or security.paths._is_sensitive_canon(path):
                raise OSError("the location is now protected or passes through a link")
            if entry["existed"]:
                with open(os.path.join(blob_dirs[id(entry)], entry["blob"]), "rb") as f:
                    data = f.read()
                if _sha256(data) != entry.get("sha256_before"):
                    raise OSError("the saved copy is damaged")
                os.makedirs(os.path.dirname(path), exist_ok=True)
                tmp = f"{path}.{os.getpid()}.undo.tmp"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, path)
                done.append(f"restored {path}")
            elif os.path.isfile(path):
                os.remove(path)
                done.append(f"deleted {path}")
            settled.add(key)
        except OSError as e:
            failed.append(f"{path}: {e}")
    # Keep what could not be restored, so it can be tried again after fixing the cause
    for turn_dir, manifest in chosen:
        manifest["files"] = [e for e in manifest["files"] if os.path.normcase(e["path"]) not in settled]
        if manifest["files"]:
            try:
                core.config._write_json_atomic(os.path.join(turn_dir, "manifest.json"), manifest)
            except OSError:
                pass
        else:
            shutil.rmtree(turn_dir, ignore_errors=True)
    security.paths.log_event("undo", restored=done, failed=failed)
    return done, failed


def changed_files_note(turn: int) -> str | None:
    """One line after a request that changed files: which ones, and that /undo puts them back."""
    manifest = _load_manifest(_turn_dir(turn))
    if not manifest or not manifest["files"]:
        return None
    names = [os.path.basename(e["path"]) + ("" if e["existed"] else " (new)") for e in manifest["files"]]
    shown = ", ".join(names[:4]) + (f", and {len(names) - 4} more" if len(names) > 4 else "")
    return f"Changed {len(names)} file{'s' if len(names) != 1 else ''}: {shown}  ·  /undo puts {'them' if len(names) != 1 else 'it'} back"


_LAST_RESULT: list[str] = []   # the files the newest request changed, for /open and /show


def _saved_card(turn_dir: str) -> list[dict] | None:
    """Shows the files the request recorded in turn_dir changed as the view's Saved card, and makes them the
    ones /open and /show mean. The files still there, or None when the view draws no cards (or none is left)."""
    manifest = _load_manifest(turn_dir)
    files = [e for e in (manifest or {}).get("files", []) if os.path.isfile(e["path"])]
    if not files:
        return None
    shown = [{"n": n, "name": security.paths._visible_controls(os.path.basename(e["path"])), "new": not e["existed"],
              "folder": security.paths._visible_controls(_friendly_folder(os.path.dirname(e["path"])))} for n, e in enumerate(files[:6], 1)]
    turn = "/".join(os.path.normpath(turn_dir).split(os.sep)[-2:])   # names the request to the card's Undo button (/undo card)
    if ui.view.SCREEN is None or not ui.view.SCREEN.show_card("saved", {"files": shown, "more": max(len(files) - 6, 0), "turn": turn}):
        return None
    _LAST_RESULT[:] = [e["path"] for e in files]
    return files


def _print_result_card(turn: int) -> None:
    """After a request that changed files (full-screen view): each file, where it is, and what can be done next."""
    if _saved_card(_turn_dir(turn)):
        return   # the view draws each file with its own Open, Show in folder and Undo buttons
    manifest = _load_manifest(_turn_dir(turn))
    files = [e for e in (manifest or {}).get("files", []) if os.path.isfile(e["path"])]
    if not files:
        return
    _LAST_RESULT[:] = [e["path"] for e in files]
    body = Text()
    for n, entry in enumerate(files[:6], 1):
        name, folder = os.path.basename(entry["path"]), _friendly_folder(os.path.dirname(entry["path"]))
        body.append(f"{n}. " if len(files) > 1 else "", style="dim")
        body.append(security.paths._visible_controls(name), style="bold")
        body.append(f"   {'Changed' if entry['existed'] else 'New'} · in {security.paths._visible_controls(folder)}\n", style="dim")
    if len(files) > 6:
        body.append(f"and {len(files) - 6} more\n", style="dim")
    number = " 1" if len(files) > 1 else ""
    body.append(f"/open{number}", style="cyan")
    body.append(" opens it   ", style="dim")
    body.append(f"/show{number}", style="cyan")
    body.append(" shows it in its folder   ", style="dim")
    body.append("/undo", style="cyan")
    body.append(" puts everything back", style="dim")
    core.term.console.print()
    core.term.console.print(Panel(body, title="[bold green]Saved[/bold green]", title_align="left", border_style="green",
                        box=ui.status._panel_box(), padding=(0, 1), expand=False))


def _pick_result(arg: str) -> str | None:
    """The file /open or /show means: the only one, the numbered one, or the one whose name was typed."""
    files = [f for f in _LAST_RESULT if os.path.isfile(f)]
    if not files:
        core.term.console.print("[dim yellow]Eustace hasn't saved a file in this sitting yet.[/dim yellow]")
        return None
    a = arg.strip()
    if a.isdigit() and 1 <= int(a) <= len(files):
        return files[int(a) - 1]
    if a:
        named = [f for f in files if a.lower() in os.path.basename(f).lower()]
        if len(named) == 1:
            return named[0]
    elif len(files) == 1:
        return files[0]
    elif ui.view.SCREEN is not None:   # a list to pick from: a click on Files in the menu row needs no typing
        picked = ui.widgets._ask_menu("Which file?", [(str(n), security.paths._visible_controls(os.path.basename(f)))
                                                      for n, f in enumerate(files, 1)])
        return files[int(picked) - 1] if picked else None
    core.term.console.print("[dim yellow]Which one? Type the number:[/dim yellow]")
    for n, f in enumerate(files, 1):
        core.term.console.print(f"  [bold]{n}.[/bold] {escape(security.paths._visible_controls(os.path.basename(f)))}")
    return None


def _cmd_open(state: dict, arg: str) -> None:
    """/open [number or name]: opens a file Eustace just saved. Only document types, never a protected file."""
    target = _pick_result(arg)
    if target is None:
        return
    ext = os.path.splitext(target.rstrip(" ."))[1].lower()
    if ext not in toolset.desktop.ALLOWED_OPEN_EXTENSIONS or security.paths._is_sensitive_canon(target) or security.paths._has_link_component(target):
        core.term.console.print(f"[yellow]Eustace only opens documents, and {escape(security.paths._visible_controls(os.path.basename(target)))} "
                      "isn't one it can open. /show opens its folder instead.[/yellow]")
        return
    try:
        os.startfile(target)
        core.term.console.print(f"  [green]✓ Opened {escape(security.paths._visible_controls(os.path.basename(target)))}[/green]")
    except OSError as e:
        core.term.console.print(f"[yellow]Could not open it ({escape(str(e))}).[/yellow]")


def _cmd_show(state: dict, arg: str) -> None:
    """/show [number or name]: opens the folder holding a file Eustace just saved."""
    target = _pick_result(arg)
    if target is None:
        return
    folder = os.path.dirname(target)
    try:
        if not os.path.isdir(folder) or security.paths._has_link_component(folder):
            raise OSError("the folder is not available")
        os.startfile(folder)
        core.term.console.print(f"  [green]✓ Opened the folder {escape(security.paths._visible_controls(_friendly_folder(folder)))}[/green]")
    except OSError as e:
        core.term.console.print(f"[yellow]Could not open the folder ({escape(str(e))}).[/yellow]")


def prune_checkpoints(max_age_days: int = CHECKPOINT_MAX_AGE_DAYS, max_total_bytes: int = CHECKPOINT_MAX_TOTAL_BYTES) -> None:
    """Deletes turn checkpoints older than max_age_days, then the oldest ones until the rest fit in max_total_bytes."""
    base = _checkpoints_base()
    try:
        runs = [os.path.join(base, d) for d in os.listdir(base)]
    except OSError:
        return
    turns = []
    for run in runs:
        try:
            for name in os.listdir(run):
                path = os.path.join(run, name)
                size = sum(os.path.getsize(os.path.join(path, f)) for f in os.listdir(path))
                turns.append((os.path.getmtime(path), size, path))
        except OSError:
            continue
    cutoff = time.time() - max_age_days * 86400
    turns.sort()
    total = sum(t[1] for t in turns)
    for mtime, size, path in turns:
        if mtime < cutoff or total > max_total_bytes:
            shutil.rmtree(path, ignore_errors=True)
            total -= size
    for run in runs:
        try:
            if not os.listdir(run):
                os.rmdir(run)
        except OSError:
            pass
