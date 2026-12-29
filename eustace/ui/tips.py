"""Tips, /tips, /skills and /init."""

import json
import os
import re
import typing
from rich.markup import escape
from rich.padding import Padding
from rich.table import Table

import eustace.ui.skillify  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, security, toolset, ui

# =====================================================================
# TIPS: what Eustace can do that a new user would not guess
# =====================================================================
# One list feeds /tips and the single line Eustace may add under a reply. The harness chooses and prints the line,
# so the list is never sent to the model; only a tip that was shown is passed on, once, so that "yes, do that"
# means something. An entry's `words` are what in a request makes it worth a mention; its `uses` are the tools,
# skills ("/memo") and commands ("/todo") whose use shows the user already knows it; `skill` is the skill that
# has to be loaded for it to exist at all.
class Feature(typing.NamedTuple):
    key: str
    job: str
    what: str          # reads after "Eustace can also ..."
    example: str = ""  # something to type
    words: str = ""
    uses: tuple = ()
    skill: str = ""


_MAIL_WORDS = r"e-?mails?|inbox|outlook|msg"
FEATURES = (
    Feature("read_email", "Email and calendar", "read an email saved from Outlook",
            "Summarize the newest email about the quote", _MAIL_WORDS, ("read_file:.msg", "emails_to_pdf", "save_email")),
    Feature("email_pdf", "Email and calendar", "save emails as PDFs",
            "Turn the emails in this folder into PDFs", _MAIL_WORDS, ("emails_to_pdf", "print_email_to_pdf")),
    Feature("draft_email", "Email and calendar", "draft an email for you to send from Outlook",
            "Draft a reply to the email I copied: Tuesday works", _MAIL_WORDS, ("create_draft_email", "/draft-email")),
    Feature("mail_rules", "Email and calendar", "sort arriving mail with Outlook rules",
            "Make a rule that files travel receipts under Travel", _MAIL_WORDS, ("manage_outlook_rules", "manage_outlook_categories")),
    Feature("calendars", "Email and calendar", "check shared calendars, not only yours",
            "What's on the Plans calendar next week?", r"calendars?|meetings?|appointments?|schedules?", ("list_calendars",)),
    Feature("summarize", "Documents", "summarize documents and cite each point",
            "/summarize the PDFs in my Downloads folder", r"summar\w+|pdfs?", ("/summarize",), "summarize"),
    Feature("memo", "Documents", "write a memo or a one-page summary",
            "/memo request two more laptops", r"memos?|memorand(um|a)|talking papers?|background papers?|letters?",
            ("/memo",), "memo"),
    Feature("briefing", "Documents", "build a PowerPoint briefing from your notes",
            "/briefing from notes.docx, five slides", r"pptx?|powerpoint|slides?|decks?|briefings?|presentations?",
            ("/briefing", "write_pptx"), "briefing"),
    Feature("template", "Documents", "fill in a Word template, formatting kept",
            "Fill in a Word template", r"templates?|forms?", ("fill_docx_template",)),
    Feature("excel", "Documents", "change a spreadsheet or tracker in place",
            "Mark row 4 complete in status.xlsx", r"xlsx?|excel|spreadsheets?|workbooks?",
            ("update_excel", "insert_tracker_row", "update_tracker_row")),
    Feature("clipboard", "Documents", "work from whatever you just copied",
            "Tighten up the paragraph on my clipboard", r"copied|pasted?|clipboard", ("read_clipboard",)),
    Feature("project", "Projects", "keep a project folder and its tracker current",
            "/project-management catch up on Bldg 1220", r"projects?|trackers?",
            ("/project-management", "update_project"), "project-management"),
    Feature("project_status", "Projects", "say where a project stands and who owes what",
            "Who owes me what on Bldg 1220?", r"projects?|trackers?|suspenses?|milestones?", ("project_status",)),
    Feature("todo", "Projects", "keep your own to-do list",
            "/todo call the clinic", r"to-?do( list)?|remind me|action items?|don'?t (let me )?forget", ("/todo", "update_todo_list")),
    Feature("web", "Working with Eustace", "look something up on the web, with sources",
            "Look up the current per diem rate for Tokyo", r"look(ing)? (it |that |this )?up|websites?", ("web_search",)),
    Feature("resume", "Working with Eustace", "pick an earlier conversation back up",
            "/resume", r"last time|earlier (conversation|chat)|where (we|i) left off", ("/resume",)),
    Feature("undo", "Working with Eustace", "take back a request, and put back the files it changed", "/undo", uses=("/undo",)),
    Feature("fork", "Working with Eustace", "try another direction in a copy of the conversation", "/fork", uses=("/fork",)),
    Feature("steer", "Working with Eustace", "act on what you type while it works",
            "Type and press Enter while it works"),
    Feature("scratchpad", "Working with Eustace", "keep notes you can read along in the side panel",
            "/scratchpad", uses=("/scratchpad", "scratchpad")),
    Feature("preview", "Working with Eustace", "preview the workbook or deck it is working on",
            "/preview tracker.xlsx", uses=("/preview",)),
    Feature("chart", "Working with Eustace", "draw a chart of your numbers",
            "Chart the quote by line item", r"budgets?|costs?|totals?|percent(ages?)?|trends?|break ?downs?", ("chart",)),
    Feature("init", "Working with Eustace", "write down how this folder works, for every start",
            "/init", r"from now on|every time|always (use|do|write|name|put)|remember (that|this)", ("/init",)),
    Feature("skillify", "Working with Eustace", "keep how a task was done as a skill, for next time", "/skillify", uses=("/skillify",)),
    Feature("auto", "Working with Eustace", "stop asking before each change (auto mode)", "Shift+Tab, or /auto", uses=("/auto",)),
    Feature("at_file", "Working with Eustace", "find a file for you as you type its name", "@ and the first letters"),
    Feature("drop", "Working with Eustace", "work with a file you drag onto its window", "Drag a file here from File Explorer"),
    Feature("copy", "Working with Eustace", "copy its last reply to the clipboard", "/copy", uses=("/copy",)),
)
_FEATURE_WORDS = {f.key: re.compile(rf"(?<![A-Za-z0-9])(?:{f.words})(?![A-Za-z0-9])", re.IGNORECASE) for f in FEATURES if f.words}
MAX_TIP_REQUEST_CHARS = 400
TIPS_FILE = "tips.json"   # in the settings folder: {"used": [feature keys], "told": [feature keys]}
# used: features the user has used; told: features a tip was shown for; given: a tip was shown this run
_TIPS: dict = {"used": None, "told": None, "given": False}


def _tips_path() -> str:
    return os.path.join(core.env.EUSTACE_HOME, TIPS_FILE)


def _known_features() -> set:
    """The features no tip is owed for: used or already mentioned (tips.json, read once)."""
    if _TIPS["used"] is None:
        try:
            with open(_tips_path(), "r", encoding="utf-8") as f:
                saved = json.load(f)
            saved = saved if isinstance(saved, dict) else {}
        except (OSError, ValueError):
            saved = {}
        for kind in ("used", "told"):
            _TIPS[kind] = {k for k in saved.get(kind, []) if isinstance(k, str)} if isinstance(saved.get(kind), list) else set()
    return _TIPS["used"] | _TIPS["told"]


def _learn_features(keys, kind: str = "used") -> None:
    """Remembers that the user knows these features, so no tip is spent on them. A failed write only means a
    tip may be shown twice."""
    _known_features()
    new = set(keys) - _TIPS[kind]   # a feature that was mentioned and is used later still becomes a used one
    if not new:
        return
    _TIPS["used"] = None   # read the file again: another Eustace window may have added to it
    _known_features()
    _TIPS[kind] |= new
    try:
        core.config._write_json_atomic(_tips_path(), {"used": sorted(_TIPS["used"]), "told": sorted(_TIPS["told"])})
    except OSError:
        pass


def note_feature_use(name: str, args: dict | None = None) -> None:
    """Called for every tool that runs and every command or skill the user types."""
    names = {name}
    if name == "load_skill":
        names.add("/" + str((args or {}).get("name", "")).strip().lower())
    elif name == "read_file" and str((args or {}).get("path", "")).lower().endswith(".msg"):
        names.add("read_file:.msg")
    _learn_features(f.key for f in FEATURES if names & set(f.uses))


def tips_enabled() -> bool:
    """config.json "tips": false (or /tips off) stops the line under replies; /tips itself always works."""
    return core.config._read_config().get("tips", True) is not False


def _available_features() -> list[Feature]:
    return [f for f in FEATURES if not f.skill or f.skill in agent.skills.SKILLS]


def tip_for(request: str) -> Feature | None:
    """The one feature worth a mention after this request: the first one it touches that the user has neither
    used nor been told of. At most one per run of Eustace, and none for a request that is a command."""
    if _TIPS["given"] or not tips_enabled() or not request.strip() or request.lstrip().startswith("/"):
        return None
    known = _known_features()
    request = request[:MAX_TIP_REQUEST_CHARS]   # what was asked, not a document pasted under it
    return next((f for f in _available_features()
                 if f.key not in known and f.key in _FEATURE_WORDS and _FEATURE_WORDS[f.key].search(request)), None)


def _tip_line(feature: Feature) -> str:
    return f"Eustace can also {feature.what}. Try: {feature.example}"


def offer_tip(state: dict, request: str) -> bool:
    """After a finished reply: one dim line naming a feature the request touched, once per feature, ever.
    Returns whether one was shown."""
    feature = tip_for(request)
    if feature is None:
        return False
    first = not _TIPS["told"]
    _TIPS["given"] = True
    _learn_features([feature.key], "told")
    more = "\nA tip like this shows once, when it fits. /tips lists them all; /tips off stops them." if first else ""
    if not (ui.view.SCREEN is not None and ui.view.SCREEN.show_card("tip", {"text": _tip_line(feature)})):   # the window: one line, with a link that stops tips
        core.term.console.print(Padding(f"[dim]Tip: {escape(_tip_line(feature))}{more}[/dim]", (0, 2)))
    # The model did not write the tip, and "yes, do that" must still mean something to it
    told = f'Under your last reply the user was shown this tip: "{_tip_line(feature)}"'
    state["pending_note"] = (state.get("pending_note", "") + "\n" + told).strip()
    return True


def _cmd_tips(state: dict, arg: str) -> None:
    """/tips: what Eustace can do, by job, each with something to type. /tips off and /tips on switch the line
    Eustace adds under a reply."""
    word = arg.strip().lower()
    if word in ("off", "on"):
        core.config._update_config(tips=word == "on")
        core.term.console.print("  [dim]Eustace will mention a feature under a reply when it fits, once each.[/dim]" if word == "on" else
                      "  [dim]No more tips under replies.[/dim]" if _buttons() else
                      "  [dim]No more tips under replies. /tips still lists everything; /tips on brings them back.[/dim]")
        return
    if word:
        core.term.console.print("[dim yellow]Usage: /tips, /tips off, or /tips on[/dim yellow]")
        return
    features = _available_features()
    # Side by side when both columns fit on a row; in a narrow window the example goes under its feature
    wide = core.term.console.width >= max(len(f.what) for f in features) + max(len(f.example) for f in features) + 12
    table = Table(box=None, show_header=False, padding=(0, 2, 0, 2))
    job = None
    for feature in features:
        if feature.job != job:
            if job is not None:
                table.add_row("")
            job = feature.job
            table.add_row(f"[dim]{escape(job.upper())}[/dim]")
        what, example = "  " + escape(feature.what[0].upper() + feature.what[1:]), f"[cyan]{escape(feature.example)}[/cyan]"
        if wide:
            table.add_row(what, example)
        else:
            table.add_row(f"{what}\n      {example}")
    core.term.console.print(table)
    core.term.console.print()
    core.term.console.print(Padding("[dim]The right column is something you can type. /help lists every command and key.\n"
                          + ("Eustace mentions one of these under a reply when it fits, once each. /tips off stops that."
                             if tips_enabled() else "Tips under replies are off. /tips on brings them back.") + "[/dim]", (0, 2)))


def _cmd_skills(state: dict, arg: str) -> None:
    """Lists the skills as the folders hold them now (one added or corrected since the start is picked up, and
    the model's list with it), then the folders that did not load and why."""
    agent.skills._SKILL_SESSION_DENIED.clear()   # typing /skills is asking to look again, at the ones passed over too
    state["messages"][0]["content"] = agent.trim.build_system_prompt()
    if not agent.skills.SKILLS:
        core.term.console.print("[dim]No skills loaded. Put skill folders (each with a SKILL.md) in .agents/skills in your project, "
                      f"~/.agents/skills, or {escape(os.path.join(core.env.EUSTACE_HOME, 'skills'))}.[/dim]")
    else:
        table = Table(box=None, show_header=False, padding=(0, 2, 0, 2))
        for s in agent.skills.SKILLS.values():
            table.add_row(f"[cyan]/{escape(s['name'])}[/cyan]", escape(s["description"]), f"[dim]{escape(s['dir'])}[/dim]")
        core.term.console.print(table)
    for name, p in agent.skills.SKILL_PROBLEMS.items():
        core.term.console.print(f"  [yellow]Not loaded: {escape(security.paths._visible_controls(name))}[/yellow] [dim]{escape(security.paths._visible_controls(p['folder']))} "
                      f"{escape(p['why'])}. {escape(p['fix'])}[/dim]")


def _skill_run(name: str, instructions: str, request: str) -> str:
    """The user message for a shortcut: the instructions it stands for (they start with "[Skill "), then the
    request. _typed_request turns it back into what was typed."""
    ask = request or "(no further details; follow the skill)"
    return f"{instructions}\n\n[The user ran /{name}. Follow the skill above for this request.]\n\n{ask}"


def _ask_skill_details(skill: dict) -> str | None:
    """Asks for each detail a skill declares, in order, and returns them as the request ("Audience: the
    commander", one to a line). Enter takes a detail's default, or skips it when it has none and is not
    required. None when the user backs out of one that is required: the skill is then not run."""
    lines = []
    for p in skill["parameters"]:
        question = p["ask"] + (f" (Enter: {p['default']})" if p["default"] else "" if p["required"] else " (Enter skips)")
        if p["options"] and ui.view.SCREEN is not None:
            picked = ui.widgets._ask_menu(question, [(str(i), o) for i, o in enumerate(p["options"])] + [("other", "Something else (type it)")])
            answer = "" if picked is None else ui.widgets._ask_line("Your answer: ") if picked == "other" else p["options"][int(picked)]
        elif ui.view.SCREEN is not None:
            answer = ui.widgets._ask_line(question + " ")
        else:
            core.term.console.print(f"  [bold cyan]?[/bold cyan] {escape(question)}"
                          + (f" [dim]({escape(', '.join(p['options']))})[/dim]" if p["options"] else "") + " ", end="")
            answer = ui.view._typed()
        answer = toolset.plan._clean_line(answer, 500) or p["default"]
        if not answer and p["required"]:
            core.term.console.print(f"  [dim]/{escape(skill['name'])} was not started: it needs that answer.[/dim]")
            return None
        if answer:
            core.term.console.print(f"  [dim]{escape(p['ask'])}[/dim] {escape(security.paths._sanitize_for_display(answer))}")
            lines.append(f"{p['label']}: {answer}")
    return "\n".join(lines)


def _skill_invocation(name: str, request: str) -> str | None:
    """The user message for /<skill> [request]: the skill's instructions, then the request. A shortcut typed
    with nothing after it asks for the details the skill declares (its parameters), so the user fills in
    blanks instead of having to know what to write. With -p nobody is there to ask, and defaults stand."""
    loaded, _ = toolset.skilltool._skill_load(name)
    if not loaded.startswith("[Skill "):
        core.term.console.print(f"[bold red]{escape(loaded)}[/bold red]")
        return None
    skill = toolset.skilltool._find_skill(name)
    name = skill["name"]
    core.term.console.print(f"  [dim]Loaded skill {escape(name)}[/dim]")
    if not request and skill.get("parameters"):
        if core.env.HEADLESS:
            request = "\n".join(f"{p['label']}: {p['default']}" for p in skill["parameters"] if p["default"])
        else:
            request = _ask_skill_details(skill)
            if request is None:
                return None
    return _skill_run(name, loaded, request)


INIT_INSTRUCTIONS = (
    "[Skill 'init', built into Eustace.]\n\n"
    "# Write this folder's instruction file\n\n"
    "Eustace reads the file `{target}` every time it starts in this folder, before the first request. Write it so "
    "that it holds what a new teammate would have to be told once about working here. {existing}\n\n"
    "1. Look at the folder with `list_directory` and `search_files`, then read the few files that say the most "
    "about the work (a project record, a tracker, a template, a recent document). Do not read everything.\n"
    "2. If something that changes the file cannot be seen from the folder (who the work is for, a house style), "
    "ask with `ask_user`, at most two questions.\n"
    "3. Write at most 40 lines of plain Markdown under short headings: what this folder is for; where things "
    "are (the files and subfolders that matter, and any templates); the conventions the files follow (how they "
    "are named, date formats, how documents are laid out); how the user wants the work done; what to leave "
    "alone. Write only what you saw in the files or the user told you. Never invent names, people, dates or "
    "rules, and put no passwords or keys in it.\n"
    "4. Save it to `{target}` with `write_file`. The user is shown the file and asked before it is saved.\n"
    "5. Then say in two sentences what the file covers, and that they can change it by hand at any time."
)


def _cmd_init(state: dict, arg: str) -> str:
    """/init: has the model look over the working folder and write its instruction file (AGENT.md, or the
    AGENTS.md that is already there). The request it returns is sent like any other."""
    cwd = os.getcwd()
    found = [os.path.join(cwd, name) for name in reversed(security.permissions.AGENT_MD_NAMES) if os.path.isfile(os.path.join(cwd, name))]
    target = found[0] if found else os.path.join(cwd, security.permissions.AGENT_MD_NAMES[-1])
    existing = ("It is there already: read it first, keep what is still true, and improve it." if found
                else "It does not exist yet.")
    return _skill_run("init", INIT_INSTRUCTIONS.format(target=target, existing=existing), arg)


def _reload_instructions(state: dict) -> None:
    """After a request that changed one of the working folder's instruction files: they are read again now, so
    the change applies to this conversation too. A changed file is shown and asked about, as it is at a start."""
    names = {name.lower() for name in security.permissions.AGENT_MD_NAMES}
    if not core.env.HEADLESS and any(os.path.basename(path).lower() in names for path, _ in security.checkpoints._ACTIVITY["changed"]):
        state["messages"][0]["content"] = agent.trim.build_system_prompt()


# The one list of slash commands: the main loop dispatches from it and the input box's "/" menu shows it.
# A command that returns text has made a request of the model: the main loop sends it like one that was typed.
COMMANDS: dict[str, tuple[str, typing.Callable[[dict, str], str | None]]] = {
    "/help": ("Show commands and keys", ui.commands._cmd_help),
    "/tips": ("What Eustace can do, with an example of each: /tips [off|on]", _cmd_tips),
    "/status": ("Model, folder, session and token estimate", ui.commands._cmd_status),
    "/cd": ("Work in another folder: /cd [folder], ~ for your own, - for the one before", ui.commands._cmd_cd),
    "/project": ("Your projects: /project [number or name] works in one, /project help has the rest", ui.commands._cmd_project),
    "/projects": ("All your projects, one row each: status, what to look at, next date", ui.commands._cmd_projects),
    "/today": ("What is overdue, due or waiting across your projects", ui.commands._cmd_today),
    "/remember": ("Keep a short note for next time: /remember [me:] <a line>", ui.commands._cmd_remember),
    "/notes": ("What Eustace remembers of this project and of you: /notes [remove <number>]", ui.commands._cmd_notes),
    "/file": ("This project's unfiled files: /file [number | all | ignore <number>]", ui.commands._cmd_file),
    "/drafts": ("The drafts waiting in Outlook: /drafts [number] opens one there", ui.commands._cmd_drafts),
    "/mail": ("File project email into its folder now: /mail [yes N | no N | off | on]", ui.commands._cmd_mail),
    "/inbox": ("Your newest emails, to file one by hand: /inbox [number task|pdf|save]", ui.commands._cmd_inbox),
    "/connections": ("How your projects' facts connect: /connections [read | number]", ui.commands._cmd_connections),
    "/people": ("The people your projects involve: /people [project | review | number | name]", ui.commands._cmd_people),
    "/new": ("Start a new conversation on a clean screen (this one stays saved)", ui.commands._cmd_new),
    "/save": ("Save this conversation under a name: /save [name]", ui.commands._cmd_save),
    "/resume": ("Go back to an earlier conversation: pick from the list, or /resume [name or number]", ui.commands._cmd_resume),
    "/sessions": ("The same list of earlier conversations", ui.commands._cmd_sessions),
    "/forget": ("Delete a conversation from this PC for good: /forget [this | name or number]", ui.commands._cmd_forget),
    "/compact": ("Summarize the conversation to free up context", ui.commands._cmd_compact),
    "/cost": ("What this session has used, the credits left today, and what takes up room", ui.commands._cmd_cost),
    "/model": ("Choose the model: /model [id]", ui.commands._cmd_model),
    "/auto": ("Switch auto mode (also Shift+Tab): /auto [on|off]", ui.commands._cmd_auto),
    "/undo": ("Take back your last request, and the files it changed: /undo [number | list]", ui.commands._cmd_undo),
    "/fork": ("Carry on in a copy of this conversation; /resume goes back to this point", ui.commands._cmd_fork),
    "/tasks": ("Show the current plan's checklist", ui.commands._cmd_tasks),
    "/todo": ("Your own to-do list: /todo [what to do], /todo done 2, /todo remove 2, /todo help", ui.commands._cmd_todo),
    "/scratchpad": ("Eustace's notes on the work in hand: /scratchpad [hide|show|clear]", ui.commands._cmd_scratchpad),
    "/preview": ("The file Eustace is working on, beside the chat: /preview [file|next|N|open|off]", ui.commands._cmd_preview),
    "/key": ("Check whether the API key works right now", ui.commands._cmd_key),
    "/open": ("Open a file Eustace just saved: /open [number]", security.checkpoints._cmd_open),
    "/show": ("Show a file Eustace just saved in its folder: /show [number]", security.checkpoints._cmd_show),
    "/copy": ("Copy the last reply to the clipboard: /copy [all]", ui.commands._cmd_copy),
    "/permissions": ("What Eustace asks about: /permissions [remove N | projects on|off | replay]", ui.commands._cmd_permissions),
    "/skills": ("List the skills loaded for this folder", _cmd_skills),
    "/skillify": ("Keep how this conversation's work was done as a skill: /skillify [what it is for]", ui.skillify._cmd_skillify),
    "/init": ("Have Eustace look over this folder and write its instruction file (AGENT.md)", _cmd_init),
    "/animation": ("Play the cat's animation of a start again: /animation [off|on]", ui.commands._cmd_animation),
    "/update": ("Install the newest release of Eustace: /update [later|off|on]", ui.commands._cmd_update),
    "/exit": ("Quit Eustace", ui.commands._cmd_exit),
}
# Every command starts with a slash. A bare word ("exit", "clear") is always a message for Eustace.
_COMMAND_ALIASES = {"/quit": "/exit", "/clear": "/new", "/cls": "/new"}


# The row of words under the top row of the full-screen view: each is a command, run by a click, so nobody has to
# know that the commands exist. (long name, short name for a narrow window, what a click sends)
MENU = (("New conversation", "New", "/new"), ("Earlier conversations", "Earlier", "/resume"), ("Undo", "Undo", "/undo list"),
        ("Files", "Files", "/open"), ("What Eustace can do", "Tips", "/tips"), ("Help", "Help", "/help"))

# Requests to start from, shown under an empty conversation for a click to put in the box: (the feature it shows,
# what goes in the box). One that ends in a space is finished by the user. A request whose feature the user has
# used is not offered again, so the list empties as Eustace becomes familiar.
STARTERS = (("summarize", "Summarize the documents in this folder"),
            ("calendars", "What's on my calendar this week?"),
            ("draft_email", "Draft an email to "),
            ("excel", "Update the tracker in this folder: "),
            ("clipboard", "Tighten up the text I just copied"),
            ("briefing", "Make a five-slide briefing from "),
            ("project_status", "Where does this project stand, and who owes what?"),
            ("web", "Look up "))
MAX_STARTERS = 4


def starters() -> list[str]:
    """The requests to offer under an empty conversation: the first few whose feature the user has not used yet.
    None with the tips switched off (/tips off)."""
    if not tips_enabled():
        return []
    _known_features()
    return [request for key, request in STARTERS if key not in _TIPS["used"]][:MAX_STARTERS]


AI_NOTICE = "Eustace is an AI. AI can make mistakes. Double check any important information."
START_POINTERS = "[cyan]/tips[/cyan] [dim]shows what Eustace can do ·[/dim] [cyan]/help[/cyan] [dim]lists commands and keys[/dim]"


def _buttons() -> bool:
    """Whether the view has buttons for what the other views type a command for (Eustace's own window)."""
    return bool(getattr(ui.view.SCREEN, "cards", False))


def start_pointers() -> str:
    """Where to look next, under the greeting: the commands in a view that is typed into, the buttons in the window."""
    return "[dim]Help, under More, shows what Eustace can do[/dim]" if _buttons() else START_POINTERS


def _print_opening() -> None:
    """What an empty conversation shows: the start screen, or the plain prompt's few lines."""
    ui.startscreen._print_where_things_stand() if ui.view.SCREEN is None else ui.startscreen._print_start_screen()


def _last_conversation_line() -> str:
    """The newest saved conversation, by what was first asked, and how to get back to it ('' when there is none)."""
    sessions = agent.sessions.resumable_sessions()
    if not sessions:
        return ""
    if _buttons():
        return (f"[dim]Last conversation:[/dim] {escape(ui.startscreen._session_title(sessions[0]))} "
                f"[dim]({escape(ui.startscreen._session_when(sessions[0]))}). Earlier conversations, above, picks it up.[/dim]")
    # the command first: a narrow window cuts the row short at its end
    return (f"[cyan]/resume[/cyan] [dim]goes back to[/dim] {escape(ui.startscreen._session_title(sessions[0]))} "
            f"[dim]({escape(ui.startscreen._session_when(sessions[0]))})[/dim]")
