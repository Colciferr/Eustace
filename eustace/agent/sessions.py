"""Saved conversations (/save, /resume, /sessions, /new, autosave)."""

from datetime import datetime, timedelta
import json
import os
import re
import time
from rich import box
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

import eustace.agent.compact  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, security, service, toolset, ui

# =====================================================================
# PERSISTENT SESSIONS (/save, /resume, /sessions, /new, autosave)
# =====================================================================

SESSIONS_DIR = os.path.join(core.env.EUSTACE_HOME, "sessions")
MAX_AUTOSAVES = 30
# Each conversation autosaves to its own file, so starting a new one never overwrites the one before it.
# AUTOSAVE_NAME is the file of the conversation that is open now: /new moves to a fresh name, /resume takes up the
# name of the conversation it brings back, and a summarized conversation carries on under a new name beside the
# full one. RUN_NAME never changes while Eustace runs; /undo's checkpoints are filed under it.
AUTOSAVE_NAME = RUN_NAME = datetime.now().strftime("auto_%Y%m%d_%H%M%S")
_AUTOSAVE_FILE = r"auto_\d{8}_\d{6}"
# A request answered with -p is saved under a name of its own kind, so that a task that runs every morning never
# pushes the conversations held in the window out of the MAX_AUTOSAVES that are kept.
_HEADLESS_FILE = r"run_\d{8}_\d{6}"
MAX_HEADLESS_SAVES = 10
# What a conversation keeps when it moves to another file or comes back from one: its title (the first thing asked,
# which a summary no longer contains) and the file that holds its unsummarized version. It applies only while
# AUTOSAVE_NAME is still the name it was recorded for. "written" is when this window last saw that file change
# (None: it has no file yet), which is how a save notices that another Eustace window has saved to it since.
_CARRIED = {"name": AUTOSAVE_NAME, "title": "", "continues": "", "written": None}

FORK_SUFFIX = " (fork)"   # ends the title of a conversation that /fork split off
COMPACTED_MARK = "[Context compacted]"
COMPACTED_REPLY = "Understood. I have the summary and will continue from here."
CARRY_ON_MARK = "Carry on with this request."
_SKILL_RAN = re.compile(r"\n\n\[The user ran /(\S+)\. Follow the skill above for this request\.\]\n\n")


def _typed_request(message: dict) -> str:
    """What the user typed for a user message, without what Eustace wrapped around it: a note put in front, or a
    skill's instructions (shown as the /shortcut that loaded them). "" for a message Eustace wrote itself (the
    summary of a compacted conversation and the line that carries a request on after one)."""
    text = ui.commands._message_text(message)
    if text.startswith((COMPACTED_MARK, CARRY_ON_MARK)):
        return ""
    text = re.sub(r"\A\[Note from Eustace:.*?\]\n\n", "", text, flags=re.S)
    ran = list(_SKILL_RAN.finditer(text)) if text.startswith("[Skill ") else []
    if ran:   # the last match: nothing in the skill's own text can end the wrapper early
        ask = text[ran[-1].end():]
        text = f"/{ran[-1].group(1)}" + ("" if ask.startswith("(no further details") else f" {ask}")
    return text


def _first_asked(messages: list[dict]) -> str:
    """The first line of the first thing the user typed in messages, as a title; "" when nothing was."""
    for m in messages:
        if m.get("role") == "user":
            first = next((line for line in _typed_request(m).splitlines() if line.strip()), "")
            if first:
                return toolset.plan._clean_line(first, 70)
    return ""


def _conversation_title(messages: list[dict]) -> str:
    """The open conversation named by the first thing asked in it, which after a summary only its record has."""
    if _CARRIED["title"] and _CARRIED["name"] == AUTOSAVE_NAME:
        return _CARRIED["title"]
    return _first_asked(messages)


def _carried_continues() -> str:
    """The file that holds the open conversation's unsummarized version; "" when it was never summarized."""
    return _CARRIED["continues"] if _CARRIED["name"] == AUTOSAVE_NAME else ""


def _fresh_autosave_name() -> str:
    """An autosave name no conversation has yet: the time now, or the first free second after it."""
    when = datetime.now()
    while True:
        name = when.strftime("auto_%Y%m%d_%H%M%S")
        if name not in (AUTOSAVE_NAME, RUN_NAME) and not os.path.exists(os.path.join(SESSIONS_DIR, f"{name}.json")):
            return name
        when += timedelta(seconds=1)


def start_conversation_file(name: str = "", title: str = "", continues: str = "") -> None:
    """Points the autosave at another file: name (a conversation being resumed) or a fresh one. The conversation
    saved under the old name stays as it is."""
    global AUTOSAVE_NAME
    AUTOSAVE_NAME = name or _fresh_autosave_name()
    _CARRIED.update(name=AUTOSAVE_NAME, title=title, continues=continues,
                    written=_modified(os.path.join(SESSIONS_DIR, f"{AUTOSAVE_NAME}.json")))


def _modified(path: str) -> float | None:
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def _sanitize_session_name(name: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "_", name.strip()).strip("_")
    return clean or datetime.now().strftime("session_%Y%m%d_%H%M%S")


def save_session(messages: list[dict], name: str = "", quiet: bool = False) -> str:
    """Saves non-system conversation messages to ~/.eustace/sessions/<name>.json (default: this conversation's autosave)."""
    non_sys = [m for m in messages if m.get("role") != "system"]
    if not non_sys:
        if not quiet:
            core.term.console.print("[dim yellow]Nothing to save yet (conversation is empty).[/dim yellow]")
        return ""

    slug = _sanitize_session_name(name or AUTOSAVE_NAME)
    path = os.path.join(SESSIONS_DIR, f"{slug}.json")
    autosave = slug == AUTOSAVE_NAME == _CARRIED["name"]
    if autosave and _modified(path) not in (None, _CARRIED["written"]):
        # Another Eustace window resumed this conversation and has saved it since. Its copy keeps the file;
        # this window's carries on in a file of its own, so neither overwrites the other.
        start_conversation_file(title=_conversation_title(non_sys), continues=_carried_continues())
        slug = AUTOSAVE_NAME
        path = os.path.join(SESSIONS_DIR, f"{slug}.json")

    payload = {
        "name": slug,
        "title": _conversation_title(non_sys),
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "backend": core.backend.BACKEND_NAME,
        "cwd": os.getcwd(),
        "project": agent.projects.project_of(os.getcwd()),   # the project folder it is held in ("" for none)
        "turn_count": sum(1 for m in non_sys if m.get("role") == "user" and _typed_request(m)),
        "messages": non_sys,
    }
    if autosave and _CARRIED["continues"]:
        payload["continues"] = _CARRIED["continues"]
    core.config._write_json_atomic(path, payload)
    if autosave:
        _CARRIED["written"] = _modified(path)
    if slug == AUTOSAVE_NAME:
        _prune_autosaves()

    if not quiet:
        core.term.console.print(f"[dim cyan]✓ Session saved as '[bold]{escape(slug)}[/bold]' ({escape(path)})[/dim cyan]")
    return path


DEFAULT_KEEP_DAYS = 14


def get_keep_days() -> int:
    """How many days an autosaved conversation is kept after it was last used: config.json "keep_days", 14 when
    it is not set or not a whole number from 0 up. 0 keeps them whatever their age."""
    value = core.config._read_config().get("keep_days")
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else DEFAULT_KEEP_DAYS


def _prune_autosaves() -> None:
    """Keeps the MAX_AUTOSAVES autosaved conversations used most recently and the MAX_HEADLESS_SAVES newest runs
    with -p, and of those only the ones used in the last get_keep_days() days (and always the open one). What a
    conversation read stays on this PC only as long as the conversation does: the tool results kept beside it
    go with it. Sessions saved by name (/save) are the user's own and are never pruned; /forget deletes one."""
    def used(fname: str) -> tuple[float, str]:
        try:
            return os.path.getmtime(os.path.join(SESSIONS_DIR, fname)), fname
        except OSError:
            return 0.0, fname

    days = get_keep_days()
    oldest = time.time() - days * 86400 if days else 0.0
    try:
        for pattern, most in ((_AUTOSAVE_FILE, MAX_AUTOSAVES), (_HEADLESS_FILE, MAX_HEADLESS_SAVES)):
            saved = sorted((f for f in os.listdir(SESSIONS_DIR) if re.fullmatch(pattern + r"\.json", f)), key=used)
            keep = {f[:-len(".json")] for f in saved[-most:] if used(f)[0] >= oldest} | {AUTOSAVE_NAME}
            for f in os.listdir(SESSIONS_DIR):   # the cleared tool results kept beside each one go with it
                m = re.fullmatch(rf"({pattern})(\.results\.jsonl|\.json)", f)
                if m and m.group(1) not in keep:
                    os.remove(os.path.join(SESSIONS_DIR, f))
    except OSError:
        pass


def _session_messages(data) -> list[dict]:
    """The messages of a saved session file's contents; [] when it does not hold a conversation Eustace could
    carry on (not one it wrote: a message or a tool call in it has the wrong shape)."""
    messages = data.get("messages") if isinstance(data, dict) else None
    if not isinstance(messages, list):
        return []
    for m in messages:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant", "tool"):
            return []
        calls = m.get("tool_calls") or []
        if not isinstance(calls, list) or not all(
                isinstance(c, dict) and isinstance(c.get("function"), dict) and isinstance(c["function"].get("name"), str)
                for c in calls):
            return []
    return messages


def _session_project(data: dict, placed: dict) -> str:
    """The folder of the project a saved conversation belongs to, or "": the one it was saved with, and for a
    conversation saved before projects were recorded, the project its folder is in today. `placed` remembers
    the answer for a folder while one list is made."""
    if isinstance(data.get("project"), str):
        return data["project"]
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else ""
    if cwd not in placed:
        placed[cwd] = agent.projects.project_of(cwd) if cwd and os.path.isdir(cwd) else ""
    return placed[cwd]


def list_saved_sessions() -> list[dict]:
    """Returns metadata for all saved sessions in ~/.eustace/sessions/, most recently used first. A file that
    cannot be read, or holds no conversation, is left out."""
    if not os.path.exists(SESSIONS_DIR):
        return []
    items, placed = [], {}
    for fname in os.listdir(SESSIONS_DIR):
        if not fname.endswith(".json"):
            continue
        fpath = os.path.join(SESSIONS_DIR, fname)
        try:
            with open(fpath, "r", encoding="utf-8") as f:
                data = json.load(f)
            messages = _session_messages(data)
            if not messages:
                continue
            asked = [t for t in (_typed_request(m) for m in messages if m["role"] == "user") if t.strip()]
            said = next((ui.commands._message_text(m) for m in reversed(messages)
                         if m["role"] == "assistant" and ui.commands._message_text(m).strip() and ui.commands._message_text(m) != COMPACTED_REPLY), "")
            items.append({
                "name": fname[:-len(".json")],   # the file's own name: what a resumed conversation saves back to
                "title": (data.get("title") if isinstance(data.get("title"), str) else "") or _first_asked(messages),
                "updated_at": str(data.get("updated_at", "")),
                "turn_count": len(asked),
                "cwd": data.get("cwd") if isinstance(data.get("cwd"), str) else "",
                "project": _session_project(data, placed),
                "continues": data.get("continues") if isinstance(data.get("continues"), str) else "",
                "last_request": toolset.plan._clean_line(asked[-1], 300) if asked else "",
                "last_reply": toolset.plan._clean_line(said[:2000], 300),
                "mtime": os.path.getmtime(fpath),
                "path": fpath,
            })
        except Exception:
            continue
    items.sort(key=lambda x: (x["mtime"], x["name"]), reverse=True)
    summarized = {item["continues"] for item in items}
    for item in items:
        item["summarized_later"] = item["name"] in summarized   # the full version of one that carried on as a summary
    return items


def resumable_sessions() -> list[dict]:
    """The saved conversations other than the one that is open, most recently used first. /resume's numbers count
    down this list, so a number means the same conversation before and after the open one is first saved."""
    return [s for s in list_saved_sessions() if s["name"] != AUTOSAVE_NAME]


def find_session(target: str = "") -> dict | None:
    """The saved session with this name or 1-based number (default: the most recently used one that is not open).
    Says why when there is none."""
    sessions = resumable_sessions()
    t = target.strip()
    if not sessions:
        core.term.console.print("[dim yellow]No earlier conversation to pick up.[/dim yellow]" if list_saved_sessions()
                      else "[dim yellow]No saved conversations yet.[/dim yellow]")
        return None
    if not t:
        return sessions[0]
    slug = _sanitize_session_name(t).lower()
    chosen = next((s for s in sessions if s["name"].lower() == slug), None)   # a session named "2" beats number 2
    if chosen is None and t.isdigit() and 1 <= int(t) <= len(sessions):
        chosen = sessions[int(t) - 1]
    if chosen is None:
        core.term.console.print(f"[bold red]Conversation '{escape(security.paths._visible_controls(t))}' not found.[/bold red] Use [cyan]/resume[/cyan] to list the saved ones.")
    return chosen


def load_session(target: "str | dict" = "") -> list[dict] | None:
    """The conversation of a saved session (a find_session result, or what find_session takes), with the fresh
    system prompt in front. None, with the reason said, when there is nothing to load."""
    item = target if isinstance(target, dict) else find_session(target)
    if item is None:
        return None
    try:
        with open(item["path"], "r", encoding="utf-8") as f:
            messages = _session_messages(json.load(f))
    except (OSError, ValueError):
        messages = []
    if not messages:
        core.term.console.print(f"[bold red]The saved conversation '{escape(item['name'])}' could not be read.[/bold red]")
        return None
    return [{"role": "system", "content": agent.trim.build_system_prompt()}] + messages


def select_model_interactive(arg: str = "") -> str:
    """Interactive /model selector that updates global MODEL and saves to <EUSTACE_HOME>/config.json."""
    choice = arg.strip()

    models = core.backend.builtin_models()
    known = {m[0] for m in models}
    models += [m for m in service.keystatus._live_models() if m[0] not in known]  # whatever the service lists beyond the built-in ones

    if not choice and not models:   # a service other than GenAI.mil that gave no list: there is nothing to choose from
        core.term.console.print(f"  [yellow]{escape(core.backend.BACKEND_NAME)} did not give its list of models. Type /model and the model's name.[/yellow]")
        return core.models.MODEL

    # "/model" without a name: a list to choose from with the arrow keys, starting on the model in use
    if not choice and ui.commands._can_pick():
        options = []
        for m_id, desc in models:
            mode = "Chat only" if core.models.is_chat_only(m_id) else "Tools"
            cost = f"  ·  {service.keystatus.weights_label(m_id)}" if service.keystatus.weights_label(m_id) else ""
            options.append((m_id, f"{m_id}{' (active)' if m_id == core.models.MODEL else ''}  ·  {mode}{cost}  ·  {toolset.plan._clean_line(desc, 60)}"))
        current = next((i for i, (m_id, _) in enumerate(models) if m_id == core.models.MODEL), 0)
        choice = ui.widgets._ask_menu(f"Choose the model ({core.backend.BACKEND_NAME})", options, index=current) or ""
        if not choice:
            core.term.console.print(f"  [dim]Still using {escape(core.models.MODEL)}.[/dim]")
            return core.models.MODEL

    # Without the input box (a plain prompt): a table and a typed number or name
    if not choice:
        tbl = Table(box=box.SIMPLE_HEAVY, show_header=True, header_style="bold cyan")
        tbl.add_column("#", style="bold yellow", width=3)
        tbl.add_column("Model ID", style="bold white")
        tbl.add_column("Mode", style="green")
        if any(service.keystatus.weights_label(m_id) for m_id, _ in models):
            tbl.add_column("Credits per token", style="yellow")
        tbl.add_column("Description", style="dim")

        for idx, (m_id, desc) in enumerate(models, start=1):
            active = " (active)" if m_id == core.models.MODEL else ""
            mode = "Chat only" if core.models.is_chat_only(m_id) else "Tools"
            style = "bold cyan" if m_id == core.models.MODEL else None
            cost = [service.keystatus.weights_label(m_id)] if len(tbl.columns) == 5 else []
            tbl.add_row(str(idx), f"{escape(m_id)}{active}", mode, *cost, desc, style=style)

        title = f"[bold cyan]Select AI Model ({escape(core.backend.BACKEND_NAME)})[/bold cyan]"
        core.term.console.print(Panel(tbl, title=title, border_style="cyan", box=ui.status._panel_box()))
        core.term.console.print("[bold cyan]Enter model # or name (or press Enter to keep current):[/bold cyan] ", end="")
        choice = ui.view._typed().strip()
        if not choice:
            return core.models.MODEL

    def _switch(new_id: str, note: str = "") -> str:
        pass  # (its names live in other modules now)
        wanted, new_id = new_id, core.models.tool_enabled_model(new_id, [m[0] for m in models])
        if new_id != wanted:
            note = ""   # the chat-only name was typed; its tool-enabled twin is a model Eustace knows
            core.term.console.print(f"  [dim]{escape(wanted)} is chat only; using its tool-enabled version.[/dim]")
        core.models.MODEL = new_id
        core.config._update_config(model=core.models.MODEL)
        if core.models.is_chat_only(core.models.MODEL):
            core.term.console.print(f"  [bold yellow]{escape(core.models.chat_only_warning(core.models.MODEL))}[/bold yellow]")
        label = "✓ Switched to custom model ID:" if note == "custom" else "✓ Switched model to:"
        core.term.console.print(f"  [bold {'yellow' if note == 'custom' else 'green'}]{label}[/bold {'yellow' if note == 'custom' else 'green'}] [bold cyan]{escape(core.models.MODEL)}[/bold cyan]")
        return core.models.MODEL

    # If they selected a number
    if choice.isdigit():
        idx = int(choice) - 1
        if 0 <= idx < len(models):
            return _switch(models[idx][0])
        core.term.console.print("[bold red]Invalid model number.[/bold red]")
        return core.models.MODEL

    # If they typed the exact name
    for m_id, _ in models:
        if choice.lower() == m_id.lower():
            return _switch(m_id)

    # Suffix matcher: "argon" -> "gemini-4-argon-withtools" (prod requires a tool-enabled model)
    for m_id, _ in models:
        if choice.lower() in m_id.lower() and (core.env.DEV_MODE or m_id.endswith("-withtools")):
            return _switch(m_id)

    # Fallback to whatever string they typed
    return _switch(choice, note="custom")
