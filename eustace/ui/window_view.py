"""The view in a window of its own: a page in Microsoft Edge, served from this PC to this PC. Shown when
config.json says "view": "window" or Eustace is started with --edge. This module is loaded only then
(eustace/ui/view.py, _view_class); the rest of Eustace reaches the view through eustace/ui/view.py.

How it is put together:
  - a small web server from the standard library listens on 127.0.0.1 only, on a port the system picks. Every
    address it answers starts with a key made for this run, and it answers only requests whose Host (and Origin,
    when one is sent) is its own, so another page open in a browser cannot read or steer it;
  - Edge is started with --app=<that address>: one window with no tabs and no address bar. Nothing is installed
    and nothing leaves the PC: the page loads no file from anywhere else, and its content policy forbids it to;
  - the page is a drawing of what this module holds (_Hub.state). Whatever changes is sent to the page as it
    happens, over one long answer (server-sent events); a page that connects, or connects again, first gets the
    whole of it. What the person does comes back as short POSTs.

The session runs on one worker thread, exactly as under the view in the terminal. The server's threads never run any of
it: they change the hub's state, or hand an answer to the worker that is waiting for one.

Text from the conversation reaches the page as HTML made here: everything is escaped, and a reply's Markdown is
turned into HTML with raw HTML switched off, so nothing a document or the model writes can become a script.

Beside the conversation the page has a side column, as the view in the terminal has: the preview pane (the
workbook, deck or document Eustace is working on: eustace/ui/preview.py reads the file and says what changed, and
the page draws it as a table, a slide or paragraphs) over the side panel (the plan, Eustace's notes, the files of
the request, the user's own list). Both reach the page as plain data and are put in as text, never as HTML."""

import base64
import collections
import html
import http.server
import importlib
import io
import json
import math
import os
import queue
import re
import secrets
import shutil
import socketserver
import subprocess
import sys
import threading
import time
from markdown_it import MarkdownIt
from rich.color import ColorType
from rich.console import ConsoleDimensions
from rich.markdown import Markdown
from rich.padding import Padding
from rich.text import Text

from eustace import agent, core, install, security, service, toolset, ui

importlib.import_module("eustace.ui.logo")   # the cat's pictures, from here on ui.logo: wanted only where there is a window

WINDOW_SIZE = "1280,860"      # wide enough for the preview pane beside a conversation that still reads well
POST_LIMIT = 256 * 1024          # bytes of one message from the page
SENT_LIMIT = 100_000             # characters of one typed message
HANDOFF_SECONDS = 6.0            # how long the update screen may take to come to Eustace's page before a window is opened
CONNECT_SECONDS = 20.0           # how long the window may take to show before Eustace gives up on it
GONE_SECONDS = 6.0               # a page gone this long was closed, not reloaded
BYE_SECONDS = 1.5                # the same, once the page has said it is going
PREVIEW_SECONDS = 0.1            # a reply being streamed is sent again at most this often
DEFAULT_COLUMNS = 96             # how wide prints are made until the page has said how wide it is
REDRAW_SECONDS = 0.2             # a width that changes (the preview opens, the window is dragged) settles before prints are drawn again
COLUMN_RANGE = (40, 160)
SIDE_MIN_PIXELS = 840           # how wide the window must be for the side column, in the page's own pixels
ROW_PIXELS = 22                  # about the height of a row of the side panel
PREVIEW_POLL_SECONDS = 1.0       # how often the file in the preview is looked at for changes
TODO_ROWS_KEPT = 6               # rows the user's list always has under Eustace's notes
SIDE_FILES = 8                   # the newest files of the request the side panel names, of those read and of those changed
DONE_MARK = "✓"                  # a line that starts with this, under an action, is that action's result
SUMMARY_MARK = "▸"               # the line that closes a request (eustace/agent/loop.py, _turn_summary)
KEY_LIMIT = 4096                 # characters of a new API key from the box in Settings (core.key keeps the real limit)
THEN_MOST = 8                    # commands one button may ask for after its first (a form's fields, saved one by one)
DID_CHARS = 260                  # of what a button's command said, for the note on its screen
CARD_DETAIL_CHARS = 60_000       # of an approval card's details
TOOL_MARK = "●"                  # a detail line that starts with this names an action (eustace/agent/loop.py prints it)
_SINK = dict(force_terminal=True, color_system="truecolor", legacy_windows=False, highlight=False)


NoWindow = ui.view.NoWindow


# ---- finding and starting Edge ----------------------------------------------------------------------

def find_edge() -> str | None:
    """The path of msedge.exe (on a PC that is not Windows, of a Chromium browser, for working on Eustace)."""
    if sys.platform == "win32":
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe") as key:
                    path = winreg.QueryValueEx(key, None)[0]
                if path and os.path.isfile(path):
                    return path
            except OSError:
                pass
        for root in ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData"):
            path = os.path.join(os.environ.get(root, ""), "Microsoft", "Edge", "Application", "msedge.exe")
            if os.environ.get(root) and os.path.isfile(path):
                return path
        return None
    for name in ("microsoft-edge", "microsoft-edge-stable", "google-chrome", "chromium", "chromium-browser"):
        path = shutil.which(name)
        if path:
            return path
    return None


SMALL_SCREEN = (1440, 900)    # a screen no larger than this, either way, gets the window maximized
LARGEST_WINDOW = (1600, 1040)


def screen_size() -> tuple[int, int] | None:
    """The main screen's width and height as Windows tells a program (scaled by the display setting unless the
    program asked for real pixels); None anywhere else, or when Windows does not say."""
    try:
        import ctypes
        user = ctypes.windll.user32
        size = int(user.GetSystemMetrics(0)), int(user.GetSystemMetrics(1))
        return size if min(size) > 0 else None
    except Exception:
        return None


def window_arguments(screen: tuple[int, int] | None) -> list[str]:
    """How Edge is told to size the window: maximized on a small screen (a laptop, or a display scaled up), most
    of a large one, and the fixed size when the screen is not known."""
    if not screen:
        return [f"--window-size={WINDOW_SIZE}"]
    if screen[0] <= SMALL_SCREEN[0] or screen[1] <= SMALL_SCREEN[1]:
        return ["--start-maximized"]
    return [f"--window-size={min(int(screen[0] * 0.85), LARGEST_WINDOW[0])},{min(int(screen[1] * 0.88), LARGEST_WINDOW[1])}"]


def open_window(url: str) -> None:
    """Edge with one page and no tabs or address bar. When Edge is already running this hands the page to it
    and returns at once, so the process started here is not something to wait on."""
    edge = find_edge()
    if edge is None:
        raise NoWindow("Microsoft Edge was not found on this PC.")
    try:
        subprocess.Popen([edge, f"--app={url}", *window_arguments(screen_size())],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:
        raise NoWindow(f"Microsoft Edge could not be started: {e}") from e


# ---- what is printed, as HTML -----------------------------------------------------------------------

def _markdown() -> MarkdownIt:
    """Markdown to HTML with raw HTML off (whatever "<...>" a reply holds is shown as text) and no pictures
    (the page may load nothing). A link opens outside the window."""
    md = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"]).disable("image")
    plain = md.renderer.rules.get("link_open") or (lambda tokens, idx, options, env: md.renderer.renderToken(tokens, idx, options, env))

    def link_open(tokens, idx, options, env):
        href = str(tokens[idx].attrGet("href") or "")
        if not href.lower().startswith(("http://", "https://", "mailto:")):
            tokens[idx].attrSet("href", "#")
        tokens[idx].attrSet("target", "_blank")
        tokens[idx].attrSet("rel", "noopener noreferrer")
        return plain(tokens, idx, options, env)

    md.renderer.rules["link_open"] = link_open
    return md


_MD = _markdown()


def reply_html(markdown: str) -> str:
    try:
        return _MD.render(ui.status._sym(markdown))
    except Exception:
        return f"<pre>{html.escape(markdown)}</pre>"


def _color(color, prefix: str) -> tuple[str, str]:
    """(class, style) for one of Rich's colors: the sixteen named ones take the theme's, any other is itself."""
    if color is None or color.type == ColorType.DEFAULT:
        return "", ""
    if color.type in (ColorType.STANDARD, ColorType.EIGHT_BIT) and color.number is not None and color.number < 16:
        return f"{prefix}{color.number}", ""
    r, g, b = color.get_truecolor()
    return "", f"{'color' if prefix == 'c' else 'background'}:#{r:02x}{g:02x}{b:02x}"


def text_html(text: Text) -> str:
    """Rich text as HTML: its characters escaped, its styles as spans."""
    sink = core.term.Console(file=io.StringIO(), width=10_000, **_SINK)
    out = []
    for segment in text.render(sink):
        chunk, style = html.escape(segment.text, quote=False), segment.style
        if not chunk or style is None:
            out.append(chunk)
            continue
        front, back = (style.bgcolor, style.color) if style.reverse else (style.color, style.bgcolor)
        classes, rules = [], []
        for color, prefix in ((front, "c"), (back, "b")):
            name, rule = _color(color, prefix)
            classes += [name] if name else []
            rules += [rule] if rule else []
        classes += [name for name, on in (("bold", style.bold), ("dim", style.dim), ("italic", style.italic),
                                          ("under", style.underline), ("strike", style.strike)) if on]
        if classes or rules:
            attributes = (' class="' + " ".join(classes) + '"' if classes else "") + (' style="' + ";".join(rules) + '"' if rules else "")
            chunk = f"<span{attributes}>{chunk}</span>"
        link = style.link or ""
        if link.lower().startswith(("http://", "https://")):
            chunk = f'<a href="{html.escape(link)}" target="_blank" rel="noopener noreferrer">{chunk}</a>'
        out.append(chunk)
    return "".join(out)


def _reply_of(objects):
    """The Markdown text of a print that is one reply, else None."""
    if len(objects) != 1:
        return None
    inner = objects[0].renderable if isinstance(objects[0], Padding) else objects[0]
    return inner.markup if isinstance(inner, Markdown) else None


def _names_action(objects) -> bool:
    if not objects or not isinstance(objects[0], str):
        return False
    try:
        return Text.from_markup(objects[0]).plain.lstrip().startswith(TOOL_MARK)
    except Exception:
        return False


# ---- home: what needs the user today, the projects, one project -------------------------------------

def _plain(value):
    """A date as text, for JSON."""
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def home_data() -> dict:
    """Today and the projects board (eustace/agent/board.py), read on this PC at no cost, and the emails the mail
    room (eustace/agent/filing.py) asks about. Meetings are left out: Outlook is asked on the session's thread only."""
    here = os.getcwd()
    agent.projects.rename_old_records()      # a record still called _project.md gets today's name as Home finds it
    try:
        folders = [security.paths._visible_controls(security.checkpoints._friendly_folder(folder)) for folder in agent.projects.projects_folders()]
    except Exception:
        folders = []
    clean = security.paths._visible_controls
    mail = [{"n": n, "id": a["entry_id"] if re.fullmatch(r"[0-9A-Fa-f]{16,}", str(a["entry_id"])) else str(n), "received": str(a["received"])[:16], "subject": clean(agent.projects._cell(a["subject"], agent.filing.SUBJECT_SHOWN)), "why": clean(agent.projects._cell(str(a.get("why", "")), 60)), "projects": [{"number": p["number"], "name": clean(p["name"])} for p in a["projects"]]}
            for n, a in enumerate(agent.filing.asks(), start=1)]
    return {"today": agent.board.today(meetings=False), "board": agent.board.board(here=here), "ahead": agent.board.ahead(), "greeting": ui.startscreen._greeting(), "folders": folders, "wait_days": agent.board.STALE_WAIT_DAYS, "mail": mail,
            "mail_status": agent.filing.status(),
            "mail_filed": [{"n": n, "id": f["entry_id"] if re.fullmatch(r"[0-9A-Fa-f]{16,}", str(f["entry_id"])) else "", "at": f["at"], "subject": clean(agent.projects._cell(f["subject"], agent.filing.SUBJECT_SHOWN)), "project": clean(f["project"]["name"]) if f["project"] else "", "there": f["there"]}
                           for n, f in enumerate(agent.filing.filed()[:ui.commands.MAIL_FILED_SHOWN], start=1)]}


def project_data(number: int) -> dict | None:
    """One project's page by its number on the board, or None. The page never names a folder itself."""
    row = next((row for row in agent.board.board()["rows"] if row["number"] == number and row["number"]), None)
    if row is None:
        return None
    page = agent.board.page(row["folder"]) if row["set_up"] else None
    if page is None:
        return {"number": number, "name": row["name"], "folder": row["folder"], "set_up": False}
    chats = [{"n": n, "title": security.paths._visible_controls(str(item.get("title") or item.get("name") or "")), "when": str(item.get("updated_at") or "")[:16].replace("T", " "), "turns": item.get("turn_count") or 0}
             for n, item in page["chats"]]
    return {"number": number, "name": page["name"], "folder": page["folder"], "set_up": True, "day": page["day"], "old_name": page["old_name"],
            "digest": page["digest"], "chats": chats, "next_date": page["next_date"], "flag": row.get("flag", ""), "why": row.get("why", ""), "here": row["here"]}


# What a saved rule lets Eustace do without asking, in words, by the rule's first word (a tool's name, or "read").
RULE_WORDS = {security.permissions.READ_RULE_NAME: "Read files", "write_file": "Save files", "edit_file": "Change files", "write_docx": "Write Word documents",
              "fill_docx_template": "Fill in Word templates", "update_excel": "Change Excel workbooks", "insert_tracker_row": "Add rows to trackers",
              "update_tracker_row": "Update rows of trackers", "update_project": "Update project records", "write_pptx": "Write PowerPoint files",
              "edit_pptx": "Change PowerPoint files", "emails_to_pdf": "Save emails as PDF", "print_email_to_pdf": "Save emails as PDF",
              "chart": "Save charts"}


# The same for a tool allowed until the conversation ends ("Yes, and don't ask again in this conversation") that
# is no writer of files.
SESSION_WORDS = {"create_draft": "Write draft emails", "list_inbox": "Read the inbox", "get_calendar": "Read the calendar",
                 "read_clipboard": "Read the clipboard", "write_clipboard": "Copy to the clipboard", "open_file": "Open files in their program",
                 "list_drafts": "Read draft emails", "open_email": "Open emails on screen"}


def rule_data(n: int, rule: str) -> dict:
    """One saved rule for the Settings screen: its number for /permissions remove, the rule as saved, whether it
    is one Eustace follows, and what it covers in words: "kind" ("folder", "file", "command", or "other" for a rule
    of a tool this screen has no words for), "what" (what
    Eustace may do), "target" (the folder, the file or the command) and "under" (a folder rule covers the
    folders in it; a command rule that ends in * covers every command that starts that way)."""
    clean = security.paths._visible_controls
    found = security.permissions._RULE_RE.match(rule)
    out = {"n": n, "rule": clean(rule), "valid": bool(found), "kind": "", "what": "", "target": "", "under": False}
    if not found:
        return out
    name, target = found.groups()
    target = target.strip()
    if name == "run_powershell":
        under = target.endswith("*")
        return {**out, "kind": "command", "what": "Commands that start with" if under else "This command",
                "target": clean(target[:-1].rstrip() if under else target), "under": under}
    if name != security.permissions.READ_RULE_NAME and name not in RULE_WORDS:
        return {**out, "kind": "other", "target": clean(rule)}       # a tool this screen has no words for: the rule as it is saved
    under = target.replace("\\", "/").endswith("/**")
    place = (target[:-3] if under else target).replace("/", os.sep)
    try:
        place = security.checkpoints._friendly_folder(os.path.expanduser(place))
    except Exception:
        pass
    return {**out, "kind": "folder" if under else "file", "what": RULE_WORDS[name], "target": clean(place), "under": under}


# What Eustace does for a request, and the kind of permission it takes (security/permissions.py). None: nothing
# is asked. "": it is asked every time, in every mode.
ASKED_ABOUT = (("Read files in the folder it is working in", None), ("Read files in other folders", "read_outside"),
               ("Save or change files", "write"), ("Run commands that only look things up", "shell"), ("Run any other command", ""),
               ("Read email and the calendar, write draft emails", "outlook"), ("Use the clipboard, open a file in its program, search the web", "web_search"))


def asks_data() -> list[dict]:
    """For the Settings screen: each thing Eustace may do, whether it asks first as things stand now, and in
    "note" the one exception worth a line, so that no row says more than security.permissions.decide does.
    Auto mode covers only the kinds in AUTO_KINDS that are not in NEVER_AUTOMATIC_KINDS, and of commands only the
    ones that look things up. The projects folder covers documents and reads inside it while the working folder
    is in it, and the same commands. Text from outside in the conversation makes every command ask. A saved rule
    covers single folders and commands ("rules": the screen lists them under Always allowed); as Administrator
    neither auto mode nor a rule is in force."""
    perms = security.permissions
    auto = perms.PERMISSION_MODE == "auto" and not perms.ELEVATED
    try:
        free_here = bool(perms._free_projects_folder())                      # working in a projects folder that qualifies, now
        free = free_here or (not perms.projects_free_off() and any(not perms.projects_folder_refusal(f) for f in agent.projects.projects_folders()))
        saved = [] if perms.ELEVATED else [r.split("(", 1)[0] for r in perms.get_allow_rules()]
    except Exception:
        free_here, free, saved = False, False, []
    outside = bool(perms._UNTRUSTED["sources"])
    commands, files, reads = "run_powershell" in saved, any(n not in ("run_powershell", perms.READ_RULE_NAME) for n in saved), perms.READ_RULE_NAME in saved
    rows = []
    for what, kind in ASKED_ABOUT:
        goes, note, rules = kind is None, "", False
        if kind == "read_outside":
            goes, rules = auto, reads and not auto
            note = "" if auto or not free else "Except in your projects folder, while you work there"
        elif kind == "write":
            goes, rules = auto, files and not auto
            note = "Except files that hold Eustace\u2019s instructions" if auto else "Except documents in your projects folder, while you work there" if free else ""
        elif kind == "shell":
            goes, rules = (auto or free_here) and not outside, commands
            note = ("Not now: this conversation holds text someone else wrote" if outside and (auto or free_here) else
                    "Until an email, a web page, a file from another folder or what a command printed is read" if goes else
                    "Except while you work in your projects folder" if free else "")
        elif kind == "":
            rules = commands
        rows.append({"what": what, "asks": not goes, "note": note, "rules": rules})
    return rows


def settings_data() -> dict:
    """What the Settings screen shows: all of it is read, none of it is changed here. Each change is a typed
    command the page sends (/model, /auto, /permissions remove N), so it runs by that command's own rules."""
    clean = security.paths._visible_controls
    rules = security.permissions._config_list("allow")
    # the box holds what the service itself last listed, the names Eustace knows first; before it has listed
    # anything (or where it has no list), the names Eustace knows. The model in use is always in it.
    models, listed = [m_id for m_id, _ in core.backend.builtin_models()], list(service.keystatus.LISTED["models"])
    if listed:
        models = [m for m in models if m in listed] + [m for m in listed if m not in models]
    try:
        kept = agent.projects.projects_folders()
        folders = [clean(security.checkpoints._friendly_folder(folder)) for folder in kept]
        # "off": why the switch is not offered at all; "asks": the folders that do not qualify, each with its reason
        asked = security.permissions.projects_ask()
        projects = {"on": not asked, "off": "" if asked else clean(security.permissions.projects_free_off()),
                    "asks": [[shown, clean(why)] for shown, why in ((shown, security.permissions.projects_folder_refusal(folder))
                                                                    for shown, folder in zip(folders, kept)) if why]}
    except Exception:
        folders, projects = [], {"on": True, "off": "", "asks": []}
    at = core.backend.BACKEND_BASE_URL.rstrip("/").lower()
    return {"version": core.base.VERSION, "model": core.models.MODEL, "service": core.backend.BACKEND_NAME,
            "service_url": core.backend.BACKEND_BASE_URL, "service_fixed": core.key.service_fixed(),
            "services": [[name, url, url.rstrip("/").lower() == at] for name, url in core.backend.providers()],
            "models": [[m_id, clean(core.models.short_model_label(m_id)) + (" (chat only)" if core.models.is_chat_only(m_id) else "")]
                       for m_id in models + ([core.models.MODEL] if core.models.MODEL and core.models.MODEL not in models else [])],
            "folders": folders, "projects": projects,
            "credits": service.limits.credits_label() or "", "api": service.limits.api_label(),
            "auto": security.permissions.PERMISSION_MODE == "auto", "elevated": bool(security.permissions.ELEVATED),
            "no_auto": "" if not core.policy.POLICY["no_auto"] else clean(f"{core.policy.POLICY_SAYS} switched auto mode off."),
            "session": sorted({clean(RULE_WORDS.get(str(t)) or SESSION_WORDS.get(str(t)) or str(t).replace("_", " ").capitalize())
                               for t in getattr(security.paths.APPROVAL_HANDLER, "approved_tools", ())}),
            "rules": [rule_data(n, rule) for n, rule in enumerate(rules, start=1)],
            "asks": asks_data(),
            "config": core.env.CONFIG_PATH, "view": ui.view._view_asked() or "window",
            "update": install.update.NOTICE["version"],
            }


# ---- the cat's animation when Eustace starts ---------------------------------------------------------
# It is short (ui.logo.SECONDS), a click or a key ends it, and every start plays it. config.json
# "startup_animation": false (/animation off) stops it, and so does Windows when its own animations are off (the
# page asks for prefers-reduced-motion).
def _animation_wanted() -> bool:
    return core.config._read_config().get("startup_animation", True) is not False


def startup_animation() -> str:
    """What the window plays as it opens: "full" for the cat and then the name, "" for nothing."""
    return "full" if _animation_wanted() else ""


def _bow_frames() -> list:
    """The bow tie's frames in the order they play, each a grid as wide as the bow tie and as high as its bounce
    needs: the turn and the bounce of the terminal's glyphs (ui.star), drawn from the same grid."""
    star, bow = ui.star, ui.logo.BOW
    blank, most = "." * len(bow[0]), max(star.STAR_HEIGHTS)
    frames = []
    for n in range(math.lcm(len(star._STAR_SPIN), len(star._STAR_BOUNCE))):
        rows = ui.logo.turned(bow, star.STAR_WIDTHS[star._STAR_SPIN[n % len(star._STAR_SPIN)]])
        up = star.STAR_HEIGHTS[star._STAR_BOUNCE[n % len(star._STAR_BOUNCE)]]
        frames.append([blank] * (most - up) + [row.center(len(blank), ".") for row in rows] + [blank] * up)
    return frames


def _page_logo() -> str:
    """The pictures the page draws, as its LOGO constant."""
    logo = ui.logo
    return json.dumps({"icons": {size: logo.head(size) for size in (16, 24, 32, 48)}, "name": logo.NAME, "poses": logo.poses(),
                       "cat": logo.CAT_STEPS, "shrink": logo.SHRINK_STEPS, "typed": logo.NAME_STEPS, "seconds": logo.FRAME_SECONDS,
                       "bow": _bow_frames(), "bow_seconds": ui.star.STAR_FRAME_SECONDS}, separators=(",", ":"))


ACTIVITY_SHOWN = 40             # requests on the Activity screen


HELP_JOBS = {"Email and calendar": "Email and calendar", "Documents": "Documents", "Projects": "Projects and trackers"}
FIX_HELP = ("Close Eustace, then open Fix Eustace from the Start menu (or run: eustace --fix). "
            "It checks this PC, repairs what it can, and writes a report you can send.")


def help_data() -> dict:
    """What the Help screen shows: what Eustace can do as requests to start from (ui.tips.FEATURES, by job), the
    user's own saved procedures (skills no feature names), the keys and the typed commands, and what to do when
    something is wrong, with the skills that did not load. An example is put in the message box, never sent."""
    clean = security.paths._visible_controls
    groups, named = {}, set()
    for feature in ui.tips._available_features():
        named.update([feature.skill] + [use[1:] for use in feature.uses if use.startswith("/")])
        if feature.job in HELP_JOBS and feature.example:
            groups.setdefault(HELP_JOBS[feature.job], []).append({"what": feature.what[:1].upper() + feature.what[1:], "example": feature.example})
    own = [{"what": clean(s["description"]), "example": "/" + clean(s["name"]) + " "}
           for s in list(agent.skills.SKILLS.values()) if agent.skills.SKILL_NAME_RE.fullmatch(s["name"]) and s["name"] not in named]
    problems = [{"name": clean(str(name)), "why": clean(str(p.get("why", ""))), "fix": clean(str(p.get("fix", "")))} for name, p in list(agent.skills.SKILL_PROBLEMS.items())]
    keys = [["Enter", "Send"], ["Esc", "Stop Eustace, or back out of a question"]] + [list(row) for row in _WindowView.help_keys]
    return {"groups": [{"job": job, "items": items} for job, items in groups.items()], "own": own, "keys": keys,
            "commands": [[name, entry[0].replace(" (also Shift+Tab)", "")] for name, entry in ui.tips.COMMANDS.items()], "problems": problems, "fix": FIX_HELP,
            "version": core.base.VERSION}


def _no_markdown(text: str) -> str:
    """A line of a reply without its Markdown marks, for a list that shows it as plain text."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", str(text))
    return re.sub(r"\s+", " ", re.sub(r"(\*\*|__|`+|^\s{0,3}(#{1,6}|>|[-*+])\s+|(?<!\w)[*_](?=\S)|(?<=\S)[*_](?!\w))", "", text, flags=re.M)).strip()


EARLIER_SHOWN = 60              # conversations on the Earlier conversations list


def earlier_data() -> dict:
    """The saved conversations other than the open one, newest first, for the list the page shows in place of a
    question printed into the conversation: what was first asked, the project, when, and where it left off.
    "n" is the number /resume takes."""
    clean = security.paths._visible_controls
    rows = []
    for n, item in enumerate(agent.sessions.resumable_sessions()[:EARLIER_SHOWN], start=1):
        rows.append({"n": n, "title": clean(_no_markdown(ui.startscreen._session_title(item))), "when": str(item.get("updated_at") or ""),
                     "project": clean(agent.projects.project_name(item["project"])) if item.get("project") else "",
                     "turns": int(item.get("turn_count") or 0), "last": clean(_no_markdown(item.get("last_reply") or ""))[:160]})
    return {"rows": rows}


def activity_data() -> dict:
    """Every request that changed files in the last days (eustace/security/checkpoints.py keeps their earlier
    versions), newest first: when, what was asked, and each file with its folder, its project, and whether it was
    new. Nothing is undone from here: the screen's button types /undo list, which asks first."""
    clean, projects = security.paths._visible_controls, {}

    def project(folder: str) -> str:
        if folder not in projects:
            try:
                found = agent.projects.project_of(folder)
            except OSError:
                found = ""
            projects[folder] = clean(agent.projects.project_name(found)) if found else ""
        return projects[folder]

    this_run, entries = os.path.normcase(security.checkpoints._checkpoints_root()), []
    for turn_dir, manifest in security.checkpoints.checkpoint_history(ACTIVITY_SHOWN):
        files = []
        for entry in manifest["files"]:
            path = str(entry.get("path", ""))
            folder = os.path.dirname(path)
            files.append({"name": clean(os.path.basename(path)), "folder": clean(security.checkpoints._friendly_folder(folder)), "project": project(folder),
                          "new": not entry.get("existed"), "gone": not os.path.exists(path)})
        entries.append({"when": str(manifest.get("created", "")), "request": clean(toolset.plan._clean_line(str(manifest.get("request") or ""), 160)),
                        "files": files, "this_run": os.path.normcase(turn_dir).startswith(this_run)})
    return {"entries": entries, "days": security.checkpoints.CHECKPOINT_MAX_AGE_DAYS, "most": ACTIVITY_SHOWN}


def drafts_data() -> dict:
    """The drafts /drafts last listed in this sitting. Outlook is asked on the session's thread only, by the typed
    command /drafts; this reads what that left, and asks Outlook nothing."""
    clean = security.paths._visible_controls
    return {"drafts_at": ui.commands._DRAFTS_READ["at"],
            "drafts": [{"n": n, "when": ui.commands._draft_when(m), "subject": clean(agent.projects._cell(m["subject"]))} for n, m in enumerate(list(ui.commands._DRAFTS), start=1)]}


PEOPLE_SHOWN = 400              # people on the People screen: the chart's own order, so the user's organization comes first


def people_data() -> dict:
    """What the People screen draws (eustace/agent/people.py): everyone the projects involve, by organization and
    office and by project, and each person's card. Worked out on this PC from saved emails and trackers, with no
    request made. "review" is what about a person is the user's to settle ("" when nothing is), and "other_office"
    the office on record against the one shown. Nothing is changed from here: each change is the typed command /people, sent by the page with
    the person's address (their name when no address is on record) in place of a number."""
    clean = security.paths._visible_controls
    text = lambda value: clean(str(value or ""))
    found = agent.people.find()
    chart = agent.people.chart(found["people"], found["home"])
    shown = [p for g in chart for o in g["offices"] for p in o["people"]][:PEOPLE_SHOWN]
    at = {id(p): n for n, p in enumerate(shown)}

    def action(a: dict) -> dict:
        return {"id": text(a["id"]), "task": text(a["task"]), "project": text(a["project"]), "number": int(a.get("number") or 0), "due": text(a["due"]),
                "late": toolset.project._pf_days(a["overdue"]) if a["overdue"] else ""}

    soonest = lambda a: (not a["overdue"], a["due"] or "9999")       # what is late first, then what is due next: the list is cut at 12
    people = []
    for p in shown:
        count = p["from"] + p["to"] + p["cc"]
        people.append({
            "key": text(p["mail"] or p["name"]), "name": text(p["name"]), "style": text(p["style"]), "title": text(p["title"]), "office": text(p["office"]), "org": text(p["org"]),
            "mail": text(p["mail"]), "phone": text(p["phone"]), "notes": text(p["notes"]),
            "box": bool(p["box"]), "me": bool(p["me"]), "confirmed": bool(p["confirmed"]), "review": text(p["check"]), "depth": int(p.get("depth") or 0),
            "other_office": text(p["conflict"]["other"]) if p["conflict"] else "", "placed": p["inside"] is not None,
            "reports": text(p["reports_name"]), "reports_sure": bool(p["reports_sure"]), "emails": count, "mostly_cc": p["cc"] > p["from"] + p["to"],
            "last": text(p["last"]),
            "projects": [{"number": number, "name": text(name), "role": text(p["roles_in"].get(number, ""))} for number, name in sorted(p["projects"].items())],
            "waiting": [action(a) for a in sorted(p["waiting"], key=soonest)[:12]], "yours": [action(a) for a in sorted(p["yours"], key=soonest)[:12]],
            "waiting_count": len(p["waiting"]), "yours_count": len(p["yours"]), "waiting_in": dict(collections.Counter(text(a["project"]) for a in p["waiting"])),
            "away": [{"from": text(a["from"]), "to": text(a["to"]), "why": text(a["why"]), "title": text(a["title"]), "project": text(a["project"])} for a in p["away"][:6]],
            "mail_list": [{"sent": text(e["sent"]), "how": e["how"] if e["how"] in ("from", "to", "cc") else "", "subject": text(e["subject"]), "project": text(e["project"])} for e in p["emails"][:5]]})
    orgs = [{"org": text(g["org"]), "inside": g["inside"],
             "offices": [{"office": text(o["office"]), "people": [at[id(q)] for q in o["people"] if id(q) in at]} for o in g["offices"]]} for g in chart]
    projects = [{"number": proj["number"], "name": text(proj["name"]),
                 "roles": [{"role": label, "people": [at[id(q)] for q in who if id(q) in at]} for label, who in proj["roles"]]} for proj in agent.people.by_project(found)]
    joined = [{"name": text(s["Name"] or s["Email"]), "key": text(s["Email"] or s["Name"]), "now": text(s["Same as"])} for s in found["joined"][:40]]
    unplaced = [{**action(u), "who": text(u["who"]), "could": [text(name) for name in u["could"]]} for u in found["unplaced"][:40]]
    return {"people": people, "orgs": orgs, "projects": projects, "me": text(found["me"]["name"]) if found["me"] else "", "home": text(found["home"]),
            "home_name": text(found["home_name"]), "joined": joined, "unplaced": unplaced,
            "mail": found["mail"], "unread": found["unread"], "left_out": [{"name": text(g["name"]), "key": text(g["mail"] or g["name"])} for g in found["gone"][:40]], "more": len(found["people"]) - len(shown), "total": len(found["people"]),
            "file": text(security.checkpoints._friendly_folder(found["file"])), "problem": text(found["problem"]), "fields": list(agent.people.FIELDS)}


def connections_data() -> dict:
    """What the Connections screen draws (eustace/agent/connections.py): every fact on record as a thing of its
    own (what it says, its kind, and the document or record it came from), the links between facts, how near
    each pair is, and what is not read yet. Read on this PC at no cost; reading new documents is the typed
    command /connections read, which says its count first."""
    clean = security.paths._visible_controls
    found = agent.connections.items()
    every = agent.connections.links(found, settled=True)
    links = [link for link in every if "resolved" not in link]
    cards = agent.connections.facts(found)
    linked = {id(c) for link in links for c in link["claims"]}
    one = lambda card: card["claims"][0]
    shown = sorted(cards, key=lambda card: one(card).get("on") or card["date"], reverse=True)   # when there are too many: the linked ones, the records', then the newest
    shown = sorted(shown, key=lambda card: (id(one(card)) not in linked, bool(card["doc"])))[:agent.connections.MAP_ITEMS]
    order = {id(one(card)): n for n, card in enumerate(cards)}
    shown.sort(key=lambda card: (card["number"], card["doc"], order[id(one(card))]))       # a source's facts together, in the order it gives them
    at = {id(one(card)): n for n, card in enumerate(shown)}
    sources: dict[int, int] = {}
    try:
        here = agent.projects.project_of(os.getcwd())
    except OSError:
        here = ""
    unread = {project["number"]: count for project, count in agent.connections.waiting()}
    projects = {}
    for it in found:
        projects.setdefault(it["number"], {"number": it["number"], "name": clean(it["project"]), "here": bool(here) and agent.projects._same(it["folder"], here),
                                           "unread": unread.get(it["number"], 0)})
    items = []
    for card in shown:
        kind, line = agent.connections.claim_lines(card)[0]
        items.append({"project": card["number"], "record": not card["doc"], "kind": kind, "text": clean(line), "title": clean(card["title"]), "doc": clean(card["doc"]),
                      "date": card["date"], "on": one(card).get("on") or "", "loose": card["loose"], "source": sources.setdefault(id(card["source"]), len(sources))})
    return {"today": toolset.project._pf_today(), "projects": list(projects.values()), "left_out": len(cards) - len(shown),
            "not_set_up": [clean(p["name"]) for p in agent.projects.find_projects()[0] if not p["record"]][:12],
            "most_read": agent.connections.MAX_READ, "near": agent.connections.nearness(shown), "items": items,
            "not_read": [{"doc": clean(os.path.basename(doc)), "why": clean(why)} for doc, why in agent.connections.FAILED[:6]], "not_read_count": len(agent.connections.FAILED),
            "resolved": [{"key": link["key"], "kind": link["kind"], "title": clean(link["title"]), "said": clean(link["resolved"]["said"]), "on": link["resolved"]["on"],
                          "projects": [clean(name) for name in link["projects"]]} for link in every if "resolved" in link],
            "links": [{"key": link["key"], "kind": link["kind"], "title": clean(link["title"]), "why": clean(link["why"]), "task": clean(link["task"]),
                       "projects": [clean(name) for name in link["projects"]], "items": [at[id(c)] for c in link["claims"] if id(c) in at]} for link in links]}


def _starts_on_home() -> bool:
    """Whether the window opens on Home: it does when the user has at least one project."""
    try:
        return bool(agent.board.board()["rows"])
    except Exception:
        return False


# ---- beside the conversation: the side panel and the preview pane -----------------------------------

def _request_files() -> tuple[list[str], list[tuple[str, bool]]]:
    """What the request has read and what it has changed, oldest first (security.checkpoints keeps both)."""
    return ([str(u) for u in list(security.checkpoints._ACTIVITY["using"])],
            [(str(path), bool(existed)) for path, existed in list(security.checkpoints._ACTIVITY["changed"])])


def _file_name(path: str) -> str:
    return security.paths._visible_controls(os.path.basename(path.rstrip("\\/")) or path)


# What the list under a typed "/" offers in the window: the commands that have no button anywhere, each said in
# plain words. Every other command still works when typed in full; Help lists them all.
TYPED_MENU = (("/remember", "Keep a note for next time. Example: /remember the vendor needs 10 days' notice"),
              ("/notes", "See what Eustace remembers about this project and about you"),
              ("/todo", "Add to your own to-do list. Example: /todo call the vendor"),
              ("/copy", "Copy Eustace's last reply"),
              ("/undo", "Take back your last request and the files it changed"),
              ("/save", "Save this conversation under a name. Example: /save budget review"),
              ("/fork", "Try something in a copy of this conversation"),
              ("/compact", "Shorten a very long conversation so Eustace keeps up"),
              ("/forget", "Delete a conversation from this PC for good"))
PROSE_COLUMNS = 2000             # the width words are drawn at for the page to wrap them itself: no line of them is that long
_DRAWN_FOR_A_WIDTH = re.compile(r"\S {3,}\S|[\u2500-\u259f]")   # columns kept apart by spaces, or a frame's own characters
SIDE_WIDTH_RANGE = (240, 4000)   # the widths of the side column a person can have set, in the page's pixels


def kept_side(changes: dict | None = None) -> dict:
    """How this person left the side column, from one start to the next: {"on", "side", "pane"} (shown or not, its
    width alone and with the preview in it; None is the page's own width). The page cannot keep this itself: its
    address has another port at every start, and a browser's storage goes by the address. With changes, what the
    page reports is checked, merged in and saved."""
    def checked(found) -> dict:
        found = found if isinstance(found, dict) else {}
        width = lambda v: int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and SIDE_WIDTH_RANGE[0] <= v <= SIDE_WIDTH_RANGE[1] else None
        return {"on": found.get("on") is not False, "side": width(found.get("side")), "pane": width(found.get("pane")),
                "tech": found.get("tech") is True}   # tech: each step also shows its raw details (Help has the switch)
    kept = checked(core.config._read_config().get("window_side"))
    if changes:
        merged = checked({**kept, **{k: v for k, v in changes.items() if k in kept}})
        if merged != kept:
            core.config._update_config(window_side=merged)
        kept = merged
    return kept


def side_data() -> dict:
    """What the side panel says, top to bottom as in the terminal: Eustace's progress on the plan, its notes, the
    files of this request, the user's own list. Lists are copied first: the request's thread writes them while
    this is read. A file the preview can draw says so ("see"), and "at" is its place in the request's list, which
    is how the page names it back (_WindowView._from_page, "pane")."""
    clean = security.paths._visible_controls
    notes = []
    for name, text in list(toolset.notes._PAD.items()):
        if isinstance(text, toolset.charts.ChartNote):
            notes.append({"name": clean(str(text.spec["title"])), "chart": toolset.charts.chart_data(text.spec)})
        else:
            notes.append({"name": clean(str(name)), "text": str(text)})
    using, changed = _request_files()
    return {"tasks": [{"text": clean(str(t["text"])), "status": str(t["status"])} for t in ([] if toolset.plan.finished_earlier() else list(toolset.plan._TASKS))],
            "notes": [] if toolset.notes.pad_hidden() else notes, "notes_hidden": bool(notes) and toolset.notes.pad_hidden(),
            "using": [{"at": at, "name": _file_name(path), "see": ui.preview.kind_of(path) is not None} for at, path in enumerate(using)][-SIDE_FILES:],
            "using_earlier": max(len(using) - SIDE_FILES, 0),
            "changed": [{"at": at, "name": _file_name(path), "new": not existed, "see": ui.preview.kind_of(path) is not None}
                        for at, (path, existed) in enumerate(changed)][-SIDE_FILES:],
            "changed_earlier": max(len(changed) - SIDE_FILES, 0),
            "todos": [{"n": n, "text": clean(str(t["text"])), "done": bool(t["done"])} for n, t in enumerate(toolset.todo.todo_items(), 1)]}


def _sheet_data(sheet, changed: set) -> dict:
    """One sheet for the page: its columns in sight with their widths in characters, and each row's cells as
    [place among the columns, text, what it is, fill and the text color that reads on it, how many columns it
    covers]. What it is: 1 a number or
    date (set to the right), 2 bold, 4 a formula shown as written, 8 changed by this request. Text runs on over
    the empty cells to its right, as in Excel; a cell the request emptied is still sent, to be marked."""
    place = {c: n for n, c in enumerate(sheet.cols)}
    by_row: dict[int, dict[int, object]] = {}
    for (r, c), cell in sheet.cells.items():
        if c in place:
            by_row.setdefault(r, {})[c] = cell
    for r, c in changed:
        if c in place and (r, c) not in sheet.cells:
            by_row.setdefault(r, {})[c] = None
    rows, first, spill = [], None, 0
    for r in sheet.rows:
        cells = []
        held = by_row.get(r, {})
        for c in sorted(held):
            cell, marked = held[c], (r, c) in changed
            if marked and first is None:
                first = len(rows)
            if cell is None:
                cells.append([place[c], "", 8, "", 1])
                continue
            span, room, at = 1, sheet.widths[c], place[c] + 1
            if not cell.right:
                while at < len(sheet.cols) and sheet.cols[at] not in held and len(cell.text) > room:
                    room += sheet.widths[sheet.cols[at]] + 1
                    span, at = span + 1, at + 1
                if at == len(sheet.cols) and len(cell.text) > room:   # past the last column: the page keeps an empty one there for it
                    spill, span = max(spill, min(len(cell.text) - room, 80)), span + 1
            cells.append([place[c], cell.text, (1 if cell.right else 0) | (2 if cell.bold else 0) | (4 if cell.formula else 0) | (8 if marked else 0),
                          [cell.fill, ui.preview._on(cell.fill)] if cell.fill and not marked else "", span])
        rows.append([r, cells])
    return {"cols": [[ui.preview._letters(c), sheet.widths[c]] for c in sheet.cols], "rows": rows, "frozen": sheet.frozen,
            "of": sheet.max_row, "cut": sheet.cut, "first": first, "spill": spill}


def _slide_data(slide, marks: dict) -> dict:
    """One slide: each shape with its place in parts of the slide (None for one that has none), its lines as
    [level, text, changed] or its table's rows as [changed, cells]."""
    shapes = []
    for shape in slide.shapes:
        mark = marks.get(shape.id, ())   # None: all of it is new; a set: these of its lines or rows
        every = shape.id in marks and mark is None
        hit = lambda n: every or n in (mark or ())
        shapes.append({"kind": shape.kind, "box": [round(v, 4) for v in shape.box] if shape.box else None, "all": every,
                       "bullets": shape.bullets, "centered": shape.centered,
                       "lines": [[level, text, hit(n)] for n, (level, text) in enumerate(shape.lines)],
                       "rows": [[hit(n), list(row)] for n, row in enumerate(shape.rows)]})
    return {"shapes": shapes, "notes": slide.notes, "title": slide.title()}


def preview_data() -> dict:
    """What the preview pane shows now: the sheet, slide or text the one Pane (eustace/ui/preview.py) is at, for
    the page to draw as a table, a slide or paragraphs. The page scrolls it; which sheet or slide is the Pane's
    to say, so /preview next and a click in the page move the same thing."""
    pane = ui.preview.PANE
    state = pane.state
    if state is None:
        return {"kind": "none"}
    changed = state["changed"]
    out = {"kind": "error", "name": ui.preview._plain(os.path.basename(state["path"])), "error": state["error"], "tab": pane.tab,
           "reading": ui.preview.FEED.serial,
           "said": "new file" if state.get("new") else ui.preview.count_said(changed), "left_out": ""}
    shot = state["shot"]
    if shot is None:
        return out
    out.update(kind=shot.kind, left_out=shot.left_out)
    if shot.kind == "sheet":
        marked = changed.get("cells", {})
        out["tabs"] = [[ui.preview._plain(sheet.name), sheet.name in marked] for sheet in shot.sheets]
        if shot.sheets:
            out["tab"] = max(0, min(pane.tab, len(shot.sheets) - 1))
            sheet = shot.sheets[out["tab"]]
            out["sheet"] = _sheet_data(sheet, marked.get(sheet.name, set()))
    elif shot.kind == "slides":
        out.update(count=len(shot.slides), ratio=shot.ratio, changed=sorted(changed.get("slides", ())))
        if shot.slides:
            out["tab"] = max(0, min(pane.tab, len(shot.slides) - 1))
            out["slide"] = _slide_data(shot.slides[out["tab"]], changed.get("shapes", {}).get(out["tab"], {}))
    else:
        marked = changed.get("paragraphs", set())
        out["paragraphs"] = [[what, text, n in marked] for n, (what, text) in enumerate(shot.paragraphs)]
        out["first"] = min(marked) if marked else None
    return out


_SW_HIDE, _SW_SHOW = 0, 5


def _console_window(show: int) -> None:
    """Hides or shows the console window Eustace was started in, when that window is Eustace's own (the desktop
    shortcut's, started with --window): the window in Edge is then the only one on the screen and in the
    taskbar. It is hidden only once the Edge window is up, so a start that fails still says why, and it comes
    back when something is left to read. A console the user typed "eustace" in is theirs and is left alone.
    (A console drawn by Windows Terminal cannot be hidden this way; Terminal minimizes it.)"""
    if sys.platform != "win32" or "--window" not in core.flags._ARGS:
        return
    try:
        import ctypes
        handle = ctypes.windll.kernel32.GetConsoleWindow()
        if handle:
            ctypes.windll.user32.ShowWindow(handle, show)
    except Exception:
        pass


# ---- what the page is told --------------------------------------------------------------------------

class _Hub:
    """What the page shows (state) and the pages that are told when it changes."""

    def __init__(self):
        self.lock = threading.RLock()
        self.state: dict = {"items": [], "status": None, "preview": "", "mode": "busy", "ask": None, "queued": [],
                            "bar": {}, "ended": False, "commands": [], "start": "talk", "side": None, "side_has": False, "pane": None,
                            "side_min": SIDE_MIN_PIXELS, "kept": kept_side()}
        self.pages: list[queue.Queue] = []
        self.ever = False            # a page has connected at some point
        self.empty_since = 0.0       # when the last page went
        self.said_bye = False
        self.connected = threading.Event()

    def set(self, **changes) -> None:
        """Changes top-level parts of the state. Parts that already say so are not sent again."""
        with self.lock:
            changes = {key: value for key, value in changes.items() if self.state.get(key) != value}
            if changes:
                self.state.update(changes)
                self.tell({"t": "set", "set": changes})

    def tell(self, event: dict) -> None:
        with self.lock:
            for page in self.pages:
                page.put(event)

    def join(self) -> queue.Queue:
        """A page's own line of events, starting with everything there is."""
        page: queue.Queue = queue.Queue()
        with self.lock:
            page.put({"t": "all", "state": self.state})
            self.pages.append(page)
            self.ever, self.said_bye = True, False
        self.connected.set()
        return page

    def leave(self, page: queue.Queue) -> None:
        with self.lock:
            if page in self.pages:
                self.pages.remove(page)
            self.empty_since = time.monotonic()

    def window_closed(self) -> bool:
        """True once the page has been gone long enough that it is not a reload."""
        with self.lock:
            if not self.ever or self.pages:
                return False
            return time.monotonic() - self.empty_since > (BYE_SECONDS if self.said_bye else GONE_SECONDS)


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False   # on Windows this option would let another program take the port over

    def __init__(self, view):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.view = view
        self.key = secrets.token_urlsafe(24)

    def server_bind(self) -> None:
        # HTTPServer.server_bind looks the PC's full name up, which can take seconds on some networks
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

    def handle_error(self, request, client_address) -> None:
        # a page that went away in the middle of a request is no news; the standard server would print its traceback over the console
        if not isinstance(sys.exc_info()[1], OSError):
            super().handle_error(request, client_address)

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"

    @property
    def url(self) -> str:
        return f"{self.origin}/{self.key}/"


class _Handler(http.server.BaseHTTPRequestHandler):
    server: _Server
    server_version, sys_version = "Eustace", ""
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:
        pass

    def route(self) -> str | None:
        """The part of the path after the key, or None when the request is not from Eustace's own page."""
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            return None
        origin = self.headers.get("Origin")
        if origin is not None and origin != self.server.origin:
            return None
        parts = self.path.split("?", 1)[0].split("/", 2)
        if len(parts) < 3 or not secrets.compare_digest(parts[1].encode("utf-8", "replace"), self.server.key.encode()):
            return None
        return parts[2]

    def reply(self, status: int, body: bytes, kind: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def json(self, read, *args) -> None:
        """Answers with what read(*args) gives, as JSON."""
        try:
            body = json.dumps(read(*args), default=_plain).encode("utf-8")
        except Exception as e:   # records and facts anyone can edit: whatever is wrong with them is said, not a dropped connection
            body = json.dumps({"error": security.paths._visible_controls(f"{type(e).__name__}: {e}")[:300]}).encode("utf-8")
        self.reply(200, body, "application/json")

    def do_GET(self) -> None:
        try:
            where = self.route()
            if where == "":
                nonce = secrets.token_urlsafe(12)
                page = PAGE.replace("__NONCE__", nonce).replace("__HELLO__", self.server.view._hello())
                self.reply(200, page.encode("utf-8"), "text/html; charset=utf-8", {
                    "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
                                               "img-src data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"})
            elif where == "events":
                self.events()
            elif where == "home":
                self.json(home_data)
            elif where == "settings":
                self.json(settings_data)
            elif where == "help":
                self.json(help_data)
            elif where == "earlier":
                self.json(earlier_data)
            elif where == "activity":
                self.json(activity_data)
            elif where == "drafts":
                self.json(drafts_data)
            elif where == "connections":
                self.json(connections_data)
            elif where == "people":
                self.json(people_data)
            elif where == "preview":
                self.json(preview_data)
            elif where is not None and where.startswith("project/") and where[8:].isascii() and where[8:].isdecimal() and len(where) < 20:
                self.json(project_data, int(where[8:]))
            else:
                self.close_connection = True
                self.reply(404, b"Not found", "text/plain")
        except OSError:
            pass

    def events(self) -> None:
        hub = self.server.view.hub
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        page = hub.join()
        try:
            self.wfile.write(b"retry: 400\n\n")
            while True:
                try:
                    batch = [page.get(timeout=1.0)]
                    while not page.empty():
                        batch.append(page.get_nowait())
                    with hub.lock:   # the state in an "all" event is the hub's own: written out before it changes
                        data = "".join(f"data: {json.dumps(event)}\n\n" for event in batch)
                    self.wfile.write(data.encode("utf-8"))
                except queue.Empty:
                    self.wfile.write(b": still here\n\n")   # a write is the only way to learn the page has gone
                self.wfile.flush()
        except OSError:
            pass
        finally:
            hub.leave(page)

    def do_POST(self) -> None:
        try:
            where = self.route()
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > POST_LIMIT:   # not read: the connection ends with the answer
                self.close_connection = True
                return self.reply(413, b"{}", "application/json")
            body = self.rfile.read(length)   # read whoever sent it: an answer over unread bytes can be lost on its way
            if where is None or not where.startswith("api/"):
                self.close_connection = True
                return self.reply(404, b"{}", "application/json")
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                data = None
            if not isinstance(data, dict) or not self.server.view._from_page(where[4:], data):
                return self.reply(400, b"{}", "application/json")
            self.reply(200, b'{"ok":true}', "application/json")
        except OSError:
            pass


# ---- the view ---------------------------------------------------------------------------------------

class _WindowView(ui.view.View):
    """The view in an Edge window. The methods of View are called from the worker thread; _from_page runs on the
    server's threads; run() keeps the main thread until the session or the window ends."""


    mouse = False        # the console's mouse is not this view's to take
    preview = True
    update_bar = True    # a newer release is said in a bar with Update and Later, not in a printed line
    cards = True         # approvals, saved files and tips are drawn by the page, not printed (show_card)
    charts = True        # a chart is drawn in shapes, in the conversation under the reply that explains it, never in the side panel
    help_keys = (("Shift+Enter", "Add a line"),
                 ("Ctrl+B", "Show or hide the side panel beside the conversation (the plan, Eustace's notes, the files, your list, the preview)"),
                 ("Ctrl+P", "Show or hide the preview of the file Eustace is working on"),
                 ("Click in the side panel", "An item of your list ticks it; a workbook, deck or document among the files shows it in the preview"),
                 ("Drag the side panel's edge", "Make it wider or narrower (a double click puts it back)"),
                 ("Click the line under a reply", "Show or hide the steps Eustace took (Show steps, above the conversation, shows them all)"),
                 ("Close the window", "Ends Eustace; the conversation is saved as always"))

    launch = staticmethod(open_window)   # what shows the page at an address (tests put their own here)

    @classmethod
    def available(cls) -> bool:
        return find_edge() is not None

    def __init__(self):
        view = self

        class ViewConsole(core.term.Console):
            """Prints into the conversation, as wide as the page has said it is."""
            @property
            def size(self):
                return ConsoleDimensions(*view.body_size())

            @size.setter
            def size(self, value):
                pass

            def print(self, *objects, **kwargs):
                view._printed(objects, kwargs, False)

        self.console = ViewConsole(file=io.StringIO(), **_SINK)
        self.hub = _Hub()
        self.server: _Server | None = None
        self.columns = DEFAULT_COLUMNS
        self.closed = False
        self.error: BaseException | None = None
        self.queued: collections.deque[str] = collections.deque()
        self._lock = threading.RLock()
        self._items: list[dict] = []          # as the page has them; each also keeps its plain text, what was printed, and whether it is finished
        self._redraw_timer: threading.Timer | None = None
        self._count = 0
        self._abort = False
        self._asked = 0                       # the number of the question that is open
        self._mode = "busy"
        self._result = None
        self._answered = threading.Event()
        self._preview, self._preview_sent, self._previewed = "", "", 0.0
        self._thread: threading.Thread | None = None
        self.started = False                  # set by the first message sent
        self.pixels = tuple(int(n) for n in WINDOW_SIZE.split(","))   # the page's width and height, until it says
        self.side = True                      # Panel, at the top of the page, hides or shows the side column
        self._fed = self._watched = -1        # the reading of the preview's file, and the file asked for, last taken in
        self._jumps = 0                       # how often the pane was asked to go to what changed
        self._greeted = False                 # the page has been given this start's animation
        self._unshown = False                 # what read_input returns next came from a button (take_unshown)
        self._hush: list | None = None        # the prints of a button's command that stays on its screen, kept back from the conversation
        self._card: dict | None = None        # what the next question with buttons is about (show_card)
        self._then: collections.deque = collections.deque()   # the commands the same button asked for after its first, each run when the one before is done
        self._lists = False
        self._key_busy = False                # a new key from Settings is being tried on the service
        self._turn_from = 0                   # the newest item before the request under way: its steps fold under its closing line

    # ---- sizes, the side panel and the preview pane ---------------------------------------------------

    def body_size(self) -> tuple[int, int]:
        return self.columns, 40

    def side_fits(self) -> bool:
        return self.side and self.pixels[0] >= SIDE_MIN_PIXELS

    def _preview_up(self) -> bool:
        """Whether the preview pane is in the window: it is wanted, there is a file in it, and the side column fits."""
        return ui.preview.PANE.state is not None and ui.preview.preview_wanted() and self.side_fits()

    def _panel_has(self) -> bool:
        """Whether the side panel has something to show, by the terminal view's rule: a plan's steps, notes, files of
        this request, or the user's list (before the first message, only a list with something left to do)."""
        return bool((toolset.plan._TASKS and not toolset.plan.finished_earlier()) or toolset.notes._PAD or security.checkpoints._ACTIVITY["using"] or security.checkpoints._ACTIVITY["changed"]
                    or toolset.todo.todo_open() or (self.started and toolset.todo.todo_items()))

    def _panel_up(self) -> bool:
        return self.side_fits() and self._panel_has()

    def side_shown(self) -> bool:
        return self._panel_up() or self._preview_up()

    def side_note_rows(self) -> int:
        """The rows Eustace's notes have, which decides whether a chart goes among them (toolset.charts): those of
        the whole side column, since the panel scrolls under the preview pane and nothing in it is ever cut."""
        rows = max(self.pixels[1] - 110, 0) // ROW_PIXELS
        tasks, todos = 0 if toolset.plan.finished_earlier() else len(toolset.plan._TASKS), len(toolset.todo.todo_items())
        return rows - (tasks + 3 if tasks else 0) - min(todos + 2 if todos else 0, TODO_ROWS_KEPT) - 2

    def _look(self, poll: bool = False) -> None:
        """Tells the page what is beside the conversation now. Takes a new reading of the preview's file into the
        pane first; with poll, or when another file has been asked for, the file is looked at again (never
        waited on: eustace/ui/preview.py reads it on a thread of its own, and calls this when it has). Called
        on any thread."""
        try:
            with self._lock:
                feed = ui.preview.FEED
                if (poll or ui.preview._WATCH["serial"] != self._watched) and ui.preview.preview_wanted() and self.side_fits():
                    self._watched = ui.preview._WATCH["serial"]
                    feed.poll()
                if feed.serial != self._fed:
                    self._fed = feed.serial
                    ui.preview.PANE.show(feed.state)
                pane = ui.preview.PANE
                # side_has: whether there is anything for the side column at all, shown or not (the page's Side panel button)
                self.hub.set(side_has=self._panel_has() or (ui.preview.PANE.state is not None and ui.preview.preview_wanted()),
                             side=side_data() if self._panel_up() else None,
                             pane={"v": f"{self._fed}.{pane.version}.{self._jumps}", "jumps": self._jumps} if self._preview_up() else None)
        except Exception:   # what is beside the conversation is never worth a failed request
            pass

    def _watch_preview(self) -> None:
        while not self.closed:
            time.sleep(PREVIEW_POLL_SECONDS)
            self._look(poll=True)

    # ---- printing -------------------------------------------------------------------------------------

    def _drawn(self, objects, kwargs) -> tuple[str, str]:
        """(HTML, plain text) of one print at the conversation's width."""
        sink = core.term.Console(file=io.StringIO(), width=self.columns, **_SINK)
        with sink.capture() as capture:
            sink.print(*objects, **kwargs)
        printed = capture.get().replace("\r", "")   # the page has fonts of its own: the marks stay whatever the console's font lacks (ui.status._sym)
        whole = printed.endswith("\n") and str(kwargs.get("end", "\n")).endswith("\n")
        text = Text.from_ansi(printed[:-1] if whole else printed)
        return text_html(text), text.plain + ("\n" if whole else "")

    def _prose(self, objects, kwargs) -> str | None:
        """The HTML of a print that is only words (a greeting, a note, what went wrong), for the page to set in its
        own typeface and wrap itself; None for anything drawn for a width (a table, a panel, a rule, columns kept
        apart by spaces), which stays as the terminal would show it."""
        words = lambda o: isinstance(o, (str, Text)) or (isinstance(o, Padding) and isinstance(o.renderable, (str, Text)))
        if not objects or not all(words(o) for o in objects) or not str(kwargs.get("end", "\n")).endswith("\n"):
            return None
        sink = core.term.Console(file=io.StringIO(), width=PROSE_COLUMNS, **_SINK)
        with sink.capture() as capture:
            sink.print(*objects, **{k: v for k, v in kwargs.items() if k not in ("no_wrap", "overflow", "crop")})
        lines = [line for line in Text.from_ansi(capture.get().replace("\r", "").rstrip("\n")).split("\n")]
        for line in lines:
            line.rstrip()
        said = [line.plain for line in lines]
        if not any(said) or any(_DRAWN_FOR_A_WIDTH.search(line) for line in said):
            return None
        indent = min(len(line) - len(line.lstrip(" ")) for line in said if line)
        return text_html(Text("\n").join(line[indent:] for line in lines))

    def _printed(self, objects, kwargs, detail: bool) -> None:
        """Takes one print into the conversation. Called on any thread. Prints are grouped as the Textual view
        groups them: a line left unfinished takes what is printed next, and the detail lines after the line
        that names an action belong to it."""
        with self._lock:
            if self._hush is not None:   # a button's command that stays on its screen: said there, not here
                self._hush.append((objects, kwargs, detail))
                return
        whole = str(kwargs.get("end", "\n")).endswith("\n")
        result = False
        reply = None if detail else _reply_of(objects)
        try:
            drawn, plain = (reply_html(reply), reply.rstrip("\n") + "\n") if reply is not None else self._drawn(objects, kwargs)
        except Exception as e:   # a print that cannot be drawn must not end the session
            drawn, plain = html.escape(f"(a line could not be shown: {type(e).__name__})"), ""
        with self._lock:
            last = self._items[-1] if self._items else None
            if reply is not None:
                item = self._new_item("reply")
            elif last is not None and last["open"] and last["kind"] != "reply":
                item, detail = last, detail and last["kind"] != "plain"
            elif detail and _names_action(objects):
                item, detail = self._new_item("tool"), False
            elif detail and last is not None and last["kind"] in ("tool", "detail"):
                item = last
            elif not detail and whole and last is not None and last["kind"] in ("tool", "detail") and plain.lstrip().startswith(DONE_MARK):
                item, detail, result = last, True, True    # "✓ ..." under an action is that action's result: one of its details, in plain words
            elif not detail and len(objects) == 1 and isinstance(objects[0], ui.commands._UserMessage):
                item = self._new_item("you")   # what the person sent: the page draws it in its own type
                item["data"] = {"text": core.term.visible_controls(objects[0].text), "when": core.term.visible_controls(str(getattr(objects[0], "when", "")))}
            elif not detail and whole and plain.lstrip().startswith(SUMMARY_MARK):
                item = self._new_item("summary")   # the line that closes a request: its steps fold under it
                item["data"] = {"text": plain.strip().lstrip(SUMMARY_MARK).strip()}
                for step in self._items:
                    if step["n"] > self._turn_from and step["kind"] in ("tool", "detail") and not step["fold"]:
                        step["fold"] = item["n"]
                        self._tell_item(step)
            else:
                item = self._new_item("detail" if detail else "plain")
            prose = None
            if reply is None and not detail and item["kind"] == "plain" and not item["open"]:   # not the rest of a line left unfinished
                try:
                    prose = self._prose(objects, kwargs)
                except Exception:
                    prose = None
            item["parts"].append({"h": prose, "d": False, "p": True} if prose is not None else {"h": drawn, "d": True, "r": True} if result else {"h": drawn, "d": bool(detail)})
            item["plain"].append(plain)
            # what was printed and how wide it was drawn, for _redraw; a reply is HTML that the page wraps itself
            item["printed"].append(None if reply is not None else (objects, kwargs, self.columns))
            item["open"] = not whole and reply is None
            self._tell_item(item)

    def _redraw_soon(self) -> None:
        """The conversation got wider or narrower: once the width has settled, what was printed is drawn again."""
        with self._lock:
            if self._redraw_timer is not None:
                self._redraw_timer.cancel()
            self._redraw_timer = threading.Timer(REDRAW_SECONDS, self._redraw)
            self._redraw_timer.daemon = True
            self._redraw_timer.start()

    def _redraw(self) -> None:
        """Draws every print again at the width the conversation has now. A print is made for one width (a panel's
        frame, a table's columns, where a long line breaks), so what was printed before the preview pane opened
        would otherwise run past the edge of a conversation that is now narrower."""
        with self._lock:
            if self.closed:
                return
            for item in self._items:
                changed = False
                for at, printed in enumerate(item["printed"]):
                    if printed is None or printed[2] == self.columns:
                        continue
                    try:
                        drawn, plain = self._drawn(printed[0], printed[1])
                    except Exception:   # it was drawn once; it stays as it was
                        continue
                    item["printed"][at] = (printed[0], printed[1], self.columns)
                    if item["parts"][at].get("p"):   # words the page wraps itself: only the copy kept as text has a width
                        item["plain"][at] = plain
                    elif drawn != item["parts"][at]["h"]:
                        item["parts"][at] = {**item["parts"][at], "h": drawn}
                        item["plain"][at] = plain
                        changed = True
                if changed:
                    self._tell_item(item)

    def _new_item(self, kind: str, fill: str = "") -> dict:
        self._count += 1
        item = {"n": self._count, "kind": kind, "parts": [], "plain": [], "printed": [], "open": False, "fill": fill, "fold": 0, "data": None}
        self._items.append(item)
        return item

    def _tell_item(self, item: dict) -> None:
        shown = {"n": item["n"], "kind": item["kind"], "parts": list(item["parts"]), "fill": item["fill"], "fold": item["fold"], "data": item["data"]}
        with self.hub.lock:
            items = self.hub.state["items"]
            at = next((i for i in range(len(items) - 1, -1, -1) if items[i]["n"] == shown["n"]), None)   # nearly always the last
            if at is None:
                items.append(shown)
            else:
                items[at] = shown
            self.hub.tell({"t": "item", "item": shown})

    def print_detail(self, markup: str) -> None:
        self._printed((markup,), {}, True)

    def clear(self, started: bool) -> None:
        with self._lock:
            self.started = started
            self._items = []
            self._preview = self._preview_sent = ""
            with self.hub.lock:
                self.hub.state["items"] = []
                self.hub.state["preview"] = ""
                self.hub.tell({"t": "clear"})

    def offer(self, requests: list[str]) -> None:
        if not requests:
            return
        with self._lock:
            for request in requests:
                label = request.rstrip() + (" ..." if request != request.rstrip() else "")
                item = self._new_item("starter", fill=request)
                item["parts"].append({"h": html.escape(label), "d": False})
                item["printed"].append(None)
                self._tell_item(item)

    def show_card(self, kind: str, data: dict) -> bool:
        """What the page draws itself. An approval's card waits for the question that follows it; the files a
        request saved and a tip each become an item of the conversation with buttons of their own, and a chart one
        the page draws in shapes (drawChart)."""
        clean = core.term.visible_controls
        with self._lock:
            if self._hush is not None:
                return False
            if kind == "approval":
                self._card = {"head": clean(str(data.get("head", ""))), "said": clean(str(data.get("said", ""))),
                              "cells": [[clean(str(part)) for part in cell[:3]] for cell in data.get("cells") or []],
                              "lines": [[str(mark), clean(str(line))] for mark, line in data.get("lines") or []],
                              "counts": list(data.get("counts") or [0, 0]), "more": int(data.get("more") or 0),
                              "cells_more": int(data.get("cells_more") or 0),
                              "details": clean(str(data.get("details", "")))[:CARD_DETAIL_CHARS]}
                return True
            if kind in ("saved", "tip", "error", "chart"):
                item = self._new_item(kind)
                if kind == "error":   # what went wrong, in words, with the request it stopped: the page offers to send it again
                    data = {"head": clean(str(data.get("head", ""))), "text": clean(str(data.get("text", ""))), "request": str(data.get("request", ""))[:SENT_LIMIT]}
                item["data"] = data["data"] if kind == "chart" else data   # a chart: what the page draws its shapes from
                item["plain"].append("Saved: " + ", ".join(f["name"] for f in data["files"]) + "\n" if kind == "saved"
                                     else data["head"] + "\n" + data["text"] + "\n" if kind == "error"
                                     else "\n" + data["text"] + "\n\n" if kind == "chart" else "Tip: " + data["text"] + "\n")
                item["printed"].append(None)
                item["parts"].append({"h": "", "d": False})
                self._tell_item(item)
                return True
        return False

    def take_unshown(self) -> bool:
        with self._lock:
            unshown, self._unshown = self._unshown, False
            return unshown

    def _end_hush(self, replay: bool) -> None:
        """A button's command that stays on its screen is over, or has a question to ask. Over: what it said goes
        to the page as one short note for the screen the button is on. A question: what it said so far goes into
        the conversation after all, where the question is asked."""
        with self._lock:
            held, self._hush = self._hush, None
        if held is None:
            return
        if replay:
            for objects, kwargs, detail in held:
                self._printed(objects, kwargs, detail)
            return
        said = []
        for objects, kwargs, detail in held:
            if not detail:
                try:
                    said.append(self._drawn(objects, kwargs)[1])
                except Exception:
                    pass
        text = " ".join(" ".join(said).split())
        if self._lists and len(text) > DID_CHARS:
            text = ""   # a list made for the conversation (the drafts): the screen the button is on draws it itself
        elif len(text) > DID_CHARS:   # a note, not the whole of it: up to the end of a sentence where one ends in time
            cut = text[:DID_CHARS]
            end = cut.rfind(". ")   # never at a colon: what follows one is the part that says what to do
            text = cut[:end + 1] if end > DID_CHARS // 3 else cut.rstrip() + "..."
        self.hub.tell({"t": "did", "said": text})

    def greet(self) -> bool:
        self.hub.tell({"t": "hello"})
        return True

    def _hello(self) -> str:
        """This start's animation (startup_animation), for the page as it is first served: one loaded again plays
        nothing. Called on the server's threads."""
        with self._lock:
            first, self._greeted = not self._greeted, True
        return startup_animation() if first else ""

    def _drop_starters(self) -> None:
        """The requests to start from go when the first message is sent. Called with the view's lock held."""
        if any(item["kind"] == "starter" for item in self._items):
            self._items = [item for item in self._items if item["kind"] != "starter"]
            with self.hub.lock:
                self.hub.state["items"] = [item for item in self.hub.state["items"] if item["kind"] != "starter"]
                self.hub.tell({"t": "drop", "kind": "starter"})

    def plain_text(self) -> str:
        with self._lock:
            return "".join("".join(item["plain"]) for item in self._items if item["kind"] != "starter").rstrip("\n")

    # ---- the status, the reply as it arrives, the top row ---------------------------------------------

    def _bar(self) -> dict:
        try:
            state = service.keystatus.API_STATUS["state"]
            left = service.limits.credits_left()
            percent = left[2] if left else None
            low, lower = max(service.limits.CREDIT_WARNING_LEVELS), min(service.limits.CREDIT_WARNING_LEVELS)
            tokens = security.checkpoints._TURN["tokens"]
            credits_state = "ok" if percent is None or percent > low else "warn" if percent > lower else "bad"
            # one word for the whole of it, worst first: the page shows it with a dot, and the rest behind a click
            word = (["Key problem", "bad"] if state == "locked" else ["Out of credits", "bad"] if left and left[0] <= 0
                    else ["Low credits", credits_state] if credits_state != "ok"
                    else ["Service not reached", "warn"] if state == "unreachable" else ["Key expires soon", "warn"] if state == "ok" and service.limits.key_expiry()
                    else ["Checking key", "busy"] if state == "checking" else ["Key not checked", "warn"] if state == "unknown"
                    else ["Ready", "ok"])
            return {"word": word, "folder": ui.commands._short_folder(), "project": _project_name(),
                    "model": core.models.short_model_label(core.models.MODEL) or "No model selected",
                    "tokens": ui.commands._tokens_label(tokens) if tokens else "",
                    "credits": service.limits.credits_label(short=True) if service.limits.credits_label() else "",
                    "credits_state": "ok" if percent is None or percent > low else "warn" if percent > lower else "bad",
                    "api": service.limits.api_label(),
                    # the authorization line, under the console views' rule: only on GenAI.mil's API itself (core.backend)
                    "il5": core.backend.il5_banner(len(core.backend.IL5_BANNER)).strip(),
                    "update": install.update.NOTICE["version"],   # the newer release to offer, "" for none
                    "api_state": {"ok": "warn" if service.limits.key_expiry() else "ok", "locked": "bad", "unreachable": "warn"}.get(state, ""),
                    "badges": [badge for badge, on in (("DEV", core.env.DEV_MODE), (ui.widgets.ADMIN_BADGE.strip(), security.permissions.ELEVATED),
                                                       (ui.widgets.AUTO_BADGE.strip(), security.permissions.PERMISSION_MODE == "auto")) if on]}
        except Exception:   # the top row is never worth a failed request
            return self.hub.state["bar"]

    def invalidate(self) -> None:
        self.hub.set(bar=self._bar())
        self._look()

    def set_status(self, text: str | None) -> None:
        self.hub.set(status=text and core.term.visible_controls(text), bar=self._bar())
        self._look()

    def tick(self) -> None:
        if self._preview != self._preview_sent and time.monotonic() - self._previewed >= PREVIEW_SECONDS:
            self._send_preview()

    def _send_preview(self) -> None:
        self._previewed, self._preview_sent = time.monotonic(), self._preview
        self.hub.set(preview=reply_html(self._preview) if self._preview else "")

    def set_preview(self, text: str) -> None:
        self._preview = text
        if not text:
            self._send_preview()   # taken away at once, with the print that replaces it
        else:
            self.tick()

    # ---- questions ------------------------------------------------------------------------------------

    def _ask(self, mode: str, **request):
        if self.closed:
            raise EOFError()
        self._end_hush(replay=mode != "input")
        if mode != "input":
            self._then.clear()   # the command had a question to ask: the ones after it are left for the person to ask for again
        with self._lock:
            if mode == "input" and self.queued:   # sent after read_input looked at the queue: with no one to take
                return self._next_queued()        # it later, it would wait there while Eustace waits for a message
            self._answered.clear()
            self._result, self._abort = None, False
            self._asked += 1
            self._mode = mode
            if mode == "menu" and self._card is not None:
                request["card"] = self._card
            self._card = None
            if mode == "input":
                self._turn_from = self._count
            self.hub.set(mode=mode, ask={"id": self._asked, **request}, bar=self._bar())
            self._look()
        while not self._answered.wait(0.25):
            if self.closed:
                raise EOFError()
        if isinstance(self._result, BaseException):
            raise self._result
        return self._result

    def _finish(self, result) -> None:
        """Called with the view's lock held, by whichever thread has the answer."""
        self._mode, self._result = "busy", result
        self.hub.set(mode="busy", ask=None)
        self._answered.set()

    def read_input(self, prefill: str = "") -> str:
        with self._lock:
            if self._then and not self.closed:
                text, stay = self._then.popleft()
                held = self._hush if stay else None      # one button, two commands: what both say is one note
                if not stay:
                    self._end_hush(replay=False)
                self._unshown, self._hush = True, held if held is not None else ([] if stay else None)
                self._turn_from = self._count
                return text
            if self.queued and not self.closed:
                self._end_hush(replay=False)
                return self._next_queued()
        return self._ask("input", prefill=prefill)

    def _next_queued(self) -> str:
        """The oldest message that waited its turn, as the next one read. Called with the view's lock held."""
        self._turn_from = self._count
        text = self.queued.popleft()
        self.started = self.started or not text.lstrip().startswith("/")
        self.hub.set(queued=list(self.queued))
        return text

    def ask_menu(self, question: str, options: list[tuple[str, str]], allow_view: bool = False,
                 index: int | None = None, notes: dict[str, str] | None = None) -> str | None:
        asked = ui.view._asked(question, options, notes)
        return self._ask("menu", question=asked["question"], options=[list(option) for option in asked["options"]],
                         notes=asked["notes"] or {}, index=index)

    def ask_line(self, prompt: str) -> str:
        return self._ask("line", prompt=core.term.visible_controls(prompt))

    def take_steering(self) -> list[str]:
        taken = []
        with self._lock:
            while self.queued and not self.queued[0].lstrip().startswith("/"):
                taken.append(self.queued.popleft())
            if taken:
                self.hub.set(queued=list(self.queued))
        return taken

    def unsend(self) -> None:
        with self._lock:
            back = list(self.queued)
            self.queued.clear()
            if back:
                self.hub.set(queued=[])
                self.hub.tell({"t": "box", "text": "\n".join(back)})

    def check_abort(self) -> None:
        if self._abort:
            self._abort = False
            raise KeyboardInterrupt("Aborted via ESC key")

    # ---- what the page sends: on the server's threads -------------------------------------------------

    def _from_page(self, what: str, data: dict) -> bool:
        """Takes one message from the page. False when it is not one of the page's."""
        if what == "send":
            text = data.get("text")
            if not isinstance(text, str) or not text.strip() or len(text) > SENT_LIMIT:
                return False
            text = text.replace("\r\n", "\n").replace("\r", "\n")
            with self._lock:
                if not text.lstrip().startswith("/"):
                    self._drop_starters()
                if self._mode == "input":
                    self.started = self.started or not text.lstrip().startswith("/")
                    self._finish(text)
                elif self._mode == "line":
                    self._finish(text.split("\n")[0])
                else:   # while Eustace works, or while a question with buttons is open: it waits its turn
                    self.queued.append(text)
                    self.hub.set(queued=list(self.queued))
        elif what == "do":
            # a button's command: not typed, so not shown as typed (take_unshown). With "stay" what it says is kept
            # out of the conversation and sent back as one note for the screen the button is on (_end_hush).
            text = data.get("text")
            if not isinstance(text, str) or not text.startswith("/") or "\n" in text or len(text) > SENT_LIMIT:
                return False
            with self._lock:
                if self._mode != "input":
                    self.hub.tell({"t": "did", "said": "Eustace is working. Try again when it is done."})
                    return True
                then = data.get("then") or []
                then = [then] if isinstance(then, str) else then
                if not isinstance(then, list) or len(then) > THEN_MOST or any(
                        not isinstance(t, str) or not t.startswith("/") or "\n" in t or len(t) > SENT_LIMIT for t in then):
                    return False
                stay = data.get("stay") is True
                self._then = collections.deque((t, stay) for t in then)
                self._unshown = True
                self._hush = [] if stay else None
                self._lists = data.get("lists") is True   # the command lists what the button's screen then draws: only a short answer (a failure) is a note
                self._finish(text)
        elif what == "answer":
            with self._lock:
                if self._mode != "menu" or data.get("id") != self._asked:
                    return True   # an answer to a question that is no longer open: nothing to do, and no fault
                keys = [key for key, _ in self.hub.state["ask"]["options"]]
                key = data.get("key")
                if key is not None and key not in keys:
                    return False
                self._finish(key)
        elif what == "line":
            with self._lock:
                if self._mode == "line" and data.get("id") == self._asked and isinstance(data.get("text"), str):
                    self._finish(data["text"].split("\n")[0][:SENT_LIMIT])
        elif what == "stop":
            with self._lock:
                if self._mode == "busy":
                    self._abort = True
                elif self._mode == "input":
                    pass
                elif self._mode in ("menu", "line"):
                    self._finish(None if self._mode == "menu" else "")
        elif what == "key":
            # a new API key from the box in Settings. Not a typed command: a command is kept in the list of what was
            # sent and can be written down, and a key must be in neither. Tried on the service on a thread of its
            # own (it can take ten seconds); what came of it goes back as a note.
            key = data.get("key")
            if not isinstance(key, str) or not key.strip() or len(key) > KEY_LIMIT:
                return False
            with self._lock:
                if self._mode != "input" or self._key_busy:
                    self.hub.tell({"t": "did", "said": "Eustace is working. Try again when it is done.", "ok": False, "box": "key"})
                    return True
                self._key_busy = True

            def work():
                done = False
                try:
                    done, said = core.key.replace_api_key(key)
                except Exception as e:
                    said = f"The key could not be replaced ({type(e).__name__}). The key you had is still in use."
                finally:
                    self._key_busy = False
                self.invalidate()
                self.hub.tell({"t": "did", "said": said, "ok": bool(done), "box": "key"})
            threading.Thread(target=work, name="eustace-new-key", daemon=True).start()
        elif what == "service":
            # another AI service from the box in Settings: its address and its key, as one message and never a command
            url, key = data.get("url"), data.get("key")
            if not isinstance(url, str) or not url.strip() or len(url) > 2048 or not isinstance(key, str) or len(key) > KEY_LIMIT:
                return False
            with self._lock:
                if self._mode != "input" or self._key_busy:
                    self.hub.tell({"t": "did", "said": "Eustace is working. Try again when it is done.", "ok": False, "box": "service", "field": "key"})
                    return True
                self._key_busy = True

            def work():
                done = False
                try:
                    done, said = core.key.replace_service(url, key)
                except Exception as e:
                    said = f"The service could not be changed ({type(e).__name__}). Eustace is still using {core.backend.BACKEND_NAME}."
                finally:
                    self._key_busy = False
                self.invalidate()
                # a refusal is shown under the field it is about: the key, or else the address
                self.hub.tell({"t": "did", "said": said, "ok": bool(done), "box": "service",
                               "field": getattr(said, "field", "") or "address"})
            threading.Thread(target=work, name="eustace-new-service", daemon=True).start()
        elif what == "unqueue":   # Take back: what waits goes back into the box
            self.unsend()
        elif what == "size":
            number = lambda value: isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < 100_000
            columns = data.get("columns")
            if number(columns):
                before, self.columns = self.columns, int(min(max(columns, COLUMN_RANGE[0]), COLUMN_RANGE[1]))
                if self.columns != before:
                    self._redraw_soon()
            if number(data.get("width")) and number(data.get("height")):
                self.pixels = (int(data["width"]), int(data["height"]))
            if isinstance(data.get("side"), bool):
                self.side = data["side"]
            self._look()
        elif what == "pane":
            return self._pane_asked(data)
        elif what == "keep":   # the side column as the person left it, for the next start
            self.hub.state["kept"] = kept_side(data)
        elif what == "todo":
            # a click on an item of the user's list ticks it, or opens it again: it names the item and what it is to become
            n, done = data.get("n"), data.get("done")
            items = toolset.todo.todo_items()
            if not isinstance(n, int) or isinstance(n, bool) or not isinstance(done, bool) or not 1 <= n <= len(items):
                return False
            if bool(items[n - 1]["done"]) != done:
                made, said = toolset.todo.change_todos("done" if done else "reopen", numbers=[n])
                if made:
                    toolset.todo._show_todo_change(said, undoable=True)
            self._look()
        elif what == "later":   # the bar's Later: that release is not offered again
            if data.get("version") == install.update.NOTICE["version"]:
                install.update._put_off_update()
            self.invalidate()
        elif what == "bye":
            with self.hub.lock:
                self.hub.said_bye = True
        else:
            return False
        return True

    def _pane_asked(self, data: dict) -> bool:
        """What the page asks of the preview pane: another sheet or slide ("tab"), the first thing the request
        changed ("change"), the pane put away ("off") or put away and brought back by turns ("toggle"), or one of the request's files shown ("show": which list,
        its place there and its name, so a list that moved on meanwhile shows nothing rather than another file)."""
        pane = ui.preview.PANE
        if isinstance(data.get("tab"), int) and not isinstance(data["tab"], bool):
            pane.go(data["tab"])
        elif data.get("change") is True:
            if pane.state is not None and pane.state["shot"] is not None and pane.state["changed"]:
                pane.to_change()
            self._jumps += 1
        elif data.get("off") is True or data.get("toggle") is True:
            ui.preview.set_wanted(not ui.preview.preview_wanted() if data.get("toggle") else False)
        elif isinstance(data.get("show"), dict):
            show = data["show"]
            using, changed = _request_files()
            paths = using if show.get("list") == "using" else [path for path, _ in changed] if show.get("list") == "changed" else None
            at = show.get("at")
            if paths is None or not isinstance(at, int) or isinstance(at, bool) or not 0 <= at < len(paths):
                return False
            if _file_name(paths[at]) == show.get("name") and ui.preview.kind_of(paths[at]) is not None:
                ui.preview.set_wanted(True)
                ui.preview.watch(os.path.abspath(paths[at]))
        else:
            return False
        self._look()
        return True

    # ---- running --------------------------------------------------------------------------------------

    def close(self) -> None:
        self.closed = True
        self.hub.set(ended=True, mode="busy", ask=None, status=None)

    def go_to(self, url: str) -> None:
        """Sends the window to another page: the update screen, which stays up while this Eustace ends."""
        self.hub.set(go=url)

    def _handed_over(self) -> bool:
        """After an update the update screen is still in the window. Eustace leaves its address where that screen
        reads it (EUSTACE_WINDOW_HANDOFF names the file) and the page comes here, so the window stays one. True
        when the page came; False when no screen is waiting or it did not come, and a window is opened as ever."""
        note = os.environ.pop("EUSTACE_WINDOW_HANDOFF", "")
        if not note:
            return False
        try:
            with open(note, "w", encoding="utf-8") as f:
                f.write(self.server.url)
        except OSError:
            return False
        return self.hub.connected.wait(HANDOFF_SECONDS)

    def _worker(self, work) -> None:
        try:
            toolset.com.co_initialize()   # Outlook's COM objects live on this thread
        except Exception:
            pass
        try:
            work()
        except BaseException as e:
            self.error = e
        finally:
            self.close()

    def run(self, work) -> None:
        try:
            self.server = _Server(self)
        except OSError as e:
            raise NoWindow(f"This PC did not give Eustace a local port: {e}") from e
        serving = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
        serving.start()
        ended = False
        try:
            self.hub.set(commands=[list(row) for row in TYPED_MENU if row[0] in ui.tips.COMMANDS], bar=self._bar(),
                         start="home" if _starts_on_home() else "talk")
            if not self._handed_over():
                self.launch(self.server.url)
            if not self.hub.connected.wait(CONNECT_SECONDS):
                raise NoWindow(f"The window did not show within {CONNECT_SECONDS:.0f} seconds.")
            _console_note("Eustace is open in its own window. Close that window to end it.")
            _console_window(_SW_HIDE)
            install.update.WINDOW = (self.go_to, find_edge() or "")   # an update from here on uses this window
            ui.preview.FEED.wake = self._look
            threading.Thread(target=self._watch_preview, name="eustace-window-preview", daemon=True).start()
            self._thread = threading.Thread(target=self._worker, args=(work,), daemon=True)
            self._thread.start()
            while self._thread.is_alive():
                try:
                    self._thread.join(0.25)
                except KeyboardInterrupt:   # Ctrl+C in the console Eustace was started from
                    self._abort = True
                if self.hub.window_closed():
                    break
            if self._thread.is_alive():   # the window was closed: whatever waits or works is let go
                self.closed, self._abort = True, True
                with self._lock:
                    self._result = EOFError()
                    self._answered.set()
                self._thread.join(timeout=5)
            else:
                time.sleep(0.3)   # the page's last lines are on their way
            ended = True
        finally:
            self.closed = True
            ui.preview.FEED.wake = lambda: None
            install.update.WINDOW = None
            # the console comes back only for something to read there: after an ordinary end it would flash and go
            if not ended or not isinstance(self.error, (type(None), SystemExit, ui.commands._Quit, EOFError)):
                _console_window(_SW_SHOW)
            self.server.shutdown()
            self.server.server_close()


def _project_name() -> str:
    """The name of the project the working folder is in, or ""."""
    try:
        folder = agent.projects.project_of(os.getcwd())
        return agent.projects.project_name(folder) if folder else ""
    except Exception:
        return ""


def _console_note(text: str) -> None:
    """A line in the console Eustace was started from, which the view does not draw on."""
    try:
        out = sys.__stdout__
        if out is not None:
            out.write(text + "\n")
            out.flush()
    except Exception:
        pass


# ---- the page ---------------------------------------------------------------------------------------

PAGE = r"""<!doctype html>
<html lang="en" data-hello="__HELLO__"><head><meta charset="utf-8"><title>Eustace</title>
<link rel="icon" href="data:image/x-icon;base64,__ICON__">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{--ground:#1e2024;--panel:#272a2f;--raised:#30333a;--line:#3b3f47;--text:#c8cad1;--strong:#e6e7eb;--dim:#989ba6;--quiet:#737884;
--blue:#7fb2dc;--cyan:#79bcc6;--green:#8cc496;--yellow:#d6c07a;--red:#e08c8c;--magenta:#c3a3d4;--on-blue:#12212d;color-scheme:dark;
--c1:#338ced;--c2:#e76624;--c3:#00a888;--c4:#d28e05;--c5:#e24d8b;--c6:#0aac23;--c7:#9887ef;--c8:#eb6263}
@media (prefers-color-scheme:light){:root{--ground:#f7f6f3;--panel:#eceae4;--raised:#ffffff;--line:#cdcac2;--text:#33333a;--strong:#111114;
--dim:#63636c;--quiet:#8b8a92;--blue:#1d6fb3;--cyan:#0f7684;--green:#2f7d3b;--yellow:#8a6a00;--red:#c0392b;--magenta:#7d4e9e;--on-blue:#ffffff;color-scheme:light;
--c1:#257de0;--c2:#f47230;--c3:#00b894;--c4:#f2a600;--c5:#ee7fac;--c6:#008a17;--c7:#6a4ce2;--c8:#ec4647}}
*{box-sizing:border-box}
html,body{height:100%;margin:0}
body{background:var(--ground);color:var(--text);font:15px/1.5 "Segoe UI Variable Text","Segoe UI",system-ui,-apple-system,sans-serif;
overflow:hidden;display:flex;flex-direction:column}
button{font:inherit;color:inherit;background:none;border:1px solid var(--line);border-radius:8px;padding:5px 12px;cursor:pointer}
button:hover{border-color:var(--dim);background:var(--raised)}
button:focus-visible,textarea:focus-visible,input:focus-visible,[tabindex]:focus-visible{outline:2px solid var(--blue);outline-offset:2px}
button.main{background:var(--blue);border-color:var(--blue);color:var(--on-blue);font-weight:600}
button.main:hover{filter:brightness(1.08);background:var(--blue)}
button[disabled]{opacity:.45;cursor:default}
code,pre,.mono{font-family:"Cascadia Mono","Cascadia Code",Consolas,ui-monospace,monospace;font-size:13.5px}
a{color:var(--blue)}
::selection{background:color-mix(in srgb,var(--blue) 40%,transparent)}
::-webkit-scrollbar{width:11px;height:11px}::-webkit-scrollbar-thumb{background:var(--line);border-radius:6px;border:2px solid var(--ground)}
::-webkit-scrollbar-thumb:hover{background:var(--dim)}::-webkit-scrollbar-corner{background:transparent}

#il5{display:none;flex:none;text-align:center;font-weight:700;letter-spacing:.04em;padding:2px 12px;white-space:nowrap;overflow:hidden;
color:#ffffff;background:#007a33}
#il5.on{display:block}
#update{display:none;flex:none;align-items:center;justify-content:center;gap:10px;padding:5px 12px;white-space:nowrap;
background:color-mix(in srgb,var(--green) 16%,var(--panel));border-bottom:1px solid color-mix(in srgb,var(--green) 45%,transparent);color:var(--strong)}
#update.on{display:flex}
#update button{padding:2px 12px}
#update .main{background:var(--green);border-color:var(--green);color:var(--ground);font-weight:600}
#update button:disabled{opacity:.5;cursor:default}
#top{position:relative;display:flex;align-items:stretch;gap:3px;padding:0 12px;background:var(--panel);border-bottom:1px solid var(--line);white-space:nowrap}
#top .name{display:flex;align-items:center;gap:6px;color:var(--strong);margin-right:10px}
canvas{image-rendering:pixelated}
#tabs{display:flex;gap:2px}
#top button{border:0;border-radius:0;padding:11px 11px 9px;color:var(--dim);border-bottom:2px solid transparent;background:none}
#top button:hover{color:var(--strong);background:none}
#top button.on{color:var(--strong);font-weight:600;border-bottom-color:var(--blue)}
#morewrap{position:relative;display:flex}
#moremenu,#statepanel{position:absolute;top:calc(100% + 4px);z-index:12;background:var(--raised);border:1px solid var(--line);border-radius:10px;
box-shadow:0 6px 24px rgba(0,0,0,.35);padding:4px}
#moremenu{left:0;min-width:150px;display:flex;flex-direction:column}
#moremenu[hidden],#statepanel[hidden]{display:none}
#top #moremenu button{text-align:left;border-radius:6px;border:0;padding:6px 12px;color:var(--text);font-weight:400}
#top #moremenu button:hover,#top #moremenu button.on{background:var(--panel);color:var(--strong)}
#gap{flex:1 1 auto;min-width:8px}
#badges{display:flex;gap:8px;align-items:center;font-size:13px;color:var(--yellow);font-weight:700}
#top #state{display:flex;align-items:center;gap:8px;color:var(--text);min-width:0;flex:0 1 auto}
#state i{width:9px;height:9px;border-radius:50%;background:var(--green);flex:none}
#state.warn i{background:var(--yellow)}#state.bad i{background:var(--red)}#state.busy i{background:var(--blue)}
#state b{color:var(--strong);font-weight:600;overflow:hidden;text-overflow:ellipsis;min-width:0}
#state b.off,#word.off{display:none}
#state span{flex:none}
#statepanel{right:12px;width:min(380px,calc(100vw - 24px));padding:10px 14px;white-space:normal;display:grid;grid-template-columns:auto minmax(0,1fr);gap:4px 14px;font-size:13px}
#statepanel span{color:var(--dim)}
#statepanel div{overflow-wrap:anywhere;color:var(--text)}
#statepanel .warn{color:var(--yellow)}#statepanel .bad{color:var(--red)}#statepanel .ok{color:var(--green)}
#strip{display:flex;gap:6px;align-items:center;padding:6px 12px;border-bottom:1px solid var(--line);font-size:13px;flex:none}
body.home #strip{display:none}
#strip button{padding:3px 10px;border-radius:999px;color:var(--text)}
#strip .gap{flex:1 1 auto}
#strip button[aria-pressed=true]{background:color-mix(in srgb,var(--blue) 18%,transparent);border-color:var(--blue);color:var(--strong)}
#strip button[aria-pressed]::before{content:"";display:inline-block;width:7px;height:7px;border-radius:50%;border:1px solid var(--dim);margin-right:6px}
#strip button[aria-pressed=true]::before{background:var(--blue);border-color:var(--blue)}
.said{flex:1 1 100%;margin:6px 0 2px;font-size:13px;line-height:1.4;color:var(--dim);overflow-wrap:anywhere;text-align:left}
.said.bad{color:var(--red)}
.row+.said{margin:-2px 0 0;padding:0 14px 10px}
.askbox .said{margin:6px 0 0}
#foot>.said{margin:0 2px 6px}
#working{display:none;flex:none;align-items:center;gap:10px;width:100%;text-align:left;border:0;border-top:1px solid var(--line);border-radius:0;padding:6px 14px;color:var(--dim);background:var(--panel)}
body.home.busy #working{display:flex}
#working canvas{color:var(--blue);margin:-7px 0 3px}
#working span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
#working small{margin-left:auto;color:var(--blue);flex:none}

#work{flex:1 1 auto;min-height:0;display:flex}
#left{flex:1 1 auto;min-width:0;min-height:0;display:flex;flex-direction:column}
#divider{display:none;flex:0 0 7px;margin:0 -3px;z-index:3;cursor:col-resize;border-left:3px solid transparent;border-right:3px solid transparent;
background:var(--line);background-clip:padding-box}
#divider:hover,#divider.drag{background:var(--blue);background-clip:padding-box}
#side{display:none;flex:0 0 auto;width:var(--side-width,300px);min-width:240px;max-width:calc(100% - 420px);flex-direction:column;min-height:0;background:var(--panel)}
body.pane #side{width:var(--pane-width,46%);min-width:340px}
body.side:not(.home) #side{display:flex}
body.side:not(.home) #divider{display:block}
#pane{display:none;flex:1 1 0;min-height:0;flex-direction:column;background:var(--ground);border-bottom:1px solid var(--line)}
body.pane #pane{display:flex}
#panehead{display:flex;gap:8px;align-items:center;padding:7px 10px 6px 12px;white-space:nowrap;flex:none}
#panehead small{color:var(--dim);font-size:.75em;letter-spacing:.08em}
#panename{color:var(--strong);font-weight:600;overflow:hidden;text-overflow:ellipsis;flex:1 1 auto;min-width:40px}
#panehead button{padding:1px 9px;font-size:.88em;flex:none}
#panesaid{color:var(--green);border-color:color-mix(in srgb,var(--green) 45%,transparent)}
#panesaid[disabled]{opacity:1;border-color:transparent;padding:1px 0}
#panetabs{display:flex;gap:4px;align-items:center;padding:0 10px 6px 12px;flex:none;overflow-x:auto;white-space:nowrap;font-size:.9em}
#panetabs:empty{display:none}
#panetabs button{padding:1px 10px;flex:none;color:var(--dim)}
#panetabs button.on{color:var(--strong);background:var(--raised);border-color:var(--blue)}
#panetabs button.chg{color:var(--green)}
#panetabs span{color:var(--strong);font-weight:600;padding:0 4px}
#panetabs small{color:var(--dim);margin-left:8px}
#panebody{flex:1 1 auto;min-height:0;overflow:auto;position:relative}
#panefoot{flex:none;color:var(--dim);font-size:.85em;padding:4px 12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;border-top:1px solid var(--line)}
#panefoot:empty{display:none}
.panesay{color:var(--dim);padding:14px}
.panesay.bad{color:var(--yellow)}
table.grid{border-collapse:separate;border-spacing:0;table-layout:fixed;font-size:13px;line-height:20px;font-variant-numeric:tabular-nums}
table.grid td,table.grid th{height:21px;padding:0 5px;border-right:1px solid var(--line);border-bottom:1px solid var(--line);white-space:nowrap;overflow:hidden;
text-overflow:ellipsis;text-align:left;font-weight:400}
table.grid th{background:var(--panel);color:var(--dim);position:sticky;z-index:1;text-align:center;font-size:12px}
table.grid thead th{top:0;z-index:2}
table.grid th:first-child{left:0;z-index:2;text-align:right}
table.grid thead th:first-child{z-index:4}
table.grid tr.frozen td,table.grid tr.frozen th{top:var(--top)}
table.grid tr.frozen td{position:sticky;z-index:1;background:var(--ground);color:var(--strong)}
table.grid tr.frozen th{z-index:3}
table.grid td.past{border-color:transparent}
table.grid td.r{text-align:right}
table.grid td.b{font-weight:700;color:var(--strong)}
table.grid td.f{color:var(--dim);font-style:italic}
table.grid td.chg,.chg{background:color-mix(in srgb,var(--green) 24%,var(--ground));color:var(--strong)}
table.grid td.chg{box-shadow:inset 0 0 0 1px var(--green)}
.slidewrap{padding:12px}
.slide{position:relative;width:100%;margin:0 auto;background:var(--raised);border:1px solid var(--line);border-radius:4px;overflow:hidden;container-type:inline-size}
.shape{position:absolute;overflow:hidden;font-size:3.1cqw;line-height:1.25;color:var(--text);padding:.3cqw .6cqw;border:1px solid transparent}
.shape.title{font-size:4.8cqw;font-weight:700;color:var(--strong)}
.shape.subtitle{font-size:3.3cqw;color:var(--dim)}
.shape.centered{text-align:center}
.shape.all{border-color:var(--green);background:color-mix(in srgb,var(--green) 14%,transparent)}
.shape.picture,.shape.chart{border:1px dashed var(--line);color:var(--dim);display:flex;flex-direction:column;justify-content:center;align-items:center;text-align:center}
.shape p,.loose p{margin:0 0 .2em}
.shape p.chg,.loose p.chg{border-radius:3px}
.shape table,.loose table{border-collapse:collapse;width:100%;table-layout:fixed}
.shape.table{font-size:2.4cqw}
.shape td,.loose td{border:1px solid var(--line);padding:0 .4em;overflow:hidden;text-overflow:ellipsis;vertical-align:top}
.shape tr:first-child td{font-weight:600;color:var(--strong)}
.loose{margin-top:10px;font-size:.92em}
.loose h6,.slidenotes h6{margin:10px 0 4px;color:var(--dim);font-size:.8em;letter-spacing:.06em;text-transform:uppercase;font-weight:600}
.slidenotes{color:var(--dim);font-size:.92em;white-space:pre-wrap;overflow-wrap:anywhere}
.doc{padding:14px 18px;max-width:760px;overflow-wrap:anywhere}
.doc p{margin:0 0 8px;padding:0 4px;border-radius:3px}
.doc .title{font-size:1.4em;font-weight:700;color:var(--strong)}
.doc .h1{font-size:1.2em;font-weight:700;color:var(--strong);margin-top:14px}
.doc .h2{font-size:1.08em;font-weight:700;color:var(--blue);margin-top:10px}
.doc .h3{font-weight:700;color:var(--strong)}
.doc .bullet{padding-left:22px;text-indent:-14px}
.doc .table{font-family:"Cascadia Mono",Consolas,ui-monospace,monospace;font-size:12.5px;margin-bottom:2px;color:var(--text)}
#panel{flex:0 1 auto;max-height:45%;min-height:0;overflow-y:auto;padding:4px 0 12px}
body:not(.pane) #panel{flex:1 1 auto;max-height:none}
#panel:empty{display:none}
#panel section{padding:8px 12px 0}
#panel h5{margin:0 0 4px;font-size:.75em;letter-spacing:.08em;color:var(--dim);font-weight:600;cursor:pointer;user-select:none;display:flex;gap:6px}
#panel h5 b{color:var(--text);font-weight:600}
#panel h5::after{content:"\25be";margin-left:auto;opacity:.6}
#panel section.folded h5::after{content:"\25b8"}
#panel section.folded>:not(h5){display:none}
#panel .meter{height:4px;border-radius:2px;background:var(--line);margin:2px 0 6px;overflow:hidden}
#panel .meter i{display:block;height:100%;background:var(--blue)}
#panel .meter.done i{background:var(--green)}
.entry{display:grid;grid-template-columns:20px minmax(0,1fr);gap:0 4px;padding:1px 0;font-size:.93em;line-height:1.35;width:100%;text-align:left;border:0;border-radius:4px;background:none}
.entry>i{font-style:normal;text-align:center;color:var(--dim)}
.entry>span{overflow-wrap:anywhere;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.entry.done>i{color:var(--green)}.entry.done>span,.entry.todo>span{color:var(--dim)}
.entry.now>i{color:var(--blue)}.entry.now>span{color:var(--strong)}
.entry.mine>i{color:var(--blue);font-weight:600}
button.entry{padding:1px 0;cursor:pointer}
button.entry:hover{background:var(--raised)}
.entry small{color:var(--dim);margin-left:6px}
#panel .more{color:var(--dim);font-size:.88em;padding-left:24px}
#panel .note{margin:0 0 8px}
#panel .note b{display:block;color:var(--blue);font-weight:600;font-size:.93em}
#panel .note div{white-space:pre-wrap;overflow-wrap:anywhere;font-size:.93em}

/* a chart drawn in shapes (drawChart): the series colors are --c1 to --c8, one set for each theme; text is never in a series' color */
.item.chart{margin:12px 0 14px;font-family:"Segoe UI Variable Text","Segoe UI",system-ui,-apple-system,sans-serif}
.item.chart h5{margin:0 0 8px;color:var(--strong);font-size:15px;font-weight:600}
.viz svg{display:block;max-width:100%;height:auto;overflow:visible}
.viz text{font-family:"Segoe UI Variable Text","Segoe UI",system-ui,-apple-system,sans-serif;fill:var(--text);font-size:12px}
.viz .lab{font-size:12.5px}
.viz .val{fill:var(--strong);font-variant-numeric:tabular-nums}
.viz .val.small{font-size:11px}
.viz .ax{fill:var(--dim);font-size:11px;font-variant-numeric:tabular-nums}
.viz .grid{stroke:var(--line);stroke-width:1;opacity:.7}
.viz .base{stroke:var(--quiet);stroke-width:1}
.viz .row{stroke:var(--line);stroke-width:1;opacity:.4}
.viz .mark{stroke:var(--dim);stroke-width:1.5;stroke-dasharray:6 4}
.viz .line{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.viz .dot{stroke:var(--ground);stroke-width:2}
#panel .viz .dot{stroke:var(--panel)}
.viz .hit{fill:transparent}
.viz .hit:hover{fill:color-mix(in srgb,var(--text) 7%,transparent)}
.viz .in{fill:#fff;font-size:12px;font-weight:600}
.viz .in.dark{fill:#0b0b0b}
.viz .in.tiny{font-size:11px}
.viz .val.big{font-size:16px;font-weight:600}
.viz .area{stroke:none}
.viz .link{stroke:var(--dim);stroke-width:1;stroke-dasharray:2 2}
.viz .legend{display:flex;flex-wrap:wrap;gap:4px 16px;margin-top:8px;font-size:12.5px;color:var(--text)}
.viz .legend i,.viz .parts i{display:inline-block;width:10px;height:10px;border-radius:2px;background:var(--c);margin-right:6px}
.viz .legend i.line{height:3px;width:14px;border-radius:2px;vertical-align:middle}
.viz .legend i.dot{border-radius:50%}
.viz .parts{border-collapse:collapse;margin-top:8px;font-size:13px;color:var(--text)}
.viz .parts td{padding:2px 16px 2px 0}
.viz .parts .n{text-align:right;font-variant-numeric:tabular-nums;color:var(--strong)}
.viz .parts .sum td{color:var(--dim);border-top:1px solid var(--line)}
.viz .left{color:var(--dim);font-size:12.5px;margin-top:5px}
.viz .numbers{margin-top:6px;font-size:12.5px;color:var(--dim)}
.viz .numbers summary{cursor:pointer;width:max-content}
.viz .numbers table{border-collapse:collapse;margin:6px 0 2px;color:var(--text);font-variant-numeric:tabular-nums}
.viz .numbers th,.viz .numbers td{padding:2px 14px 2px 0;text-align:right;font-weight:400;border-bottom:1px solid color-mix(in srgb,var(--line) 60%,transparent)}
.viz .numbers th:first-child{text-align:left;color:var(--dim)}
.viz .numbers tr:first-child th{color:var(--dim)}
.viz.small .parts{font-size:12.5px}
#panel .note .viz{margin-top:4px}
#scroll{flex:1 1 auto;overflow-y:auto;overflow-x:hidden;padding:18px 0 8px}
#talk,#foot{width:min(940px,calc(100% - 36px));margin:0 auto}
.item{margin:0}
.item pre{margin:0;white-space:pre;overflow-x:auto;line-height:1.25}
.item.reply{margin:10px 0 12px;color:var(--text)}
.reply>:first-child{margin-top:0}.reply>:last-child{margin-bottom:0}
.reply h1,.reply h2,.reply h3,.reply h4{color:var(--strong);margin:14px 0 6px;line-height:1.3}
.reply h1{font-size:1.25em}.reply h2{font-size:1.15em}.reply h3,.reply h4{font-size:1.02em}
.reply p{margin:8px 0}.reply ul,.reply ol{margin:8px 0;padding-left:24px}.reply li{margin:2px 0}
.reply code{background:var(--raised);border:1px solid var(--line);border-radius:5px;padding:0 4px}
.reply pre{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:10px 12px;overflow-x:auto}
.reply pre code{background:none;border:0;padding:0}
.reply table{border-collapse:collapse;margin:10px 0;display:block;overflow-x:auto;max-width:100%}
.reply th,.reply td{border:1px solid var(--line);padding:5px 10px;text-align:left;vertical-align:top}
.reply th{background:var(--panel);color:var(--strong)}
.reply blockquote{margin:8px 0;padding:2px 12px;border-left:3px solid var(--line);color:var(--dim)}
.reply hr{border:0;border-top:1px solid var(--line);margin:14px 0}
.item.tool pre:first-child{color:var(--dim)}
body.tech .item.tool pre:first-child{cursor:pointer}
body.tech .item.tool pre:first-child:hover{color:var(--text)}
.item pre.p{font-family:"Segoe UI Variable Text","Segoe UI",system-ui,-apple-system,sans-serif;font-size:15px;line-height:1.45;white-space:pre-wrap;overflow-wrap:anywhere;overflow-x:visible}
.item .d{display:none;color:var(--dim)}
body.tech .item.open .d,body.details.tech .item .d,body.details .item .d.r{display:block}
.item.tool pre:first-child,.item.summary pre,.item.you,.item.saved,.item.tip{font-family:"Segoe UI Variable Text","Segoe UI",system-ui,-apple-system,sans-serif;font-size:15px}
.item.folded{display:none}
.item.folded.show,body.details .item.folded{display:block}
.item.summary{margin:6px 0 4px}
.item.summary button{border:0;padding:2px 8px;color:var(--dim);font-size:13px;border-radius:6px}
.item.summary button:hover{color:var(--text)}
.item.you .when{float:right;margin:2px 0 0 14px;color:var(--dim);font-size:12px;font-weight:400}
.item.you{margin:14px 0 8px;padding:8px 12px;background:var(--panel);border-left:3px solid var(--blue);border-radius:0 8px 8px 0;color:var(--strong);white-space:pre-wrap;overflow-wrap:anywhere}
.item.saved{margin:10px 0;border:1px solid color-mix(in srgb,var(--green) 55%,var(--line));border-radius:12px;background:var(--panel);padding:8px 12px}
.item.saved h6{margin:0 0 4px;font-size:13px;color:var(--green);font-weight:600;display:flex;align-items:center;gap:8px}
.item.saved h6 button{margin-left:auto}
.savedfile{display:flex;gap:8px;align-items:center;padding:3px 0}
.savedfile b{color:var(--strong);font-weight:600;overflow-wrap:anywhere;flex:0 1 auto;min-width:0}
.savedfile small{color:var(--dim);font-size:13px;margin-right:auto;flex:1 1 0;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.savedfile button{flex:none}
.forgood{color:var(--dim);font-size:13px;margin:2px 0 6px}.forgood button{display:block;margin-top:4px;padding:2px 10px;font-size:13px}
.savedfile.dim{color:var(--dim);font-size:13px;opacity:1}
.item.saved button{padding:1px 10px;font-size:13px}
.item.saved.old button{display:none}
.item.error{margin:10px 0;border:1px solid color-mix(in srgb,var(--red) 55%,var(--line));border-radius:12px;background:var(--panel);padding:8px 12px;font-family:"Segoe UI Variable Text","Segoe UI",system-ui,-apple-system,sans-serif;font-size:15px}
.item.error h6{margin:0 0 4px;font-size:13px;color:var(--red);font-weight:600}
.item.error p{margin:0 0 6px;color:var(--strong);white-space:pre-wrap;overflow-wrap:anywhere}
.item.error button{padding:1px 10px;font-size:13px}
.item.error.old button{display:none}
.item.tip{margin:8px 0;color:var(--dim);font-size:13px}
.item.tip button{border:0;padding:0 4px;color:var(--blue);font-size:13px}
.item.starter{margin:6px 0}
.item.starter button{text-align:left;white-space:normal;color:var(--cyan);background:var(--panel)}
#preview{opacity:.92}
.c0{color:var(--panel)}.c1,.c9{color:var(--red)}.c2,.c10{color:var(--green)}.c3,.c11{color:var(--yellow)}.c4,.c12{color:var(--blue)}
.c5,.c13{color:var(--magenta)}.c6,.c14{color:var(--cyan)}.c7{color:var(--text)}.c8{color:var(--dim)}.c15{color:var(--strong)}
.b0{background:var(--panel)}.b1,.b9{background:color-mix(in srgb,var(--red) 30%,transparent)}.b2,.b10{background:color-mix(in srgb,var(--green) 26%,transparent)}
.b3,.b11{background:color-mix(in srgb,var(--yellow) 26%,transparent)}.b4,.b12{background:color-mix(in srgb,var(--blue) 30%,transparent)}
.b5,.b13{background:color-mix(in srgb,var(--magenta) 30%,transparent)}.b6,.b14{background:color-mix(in srgb,var(--cyan) 26%,transparent)}
.b7,.b15{background:var(--raised)}.b8{background:var(--line)}
.bold{font-weight:700}
.dim{opacity:.72}.italic{font-style:italic}.under{text-decoration:underline}.strike{text-decoration:line-through}

#home{display:none;flex:1 1 auto;overflow-y:auto;padding:22px 0 14px}
body.home #home{display:block}
body.home #scroll{display:none}
#homein{width:min(1400px,calc(100% - 36px));margin:0 auto;padding-bottom:110px}
#homein h1{font-size:24px;line-height:1.25;color:var(--strong);margin:0 0 4px}
#homein .sub{color:var(--dim);margin-bottom:18px;font-size:13px}
#homein h1.hello{font-size:13px;line-height:1.5;font-weight:400;color:var(--dim);margin:0 0 12px}
.cols{display:grid;grid-template-columns:minmax(0,5fr) minmax(0,6fr);gap:16px;align-items:start}
.cols.due{grid-template-columns:minmax(0,6fr) minmax(0,5fr)}
@media (max-width:900px){.cols,.cols.due{grid-template-columns:1fr}}
.pane h2{font-size:16px;color:var(--strong);margin:0 0 8px;font-weight:600}
.group{border:1px solid var(--line);border-radius:12px;background:var(--panel);margin-bottom:14px;overflow:hidden}
.group h3{margin:0;padding:8px 14px;font-size:15px;color:var(--strong);border-bottom:1px solid var(--line);display:flex;gap:8px;align-items:baseline}
.group h3 small{color:var(--dim);font-weight:400;font-size:13px}
.row{display:block;width:100%;text-align:left;border:0;border-radius:0;border-top:1px solid var(--line);padding:8px 14px;background:none}
.group h3+.row{border-top:0}
button.row:hover{background:var(--raised);border-color:var(--line)}
.row .what{color:var(--strong);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.row .more{color:var(--dim);font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.row .code{color:var(--dim);font-size:13px;margin-left:8px}
.count{display:inline-block;font-size:13px;border-radius:999px;padding:0 8px;border:1px solid var(--line);color:var(--dim);margin-left:6px;white-space:nowrap}
.count.late{border-color:var(--red);color:var(--red)}.count.soon{border-color:var(--yellow);color:var(--yellow)}
.showall{display:block;width:100%;border:0;border-top:1px solid var(--line);border-radius:0;padding:6px 14px;text-align:left;color:var(--blue);font-size:13px}
.blank{border:1px dashed var(--line);border-radius:12px;padding:28px 24px;text-align:center;margin:8px 0 14px}
.blank h3{margin:0 0 6px;font-size:16px;color:var(--strong)}
.blank p{margin:0 0 14px;color:var(--dim)}
.proj .go{visibility:hidden;font-size:13px;padding:1px 10px;grid-row:1 / 3;grid-column:4;align-self:center}
.proj:hover .go,.proj:focus-within .go{visibility:visible}
.dash{display:grid;grid-template-columns:minmax(0,5fr) minmax(0,6fr);gap:16px;margin-bottom:16px}
@media (max-width:900px){.dash{grid-template-columns:1fr}}
.card{border:1px solid var(--line);border-radius:14px;background:var(--panel);padding:16px 18px;min-width:0}
.card>h2{margin:0 0 10px;font-size:13px;font-weight:600;color:var(--dim);letter-spacing:.06em;text-transform:uppercase;display:flex;gap:12px;align-items:baseline}
.card>h2 span{margin-left:auto;font-weight:400;letter-spacing:0;text-transform:none;display:flex;gap:14px;flex-wrap:wrap;justify-content:flex-end}
.first{display:flex;flex-direction:column;border-color:color-mix(in srgb,var(--blue) 45%,var(--line));background:color-mix(in srgb,var(--blue) 7%,var(--panel))}
.first.overdue{border-color:color-mix(in srgb,var(--red) 45%,var(--line));background:color-mix(in srgb,var(--red) 7%,var(--panel))}
.first .task{font-size:24px;line-height:1.25;font-weight:600;color:var(--strong);margin:2px 0 8px;overflow-wrap:anywhere}
.first .meta{color:var(--text);display:flex;gap:6px 10px;flex-wrap:wrap;align-items:center;margin-bottom:14px}
.first .meta span:not(:last-child):not(.tag)::after{content:"\00b7";margin-left:10px;color:var(--dim);font-weight:400}
.first .say{color:var(--text);margin:-6px 0 14px}
.first button:not(.main):hover{background:color-mix(in srgb,var(--strong) 9%,transparent)}
.tag{display:inline-flex;align-items:center;gap:6px;font-size:13px;font-weight:600;border-radius:999px;padding:1px 10px;white-space:nowrap;color:var(--strong);
background:color-mix(in srgb,var(--c,var(--quiet)) 22%,transparent);border:1px solid color-mix(in srgb,var(--c,var(--quiet)) 55%,transparent)}
.tag::before{content:"";width:7px;height:7px;border-radius:50%;background:var(--c,var(--quiet))}
.tag.late{--c:var(--red)}.tag.soon{--c:var(--yellow)}.tag.fine{--c:var(--green)}.tag.next{--c:var(--blue)}
.first .acts{display:flex;gap:8px;margin-bottom:14px}
.then{margin-top:auto;border-top:1px solid color-mix(in srgb,var(--line) 70%,transparent);padding-top:8px}
.then h4{margin:0 0 2px;font-size:13px;font-weight:600;color:var(--dim)}
.then button{display:flex;align-items:baseline;gap:10px;width:100%;text-align:left;border:0;border-radius:6px;padding:3px 6px;margin:0 -6px;width:calc(100% + 12px)}
.then button span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:0 1 auto;min-width:0}
.then button small{color:var(--dim);font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;flex:1 1 0;min-width:104px;text-align:right}
.tiles{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin-bottom:14px}
.tile{display:block;text-align:left;border:1px solid var(--line);border-radius:10px;background:var(--ground);padding:8px 12px;min-width:0}
.tile b{display:flex;align-items:center;gap:8px;font-size:28px;line-height:1.15;font-weight:600;color:var(--strong)}
.tile b i{width:8px;height:8px;border-radius:50%;background:var(--c,transparent);flex:none}
.tile span{display:block;color:var(--dim);font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tile.none b{color:var(--dim);font-weight:400}
.tile:disabled{cursor:default;opacity:1}
.tile.on{border-color:var(--blue);box-shadow:inset 0 0 0 1px var(--blue)}
.key{display:inline-flex;align-items:center;gap:6px;color:var(--dim);font-size:13px;white-space:nowrap}
.key i{width:10px;height:10px;border-radius:3px;background:var(--c);flex:none}
.key i.hollow{background:none;border:1.5px solid var(--c);box-sizing:border-box}
.cols14{display:grid;grid-template-columns:repeat(var(--n,14),minmax(0,1fr));align-items:end;height:112px;border-bottom:1px solid var(--line)}
.col14{display:flex;flex-direction:column;align-items:center;justify-content:flex-end;gap:2px;height:100%;min-width:0;cursor:default}
button.col14{border:0;border-radius:0;padding:0;background:none;font:inherit;cursor:pointer}
button.col14:hover{background:color-mix(in srgb,var(--raised) 55%,transparent)}
button.col14:hover i{filter:brightness(1.15)}
button.col14:focus-visible{outline-offset:-2px}
.col14.on{background:color-mix(in srgb,var(--raised) 80%,transparent);box-shadow:inset 0 -3px 0 var(--strong)}
.col14 em{font-style:normal;font-size:12px;color:var(--text);line-height:1.2;font-variant-numeric:tabular-nums}
.col14 i{display:block;width:min(24px,62%);background:var(--c)}
.col14 i:first-of-type{border-radius:4px 4px 0 0}
.days14{display:grid;grid-template-columns:repeat(var(--n,14),minmax(0,1fr));margin-top:4px;font-size:12px;color:var(--dim);text-align:center;line-height:1.3;font-variant-numeric:tabular-nums}
.days14 div.off{opacity:.85}
.days14 div.now,.days14 div.on{color:var(--strong);font-weight:600}
.days14 div.on{text-decoration:underline;text-underline-offset:3px}
.col14.late{border-right:1px dashed var(--line);cursor:pointer}
.col14 i.cut{background:linear-gradient(var(--c) 0 8px,transparent 8px 11px,var(--c) 11px)}
.days14 div.late{color:var(--red);font-weight:600}
.days14 small{display:block;font-size:11px}
.chartnone{grid-column:1/-1;align-self:center;text-align:center;color:var(--dim);font-size:13px}
.plan{margin-bottom:16px;padding-bottom:8px}
.planrow{display:grid;grid-template-columns:300px minmax(0,1fr) 104px;gap:0 16px;align-items:center;border-top:1px solid color-mix(in srgb,var(--line) 70%,transparent);padding:7px 0;cursor:pointer;position:relative}
.planrow:hover{background:color-mix(in srgb,var(--raised) 60%,transparent)}
.planhead{display:grid;grid-template-columns:300px minmax(0,1fr) 104px;gap:0 16px;font-size:12px;color:var(--dim);position:sticky;top:-22px;z-index:3;background:var(--panel)}
.planname{min-width:0}
.planname .l1{display:flex;align-items:center;gap:0;min-width:0}
.planname .name{color:var(--strong);font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.planname .more{color:var(--dim);font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding-left:18px}
.planname .count{margin:0 6px 0 0}
.track{position:relative;min-width:0}
.track .lane{position:relative;height:10px;margin:2px 0}
.track .none{color:var(--dim);font-size:13px;display:flex;gap:10px;align-items:center}
.track .none span{background:var(--panel);position:relative;z-index:1;padding-right:8px}
.planrow:hover .track .none span{background:none}
.track .none button{padding:1px 10px;font-size:13px}
.bar{position:absolute;top:0;height:10px;border-radius:3px;background:color-mix(in srgb,var(--dim) 50%,var(--quiet));min-width:6px;box-shadow:0 0 0 1px var(--panel)}
.bar.now{background:var(--blue)}.bar.planned{background:var(--panel);border:1.5px solid var(--blue);box-sizing:border-box}.bar.late{background:var(--red)}
.bar.over{background:repeating-linear-gradient(135deg,color-mix(in srgb,var(--red) 80%,var(--panel)) 0 3px,color-mix(in srgb,var(--red) 30%,var(--panel)) 3px 6px);border-radius:0 3px 3px 0;min-width:0;box-shadow:none}
.bar.more{background:repeating-linear-gradient(90deg,var(--dim) 0 5px,transparent 5px 8px);box-shadow:none}
.bar.cutl{border-top-left-radius:0;border-bottom-left-radius:0}.bar.cutr{border-top-right-radius:0;border-bottom-right-radius:0}
.bar.cutl::before,.bar.cutr::after{content:"";position:absolute;top:50%;margin-top:-4px;border:4px solid transparent}
.bar.cutl::before{right:100%;margin-right:2px;border-left:0;border-right:5px solid var(--dim)}.bar.cutr::after{left:100%;margin-left:2px;border-right:0;border-left:5px solid var(--dim)}
.bar:hover{filter:brightness(1.2)}
.axis{position:relative;height:18px}
.axis span{position:absolute;top:0;white-space:nowrap;padding-left:5px;border-left:1px solid var(--line);height:18px}
.axis span.today{border-left:0;padding:0 6px;transform:translateX(-50%);color:var(--strong);font-weight:600;background:var(--panel);z-index:1}
.grid,.todayline{position:absolute;top:0;bottom:0;width:0;border-left:1px solid color-mix(in srgb,var(--line) 70%,transparent);pointer-events:none}
.todayline{border-left:1.5px dashed var(--dim)}
.planbody{position:relative}
.planlines{position:absolute;left:316px;right:120px;top:0;bottom:0;pointer-events:none}
.planrow .go{justify-self:end;visibility:hidden;font-size:13px;padding:1px 10px;background:var(--raised);white-space:nowrap}
.planrow:hover .go,.planrow:focus-within .go{visibility:visible}
@media (max-width:900px){.planrow,.planhead{grid-template-columns:200px minmax(0,1fr)}.planlines{left:216px;right:0}.planrow .go{display:none}}
.solo{padding:8px 14px 10px;border-bottom:1px solid var(--line)}
.solo .planhead,.solo .planrow{grid-template-columns:minmax(0,1fr)}
.solo .planhead{position:static}
.solo .planrow{cursor:default;border-top:0;padding:6px 0}
.solo .planrow:hover{background:none}
.solo .planlines{left:0;right:0}
.solo .keys{display:flex;gap:14px;flex-wrap:wrap;margin-top:6px}
.tabs{display:flex;gap:4px;flex-wrap:wrap;margin:-2px 0 8px}
.tabs button{border-color:transparent;border-radius:999px;padding:2px 12px;color:var(--dim)}
.tabs button small{margin-left:6px;color:var(--dim)}
.tabs button.on{background:var(--raised);border-color:var(--line);color:var(--strong);font-weight:600}
.oneday{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:0 0 8px;color:var(--strong);font-weight:600}
.oneday button{padding:2px 12px;border-radius:999px;color:var(--text);font-weight:400}
.card .row{padding-left:0;padding-right:0;border-top-color:color-mix(in srgb,var(--line) 70%,transparent)}
.card button.row:hover{background:color-mix(in srgb,var(--raised) 60%,transparent)}
.card .showall{padding-left:0}
.card .empty{padding:10px 0}
#tip{position:fixed;z-index:20;display:none;max-width:320px;background:var(--raised);border:1px solid var(--line);border-radius:8px;padding:6px 10px;font-size:13px;color:var(--text);
box-shadow:0 6px 24px rgba(0,0,0,.3);pointer-events:none;white-space:pre-line}
#tip b{display:block;color:var(--strong);font-weight:600}
.asks{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:0}
.asks>div{padding:7px 14px;border-top:1px solid var(--line)}
.asks>div:nth-child(-n+2){border-top:0}
.asks .say{display:flex;justify-content:flex-end;align-items:center}
.asks small{display:block;color:var(--dim);font-size:13px}
.mode{display:grid;grid-template-columns:1fr 1fr;gap:10px;padding:12px 14px}
.mode button{text-align:left;padding:10px 12px;border-radius:10px;white-space:normal;display:flex;flex-direction:column;justify-content:flex-start}
.mode button b{display:flex;align-items:center;gap:8px;color:var(--strong);font-weight:600}
.mode button b::before{content:"";width:12px;height:12px;border-radius:50%;border:1.5px solid var(--dim);flex:none}
.mode button[aria-checked=true]{border-color:var(--blue);background:color-mix(in srgb,var(--blue) 10%,transparent)}
.mode button[aria-checked=true] b::before{border-color:var(--blue);background:radial-gradient(var(--blue) 0 45%,transparent 50%)}
.mode button span{display:block;color:var(--dim);font-size:13px;margin-top:2px}
.place{padding:10px 14px;border-top:1px solid var(--line)}
.group h3+.place{border-top:0}
.place .where{display:flex;gap:8px;align-items:baseline;color:var(--strong);font-weight:600;overflow-wrap:anywhere}
.place .where small{color:var(--dim);font-weight:400;font-size:13px;white-space:nowrap}
.place .may{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px}
.may span{display:inline-flex;align-items:center;gap:2px;border:1px solid var(--line);border-radius:999px;padding:0 2px 0 10px;font-size:13px;background:var(--ground)}
.may span button{border:0;border-radius:50%;width:20px;height:20px;padding:0;line-height:1;color:var(--dim);font-size:15px}
.may span button:hover{color:var(--strong);background:var(--raised)}
.cmdrow{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:12px;align-items:center}
.cmdrow code{display:block;white-space:pre-wrap;overflow-wrap:anywhere;color:var(--strong);background:var(--ground);border:1px solid var(--line);border-radius:6px;padding:3px 8px;margin-top:3px;max-height:4.6em;overflow:auto}
.cmdrow button{padding:2px 10px;font-size:13px}
.seg{display:inline-flex;border:1px solid var(--line);border-radius:8px;overflow:hidden}
.seg button{border:0;border-radius:0;padding:5px 12px}
.seg button.on{background:var(--raised);color:var(--strong);font-weight:600}
.switch{position:relative;flex:none;width:40px;height:22px;border-radius:999px;border:1px solid var(--line);background:var(--ground);padding:0}
.switch::after{content:"";position:absolute;left:2px;top:2px;width:16px;height:16px;border-radius:50%;background:var(--dim);transition:left .12s}
.switch[aria-checked=true]{background:var(--blue);border-color:var(--blue)}
.switch[aria-checked=true]::after{left:20px;background:var(--on-blue)}
.setrow select{font:inherit;color:inherit;background:var(--ground);border:1px solid var(--line);border-radius:8px;padding:4px 8px;max-width:260px}
details.fold{border:1px solid var(--line);border-radius:12px;background:var(--panel);margin-bottom:14px;overflow:hidden}
details.fold summary{padding:9px 14px;cursor:pointer;color:var(--strong);font-weight:600}
details.fold[open] summary{border-bottom:1px solid var(--line)}
.keys{display:grid;grid-template-columns:auto minmax(0,1fr);gap:4px 16px;padding:10px 14px;font-size:13px}
.keys b{color:var(--strong);font-weight:600;white-space:nowrap}
.keys span{color:var(--text)}
.try{display:grid;grid-template-columns:minmax(0,1fr);gap:0}
.try .what{white-space:normal}
.hint{position:relative;display:inline-block}
.hint>button{width:22px;height:22px;padding:0;border-radius:50%;font-size:13px;color:var(--dim)}
.hint>div{display:none;position:absolute;right:0;top:calc(100% + 6px);width:300px;z-index:8;background:var(--raised);border:1px solid var(--line);border-radius:10px;padding:10px 12px;
font-size:13px;color:var(--text);white-space:normal;box-shadow:0 6px 24px rgba(0,0,0,.35);text-align:left}
.hint.on>div{display:block}
.chip{display:inline-block;font-size:13px;border-radius:999px;padding:0 9px;border:1px solid var(--line);color:var(--text);white-space:nowrap;max-width:100%;overflow:hidden;text-overflow:ellipsis;vertical-align:bottom}
.setrow{display:flex;gap:12px;align-items:center;justify-content:space-between}
.setrow>div{min-width:0;overflow-wrap:anywhere}
.setrow button{flex:0 0 auto}
.setrow .more{white-space:normal}
.setrow .pair{display:flex;gap:8px;flex:0 0 auto}
.askbox{background:var(--raised);color:var(--text);border:1px solid var(--line);border-radius:12px;padding:18px 20px;width:min(440px,calc(100vw - 40px));box-shadow:0 12px 40px rgba(0,0,0,.35)}
.askbox::backdrop{background:rgba(0,0,0,.4)}
.askbox h2{margin:0 0 6px;font-size:16px;color:var(--strong)}
.askbox p{margin:0 0 12px;color:var(--dim);font-size:13px}
.askbox input,.askbox select{width:100%;font:inherit;color:inherit;background:var(--ground);border:1px solid var(--line);border-radius:8px;padding:6px 10px}
.askbox label{display:block;font-size:13px;color:var(--dim);margin:10px 0 4px}
.askbox .keyrow{display:flex;justify-content:flex-end;gap:8px;margin-top:14px}
.skillrow{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,3fr);gap:12px;align-items:center;cursor:text}
.skillrow input{font:inherit;color:var(--strong);background:var(--ground);border:1px solid var(--line);border-radius:8px;padding:5px 10px;width:100%}
.skillrow .more{white-space:normal}
.stack{display:flex;flex-direction:column;gap:16px;min-width:0}
.card.mail h4{margin:10px 0 2px;font-size:14px;font-weight:600;color:var(--strong);display:flex;gap:8px;align-items:baseline}
.card.mail h2+h4{margin-top:0}
.card.mail h4 small{color:var(--dim);font-weight:400;font-size:13px}
.filedrow{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 10px;align-items:center}
.filedrow>button{font-size:13px;padding:1px 10px;white-space:nowrap}
.filedrow .acts{grid-column:1 / -1;display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.filedrow .acts button{font-size:13px;padding:2px 10px}
.filedrow select{font:inherit;font-size:13px;color:inherit;background:var(--ground);border:1px solid var(--line);border-radius:8px;padding:3px 6px;min-width:0;max-width:100%;flex:1 1 160px}
.askrow{display:block}
.askrow .acts{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-top:6px}
.askrow .what{white-space:normal;overflow-wrap:anywhere}
.askrow .acts button{padding:2px 9px;font-size:.9em;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.late{color:var(--red)}.soon{color:var(--yellow)}.fine{color:var(--green)}
.tag.late,.tag.soon,.tag.fine{color:var(--strong)}
body.people #homein{width:min(1500px,calc(100% - 36px))}
.pseg{display:inline-flex;border:1px solid var(--line);border-radius:8px;overflow:hidden}
.pseg button{border:0;border-radius:0;padding:5px 12px}
.pseg button.on{background:var(--raised);color:var(--strong);font-weight:600}
#pfind{font:inherit;color:inherit;background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:5px 10px;width:180px}
.pcount{color:var(--dim);margin-left:auto}
.ppl{display:grid;grid-template-columns:minmax(0,1fr) 372px;gap:18px;align-items:start}
@media (max-width:900px){.ppl{grid-template-columns:minmax(0,1fr)}}
.porg{border:1px solid var(--line);border-radius:12px;background:var(--panel);margin-bottom:14px;padding:10px 12px 12px}
.porg h3{margin:0 0 8px;font-size:16px;color:var(--strong);display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}
.porg h3 small,.pbox h4 small{color:var(--dim);font-weight:400;letter-spacing:0;text-transform:none}
.poffices{display:grid;grid-template-columns:repeat(auto-fill,minmax(232px,1fr));gap:12px 10px;align-items:start}
.pbox{min-width:0;grid-column:span var(--span,1)}
.pbox h4{margin:0 0 6px;font-size:.78em;letter-spacing:.07em;text-transform:uppercase;color:var(--dim);display:flex;gap:8px;align-items:baseline;flex-wrap:wrap;overflow-wrap:anywhere}
.pcards{display:grid;gap:6px 10px;grid-template-columns:repeat(var(--span,1),minmax(0,1fr))}
.porg>.pbox .pcards{grid-template-columns:repeat(auto-fill,minmax(232px,1fr))}
.porg h3 .plink{font-size:.8em;font-weight:400}
.porg h3 input,.pside input.pjoin{font:inherit;color:inherit;background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:5px 10px}
.porg h3 input{font-size:.9em;font-weight:400;width:min(320px,100%)}
.porg h3 button:not(.plink){font-size:.8em;font-weight:400;padding:3px 10px}
.pitem[role=button]{cursor:pointer}
.pitem[role=button]:hover{border-color:var(--dim)}
.palso{display:flex;gap:14px;flex-wrap:wrap;margin-top:10px}
.ppick{display:block;width:100%;text-align:left;margin-bottom:6px}
.ppick small{color:var(--dim);margin-left:8px}
.pside input.pjoin{width:100%;margin-bottom:8px}
.pcard{display:block;width:100%;text-align:left;background:var(--raised);border:1px solid var(--line);border-radius:8px;padding:7px 10px;min-width:0}
.pcard:hover{border-color:var(--dim)}
.pcard.rev{border-style:dashed;border-color:var(--yellow)}
.pcard.me{border-color:var(--blue)}
.pcard.on{outline:2px solid var(--blue);outline-offset:1px}
body.people .sub .hint>div{left:0;right:auto}
.ptop{display:flex;gap:6px;align-items:baseline;justify-content:space-between}
.pname{color:var(--strong);font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.pbadge{flex:0 0 auto;font-size:.78em;border-radius:999px;padding:0 7px;border:1px solid var(--line);color:var(--dim)}
.pbadge.you{background:var(--blue);border-color:var(--blue);color:var(--on-blue);font-weight:600}
.pbadge.wait{border-color:var(--red);color:var(--red)}
.pbadge.rev{border-color:var(--yellow);color:var(--yellow);border-style:dashed}
.ptitle,.pmore{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pmore{color:var(--dim)}
.pmore{font-size:.88em}
.pside{position:sticky;top:0;max-height:calc(100vh - 230px);overflow-y:auto;scrollbar-gutter:stable;border:1px solid var(--line);border-radius:12px;background:var(--panel);padding:14px;min-width:0;overflow-wrap:anywhere}
.pside h2{margin:0 0 2px;font-size:1.2em;color:var(--strong)}
.pside h4{margin:14px 0 6px;font-size:.78em;letter-spacing:.07em;text-transform:uppercase;color:var(--dim)}
.pnote{border:1px dashed var(--yellow);border-radius:10px;padding:8px 10px;margin-bottom:12px}
.pdo{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.pfield{display:grid;grid-template-columns:78px minmax(0,1fr);gap:8px;align-items:baseline;padding:3px 0}
.pform input{font:inherit;color:inherit;background:var(--ground);border:1px solid var(--line);border-radius:6px;padding:3px 8px;min-width:0;width:100%}
.pitem .code{color:var(--dim);font-size:13px;margin-left:8px}
.plabel{color:var(--dim)}
.pvalue small{color:var(--dim)}
.plink{border:0;padding:0 2px;color:var(--blue);font-size:.9em}
.plink:hover{text-decoration:underline;background:none}
.pitem{border:1px solid var(--line);border-radius:8px;padding:6px 10px;margin-bottom:6px;background:var(--raised)}
.pitem .what{color:var(--strong)}
.pitem .more,.pside>.more{color:var(--dim);font-size:.9em}
.pacts{display:flex;gap:8px;flex-wrap:wrap;margin:14px -14px -14px;padding:10px 14px 14px;position:sticky;bottom:-14px;background:var(--panel);border-top:1px solid var(--line)}
.pacts button{padding:4px 10px;font-size:.94em}
.pproj{padding:2px 0;display:flex;gap:12px;justify-content:space-between;align-items:baseline}
.pproj small{flex:0 0 auto;max-width:55%;text-align:right}
.pproj small,.pside h4 small{color:var(--dim);letter-spacing:0;text-transform:none;font-weight:400}
.pout{color:var(--dim);margin:4px 2px 14px;display:flex;gap:8px;flex-wrap:wrap;align-items:baseline}
.empty{color:var(--dim);padding:10px 14px}
.dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:8px;background:var(--dim);flex:0 0 auto}
.dot.RED{background:var(--red)}.dot.AMBER,.dot.YELLOW{background:var(--yellow)}.dot.GREEN{background:var(--green)}
.proj{display:grid;grid-template-columns:auto minmax(0,1fr) auto auto;gap:2px 4px;align-items:baseline;cursor:pointer}
.proj:hover{background:var(--raised)}
.proj .next{margin-left:10px}
.proj .name{color:var(--strong);font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.proj .when{color:var(--dim);font-size:.9em;white-space:nowrap}
.proj .more{grid-column:2 / 4;grid-row:2}
.here{color:var(--blue);font-size:.85em;margin-left:8px;font-weight:400}
#back{margin-bottom:12px}
.head{display:flex;align-items:center;gap:12px;margin-bottom:4px;flex-wrap:wrap}
.head h1{margin:0}
table.plain{border-collapse:collapse;width:100%}
table.plain th,table.plain td{text-align:left;padding:6px 14px;border-top:1px solid var(--line);vertical-align:top}
table.plain th{color:var(--dim);font-weight:600;font-size:.88em;border-top:0}
table.plain td.n{white-space:nowrap}
table.plain td.when{min-width:9.5em}
table.plain td.late small{display:block;font-size:13px}
table.plain tr[data-example]{cursor:pointer}
table.plain tr[data-example]:hover td,table.plain tr[data-example]:focus-visible td{background:color-mix(in srgb,var(--raised) 60%,transparent)}
#home:focus{outline:none}
#map{display:none;flex:1 1 auto;min-height:0;grid-template-columns:minmax(0,1fr) 380px;grid-template-rows:auto minmax(0,1fr)}
body.map #map{display:grid}
body.map #home{display:none}
@media (max-width:860px){#map{grid-template-columns:minmax(0,1fr) 300px}}
#mapbar{grid-column:1 / 3;display:flex;gap:8px;align-items:center;padding:8px 14px;border-bottom:1px solid var(--line);font-size:13px;white-space:nowrap;min-width:0}
#mapbar>*{flex:none}
#mapprojects{display:flex;gap:6px;overflow-x:auto;flex:0 1 auto;min-width:60px;scrollbar-width:none}
#map.none{grid-template-columns:minmax(0,1fr);grid-template-rows:minmax(0,1fr)}
#map.none #mapbar,#map.none #mappanel,#map.none #mapzoom{display:none}
#mapempty .blank{max-width:520px;border:0}
#mapempty .cost{font-size:12.5px;margin:12px 0 0}
#mapempty .peek{display:block;margin:14px auto 0;background:none;border:0;color:var(--dim);text-decoration:underline;cursor:pointer;font:inherit;font-size:12.5px}
.beta{margin-left:6px;padding:1px 5px;border:1px solid var(--line);border-radius:8px;font-size:10px;font-weight:600;letter-spacing:.04em;text-transform:uppercase;color:var(--dim);vertical-align:1px}
.kinds{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0 12px}
.kinds button{font-size:13px;padding:1px 10px;border-radius:999px;border-color:color-mix(in srgb,var(--c,var(--line)) 60%,var(--line))}
.kinds button.on{background:var(--raised);border-color:var(--c,var(--blue));color:var(--strong);font-weight:600}
.kinds small{color:var(--dim)}
#mapbar button{padding:3px 10px;display:inline-flex;align-items:center;gap:6px}
#mapprojects button[aria-pressed=false]{opacity:.5}
#mapbar button.on{background:var(--raised);border-color:var(--blue);color:var(--strong)}
#mapbar button i{width:9px;height:9px;border-radius:50%;background:var(--c)}
#mapbar button small{color:var(--dim)}
#mapbar input{font:inherit;color:inherit;background:var(--ground);border:1px solid var(--line);border-radius:8px;padding:3px 10px;width:150px}
#mapcount{color:var(--dim);margin-left:auto;overflow:hidden;text-overflow:ellipsis;flex:0 1 auto !important;min-width:0}
#mapview{position:relative;overflow:hidden;cursor:grab;touch-action:none;user-select:none;background:var(--ground)}
#mapview.drag{cursor:grabbing}
#stage{position:absolute;left:0;top:0;transform-origin:0 0}
#stage.glide{transition:transform .45s ease}
@media (prefers-reduced-motion:reduce){#stage.glide{transition:none}}
#lines{position:absolute;left:0;top:0;pointer-events:none;overflow:visible}
#lines path{fill:none;stroke:var(--c);stroke-width:1.6;opacity:.4;vector-effect:non-scaling-stroke}
#lines circle{fill:var(--c);opacity:.6}
#lines .on{opacity:1;stroke-width:2.8}
#stage.focus #lines :not(.on){opacity:.08}
.cell{position:absolute;width:164px;height:84px;border:1px solid var(--line);border-left:4px solid var(--c);border-radius:8px;background:var(--panel);
padding:5px 8px;text-align:left;overflow:hidden;font-size:12.5px;line-height:1.3;display:block;transition:opacity .2s}
.cell:hover{background:var(--raised);border-color:var(--dim);border-left-color:var(--c)}
.cell .k{color:var(--dim);font-size:11px;display:flex;justify-content:space-between;gap:6px;white-space:nowrap}
.cell b{display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden;color:var(--strong);font-weight:600;white-space:normal;overflow-wrap:anywhere}
.cell .flag{background:var(--red);color:var(--ground);border-radius:8px;padding:0 6px;font-weight:700}
.cell .flag.soft{background:var(--yellow)}
.cell.dim{opacity:.2}
.cell.sel{border-color:var(--blue);box-shadow:0 0 0 2px var(--blue)}
.cell.ring{border-color:var(--strong)}
#stage.far .cell{background:var(--c);border-color:var(--c);opacity:.5}
#stage.far .cell.has{opacity:1;box-shadow:inset 0 0 0 11px var(--strong)}
#stage.far .cell.dim{opacity:.1}
#stage.far .cell>*{visibility:hidden}
#mapnote{position:absolute;left:12px;bottom:10px;color:var(--dim);font-size:12.5px;pointer-events:none;max-width:70%;background:var(--panel);border-radius:8px;padding:2px 10px}
#mapnote:empty{display:none}
#mapempty{position:absolute;inset:0;display:none;align-items:center;justify-content:center;text-align:center;color:var(--dim);padding:30px}
#mapempty.on{display:flex}
#mapzoom{position:absolute;right:12px;bottom:10px;display:flex;gap:4px}
#mapzoom button{background:var(--panel);padding:2px 10px}
#mappanel{overflow-y:auto;border-left:1px solid var(--line);padding:14px;background:var(--ground)}
#mappanel h4{margin:0 0 2px;color:var(--strong);font-size:1.05em}
#mappanel h6{margin:14px 0 6px;color:var(--dim);font-size:.82em;letter-spacing:.06em;text-transform:uppercase;font-weight:600}
#mappanel .sub{color:var(--dim);font-size:.9em;margin-bottom:12px}
.find{border:1px solid var(--line);border-left:4px solid var(--c);border-radius:10px;background:var(--panel);padding:9px 12px;margin-bottom:10px;cursor:pointer}
.find.on{border-color:var(--c);background:var(--raised)}
.find.still{cursor:default}
.find .tag{color:var(--c);font-size:.8em;font-weight:700;letter-spacing:.04em;text-transform:uppercase;display:flex;justify-content:space-between;gap:2px 8px;flex-wrap:wrap}
.find .tag span{color:var(--dim);font-weight:400;text-transform:none;letter-spacing:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.find button.title{display:block;border:0;padding:0;background:none;color:var(--strong);font-weight:600;text-align:left;margin:2px 0;white-space:normal}
.find>button.main{margin-top:8px}
.find>button.resolve{margin:8px 0 0 6px}
.find>.factlines+button.resolve,.find>.factrows+button.resolve{margin-left:0}
.find .settle{margin-top:10px;padding-top:10px;border-top:1px solid var(--line);cursor:default}
.find .settle textarea{display:block;width:100%;box-sizing:border-box;resize:vertical;margin-bottom:8px;padding:7px 9px;border:1px solid var(--line);border-radius:8px;background:var(--ground);color:var(--text);font:inherit}
.find .settle button{margin-right:6px}
.find .settle small{display:block;margin-top:8px;color:var(--dim)}
.find p{margin:4px 0 6px;font-size:.92em;overflow-wrap:anywhere;max-height:12em;overflow:hidden}
.factlines{display:flex;flex-direction:column;gap:5px;margin-top:8px}
.factlines button{display:block;text-align:left;border-left:3px solid var(--c);padding:3px 8px;white-space:normal;font-size:.9em}
.factlines small{display:block;color:var(--dim);font-size:.88em;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.factlines .more{color:var(--dim);font-size:.85em}
.chips{display:flex;flex-wrap:wrap;gap:5px}
.chips button{font-size:.82em;padding:1px 8px;border-left:3px solid var(--c);max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.find .task{margin-top:8px;padding-top:8px;border-top:1px solid var(--line);font-size:.92em}
.find .task i{display:block;color:var(--dim);font-style:normal;font-size:.85em}
.find .task button{margin-top:6px}
.factrows{display:grid;grid-template-columns:auto minmax(0,1fr);gap:3px 10px;font-size:.92em;margin:8px 0}
.factrows span{color:var(--dim);white-space:nowrap}
.factrows div{overflow-wrap:anywhere}
.unread{border:1px dashed var(--line);border-radius:10px;padding:8px 12px;margin-bottom:10px;font-size:.92em;color:var(--dim)}
.unread button{margin-top:6px;display:block}
#foot{padding:4px 0 12px;flex:0 0 auto}
body.home #foot{display:none}
#status{display:none;align-items:center;gap:10px;color:var(--dim);padding:4px 2px 8px}
#status.on{display:flex}
#status canvas{color:var(--blue);margin:-7px 0 3px}
#queued div{color:var(--dim);padding:0 2px 6px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#queued span{color:var(--text)}
#queued button.link{border:0;padding:0 2px 6px;color:var(--blue);font-size:13px}
#card{display:none;border:1px solid var(--yellow);border-radius:12px;padding:14px 16px;margin:0 0 10px;background:var(--panel)}
#card.on{display:block;max-height:calc(100vh - 250px);overflow-y:auto}
#card.approval #choices{position:sticky;bottom:-14px;z-index:1;background:var(--panel);padding:8px 0 14px;margin-bottom:-14px}
#note:empty{display:none}
#question{white-space:pre-wrap;color:var(--strong);font-weight:600;margin-bottom:10px}
#choices{display:flex;flex-direction:column;align-items:flex-start;gap:8px}
#card.approval #choices{flex-direction:row;flex-wrap:wrap;align-items:center}
#cardbody:empty,#cardmore:empty,#card.approval #note:empty{display:none}
#card.approval #note{min-height:0;font-size:13px}
#cardbody{margin-bottom:12px}
#cardbody .said{color:var(--text)}
#cardbody .fine{color:var(--dim);font-size:13px;margin-top:2px;white-space:pre-wrap}
#cardbody table{border-collapse:collapse;margin-top:10px;max-width:100%}
#cardbody th,#cardbody td{border:1px solid var(--line);padding:4px 10px;text-align:left;vertical-align:top;overflow-wrap:anywhere}
#cardbody th{color:var(--dim);font-weight:600;font-size:13px;background:var(--ground)}
#cardbody td.was{color:var(--dim);text-decoration:line-through}
#cardbody td.now{color:var(--strong);background:color-mix(in srgb,var(--green) 16%,transparent)}
#cardbody pre{margin:10px 0 0;white-space:pre-wrap;overflow-wrap:anywhere;max-height:30vh;overflow-y:auto;background:var(--ground);border:1px solid var(--line);border-radius:8px;padding:8px 10px}
#cardbody pre .del{color:var(--red)}#cardbody pre .add{color:var(--green)}
#cardmore{margin-top:12px;display:flex;flex-direction:column;gap:8px;font-size:13px;color:var(--text)}
#cardmore label{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
#cardmore select{font:inherit;color:inherit;background:var(--ground);border:1px solid var(--line);border-radius:8px;padding:2px 6px;max-width:100%}
#cardmore button.link{border:0;padding:0;color:var(--blue);align-self:flex-start}
#cardmore pre{margin:0;white-space:pre-wrap;overflow-wrap:anywhere;max-height:40vh;overflow-y:auto;background:var(--ground);border:1px solid var(--line);border-radius:8px;padding:8px 10px}
#choices button{text-align:left}
#note{color:var(--dim);margin-top:8px;min-height:1.5em;white-space:pre-wrap}
#lineask{display:none;gap:8px;align-items:center}
#lineask.on{display:flex}
#lineask input{flex:1;font:inherit;color:inherit;background:var(--ground);border:1px solid var(--line);border-radius:8px;padding:6px 10px}
#compose{position:relative;display:flex;gap:8px;align-items:flex-end;border:1px solid var(--line);border-radius:12px;background:var(--panel);padding:8px 8px 8px 14px}
#compose:focus-within{border-color:var(--blue)}
#box{flex:1;resize:none;border:0;outline:0;background:none;color:var(--strong);font:inherit;max-height:40vh;min-height:24px;padding:3px 0}
#box::placeholder{color:var(--dim)}
#suggest{display:none;position:absolute;left:8px;right:8px;bottom:calc(100% + 6px);background:var(--raised);border:1px solid var(--line);border-radius:10px;
max-height:260px;overflow-y:auto;box-shadow:0 6px 24px rgba(0,0,0,.35);z-index:5}
#suggest.on{display:block}
#suggest div{padding:5px 12px;cursor:pointer;display:flex;gap:14px}
#suggest div.at,#suggest div:hover{background:var(--panel)}
#suggest b{color:var(--cyan);font-weight:600;min-width:110px}
#suggest span{color:var(--dim);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#keys{color:var(--dim);font-size:12.5px;padding:6px 4px 0;display:flex;gap:16px}
#keys b{color:var(--text);font-weight:600}
#over{display:none;position:fixed;inset:0;background:color-mix(in srgb,var(--ground) 88%,transparent);align-items:center;justify-content:center;z-index:20;text-align:center}
#over.on{display:flex}
#hello{display:none;position:fixed;inset:0;z-index:30;background:var(--panel)}
#hello.on{display:block}
#hello.fly{background:none}
#hello canvas{position:absolute}
#over div{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:26px 34px;max-width:440px}
#over h2{margin:0 0 6px;color:var(--strong);font-size:1.15em}
#over p{margin:0;color:var(--dim)}
#ruler{position:absolute;visibility:hidden;white-space:pre}
</style></head>
<body>
<div id="il5"></div>
<div id="update"><span id="updatesays"></span><button id="updatenow" class="main" title="Closes Eustace and installs the new release in a window of its own">Update</button><button id="updatelater" title="Hides this until the next release">Later</button></div>
<div id="top">
  <span class="name" role="img" aria-label="Eustace"><canvas id="mark"></canvas><canvas id="word"></canvas></span>
  <span id="tabs"><button id="tab-home">Home</button><button id="tab-talk" class="on">Conversation</button><button id="tab-map">Connections<span class="beta" title="New, and still being tuned: check what it finds before you rely on it">Beta</span></button><button id="tab-people">People</button></span>
  <span id="morewrap"><button id="more" aria-haspopup="menu" aria-controls="moremenu" aria-expanded="false" title="Drafts, History, and Settings">More &#9662;</button>
    <div id="moremenu" role="menu" hidden><button id="tab-mail" role="menuitem">Drafts</button><button id="tab-log" role="menuitem">History</button><button id="tab-set" role="menuitem">Settings</button></div></span>
  <button id="tab-help">Help</button>
  <span id="gap"></span>
  <span id="badges"></span>
  <button id="state" aria-haspopup="true" aria-expanded="false" title="The model, the credits, the API key, and the folder"><i></i><b id="stateproject"></b><span id="stateword">Ready</span></button>
  <div id="statepanel" hidden></div>
</div>
<div id="strip">
  <button id="newtalk" title="Start a new conversation. This one is saved.">New conversation</button>
  <button id="earlier" title="Go back to a saved conversation">Earlier conversations</button>
  <span class="gap"></span>
  <button id="details" aria-pressed="false" disabled title="Nothing to show yet">Show steps</button>
  <button id="sidetoggle" aria-pressed="false" disabled title="Nothing to show yet">Side panel</button>
</div>
<div id="work"><div id="left">
<div id="home" tabindex="-1"><div id="homein"></div></div>
<div id="map">
  <div id="mapbar"><span id="mapprojects"></span><input id="mapsearch" type="search" placeholder="Find in the facts" autocomplete="off" spellcheck="false">
    <button id="maplinked" aria-pressed="false" title="Show only the facts a connection joins, large enough to read">Connected only</button>
    <button id="maprecent" aria-pressed="false" title="Show only facts from documents dated in the last 30 days">Last 30 days</button>
    <span id="mapcount"></span>
    <span class="hint"><button title="How to read the map" aria-label="How to read the map">?</button><div>Each box is one fact, from a tracker or from a document Eustace has read. Facts that share words sit near each other. A red number on a box counts its conflicts, a yellow one its other connections. Drag to move, scroll to zoom.</div></span></div>
  <div id="mapview"><div id="stage"></div><div id="mapempty"></div><div id="mapnote"></div>
    <div id="mapzoom"><button id="zoomout" title="Zoom out">&minus;</button><button id="zoomin" title="Zoom in">+</button><button id="zoomfit" title="Show the whole map">Fit</button></div></div>
  <div id="mappanel"></div>
</div>
<div id="scroll"><div id="talk" role="log" aria-live="polite"></div></div>
<div id="foot">
  <div id="status"><canvas id="bow" aria-hidden="true"></canvas><span></span></div>
  <div id="queued"></div>
  <div id="card" role="dialog" aria-labelledby="question">
    <div id="question"></div><div id="cardbody"></div><div id="choices"></div><div id="note"></div><div id="cardmore"></div>
    <div id="lineask"><input id="line" type="text" autocomplete="off" spellcheck="false"><button class="main" id="lineok">OK</button></div>
  </div>
  <div id="compose">
    <div id="suggest"></div>
    <textarea id="box" rows="1" placeholder="Ask Eustace" autocomplete="off"></textarea>
    <button id="stop" hidden>Stop</button>
    <button id="go" class="main">Send</button>
  </div>
  <div id="keys"><span><b>Enter</b> sends</span><span><b>Shift+Enter</b> new line</span><span id="keyesc" hidden><b>Esc</b> stops Eustace</span></div>
</div>
<button id="working" title="Go to the conversation"><canvas id="bow2" aria-hidden="true"></canvas><span></span><small>Show</small></button>
</div>
<div id="divider" title="Drag to make this wider or narrower; a double click puts it back"></div>
<div id="side">
  <div id="pane">
    <div id="panehead"><small>PREVIEW</small><span id="panename"></span><button id="panesaid" title="Go to what Eustace changed"></button>
      <button id="paneopen" title="Open a read-only copy in Excel, PowerPoint or Word">Open a copy</button><button id="paneoff" title="Put the preview away (/preview on brings it back)">&times;</button></div>
    <div id="panetabs"></div>
    <div id="panebody" tabindex="0"></div>
    <div id="panefoot"></div>
  </div>
  <div id="panel"></div>
</div></div>
<dialog id="keybox" class="askbox" aria-labelledby="keyhead"><form method="dialog">
  <h2 id="keyhead">Replace API key</h2>
  <label for="keyin">New API key</label><input id="keyin" type="password" autocomplete="off" spellcheck="false" required>
  <div class="keyrow"><button type="button" id="keycancel">Cancel</button><button id="keysave" class="main">Replace key</button></div>
</form></dialog>
<dialog id="svcbox" class="askbox" aria-labelledby="svchead"><form method="dialog">
  <h2 id="svchead">Change AI service</h2>
  <label for="svcpick">Service</label><select id="svcpick"></select>
  <label for="svcurl">Address</label><input id="svcurl" type="url" autocomplete="off" spellcheck="false" required>
  <label for="svckey">API key</label><input id="svckey" type="password" autocomplete="off" spellcheck="false">
  <div class="keyrow"><button type="button" id="svccancel">Cancel</button><button id="svcsave" class="main">Use this service</button></div>
</form></dialog>
<div id="tip" role="tooltip"></div>
<div id="over"><div><h2>Eustace has closed</h2><p>Your conversation is saved. You can close this window.</p></div></div>
<div id="hello" aria-hidden="true"><canvas></canvas></div>
<pre id="ruler" class="mono">0000000000</pre>
<script nonce="__NONCE__">
"use strict";
const $ = id => document.getElementById(id);
const base = location.pathname;
let S = {items: [], status: null, preview: "", mode: "busy", ask: null, queued: [], bar: {}, ended: false, commands: [], start: "talk", side: null, pane: null};
let opened = false;   // the first screen has been chosen
let shownAsk = 0, sent = [], sentAt = -1, draft = "", pick = -1, lost = false;
const GRACE = 400;   // milliseconds
const SENT_LIMIT = __SENT_LIMIT__;
let lastMode = "", readAt = "";
let filled = "";      // the request last put back into the box (/undo)
let asked = false;   // Eustace has waited for a message at least once: before that it is starting, not working

function post(what, data) {
  return fetch(base + "api/" + what, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data || {})}).catch(() => {});
}
function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
function nearEnd() { const s = $("scroll"); return s.scrollHeight - s.scrollTop - s.clientHeight < 80; }
function toEnd() { const s = $("scroll"); s.scrollTop = s.scrollHeight; }

// ---- the cat ----------------------------------------------------------------------------------------
// Pixel art, from eustace/ui/logo.py: each picture is rows of "#" black, "o" white, "g" grey, "." nothing.
const LOGO = __LOGO__;
const INK = {"#": "#000000", o: "#ffffff", g: "#808080"};
const still = matchMedia("(prefers-reduced-motion: reduce)");
// Pixel art is sharp only where each of its pixels is a whole number of the screen's, and Windows often shows
// a page at 125 or 150 percent. So a picture is sized in the screen's pixels: as many to a pixel as fit.
const whole = css => Math.max(1, Math.floor(css * (devicePixelRatio || 1) + 0.01));
function pixels(c, rows, px, ink, cols) {   // ink: one color for every pixel; cols: only so many columns, from the left
  const ratio = devicePixelRatio || 1, wide = rows[0].length;
  c.width = wide * px; c.height = rows.length * px;
  c.style.width = c.width / ratio + "px"; c.style.height = c.height / ratio + "px";
  const g = c.getContext("2d");
  rows.forEach((row, y) => { for (let x = 0; x < (cols == null ? wide : cols); x++) if (row[x] !== ".") { g.fillStyle = ink || INK[row[x]]; g.fillRect(x * px, y * px, px, px); } });
}
// The top row's corner: the head, in the largest of its drawings that fits 24 pixels of the page, and the name.
let greeting = false;   // the animation of a start is playing, and draws the corner itself
let uncovered = 0;      // when that animation last stopped covering the page: a question under it is new to the eye then
function drawMark(letters) {
  const most = whole(24); let rows = LOGO.icons[16], px = 1;
  for (const size of [16, 24, 32, 48]) for (let k = 1; size * k <= most; k++) if (size * k >= rows.length * px) { rows = LOGO.icons[size]; px = k; }
  pixels($("mark"), rows, px, null, letters < 0 ? 0 : null);
  pixels($("word"), LOGO.name, whole(2), getComputedStyle($("word")).color, letters);
}
// The bow tie beside what Eustace is doing: it turns and bounces as its glyph does in the terminal.
let bowAt = 0, bowTimer = 0;
function cssColor(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || "#74b4e4"; }
function drawBow() { for (const id of ["bow", "bow2"]) pixels($(id), LOGO.bow[bowAt % LOGO.bow.length], whole(2), cssColor("--blue")); }
function working(on) {
  if (on && !bowTimer && !still.matches) bowTimer = setInterval(() => { bowAt++; drawBow(); }, LOGO.bow_seconds * 1000);
  if (!on && bowTimer) { clearInterval(bowTimer); bowTimer = bowAt = 0; drawBow(); }
}
function redraw() { if (!greeting) drawMark(); drawBow(); }   // the page's zoom or its colors changed
// A start's animation: the cat washes a paw and winks in the middle of the window, shrinks into the head on its
// way to the corner, and the name types out beside it. Each step draws the whole of its frame, so a frame the PC was too busy for is passed over. A click or a key ends it at once.
function hello() {
  if (greeting) return;
  const over = $("hello"), c = over.firstElementChild, steps = [];
  const show = (rows, px, a, fly) => {   // a: how far the picture is from the window's middle (0) to the corner (1)
    over.className = fly ? "on fly" : "on"; pixels(c, rows, px);
    const to = $("mark").getBoundingClientRect(), x = (innerWidth - c.offsetWidth) / 2, y = (innerHeight - c.offsetHeight) / 2;
    c.style.left = x + (to.left - x) * a + "px"; c.style.top = y + (to.top - y) * a + "px";
  };
  const corner = letters => { if (over.className) uncovered = performance.now(); over.className = ""; drawMark(letters); };
  for (const [pose, frames] of LOGO.cat) for (let i = 0; i < frames; i++) steps.push(() => show(LOGO.poses[pose], whole(4), 0));
  LOGO.shrink.slice(0, -1).forEach(([size, times], i) => steps.push(() => show(size === 64 ? LOGO.poses.sit : LOGO.icons[size], whole(times), (i + 1) / LOGO.shrink.length, true)));
  for (const letters of [0].concat(LOGO.typed)) steps.push(() => corner(letters));
  const end = e => {
    // while the cat covers the page, the key or the click that ends it does nothing else: a question may be waiting unseen
    if (e && over.className) { e.preventDefault(); e.stopImmediatePropagation(); }
    greeting = false; removeEventListener("keydown", end, true); removeEventListener("pointerdown", end, true); corner();
  };
  const began = performance.now(); let drawn = -1;
  const step = now => {
    if (!greeting) return;
    const at = Math.floor((now - began) / (LOGO.seconds * 1000));
    if (at >= steps.length) return end();
    if (at > drawn) steps[drawn = at]();
    requestAnimationFrame(step);
  };
  greeting = true; drawMark(-1);
  addEventListener("keydown", end, true); addEventListener("pointerdown", end, true);
  step(began);
}

// ---- charts: drawn in shapes from the numbers Eustace was sent (toolset.charts.chart_data). Every name and label is put in as text ----
// One baseline and thin bars with only the data end rounded, hairline grid, numbers in the text color and never in a
// series' color, a legend for two series or more, the value of any mark under the pointer, and the numbers as a table
// under every chart, so nothing is told by color or by hovering alone.
const CNS = "http://www.w3.org/2000/svg", MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const CHART_FONT = '"Segoe UI Variable Text","Segoe UI",system-ui,-apple-system,sans-serif';
let chartInk = null;
function textWide(text, size) { chartInk = chartInk || document.createElement("canvas").getContext("2d"); chartInk.font = (size || 12) + "px " + CHART_FONT; return chartInk.measureText(String(text)).width; }
function fitText(text, wide, size) {   // text no wider than wide, cut with an ellipsis
  text = String(text);
  if (textWide(text, size) <= wide) return text;
  while (text.length > 1 && textWide(text + "\u2026", size) > wide) text = text.slice(0, -1);
  return text.trimEnd() + "\u2026";
}
function sv(tag, attrs, text) { const e = document.createElementNS(CNS, tag); for (const k in attrs || {}) e.setAttribute(k, attrs[k]); if (text != null) e.textContent = text; return e; }
function seriesColor(n) { return "var(--c" + (n % 8 + 1) + ")"; }
function chartNum(v, compact) {
  const a = Math.abs(v);
  if (compact && a >= 10000 || a >= 1e7) {
    for (const [size, letter] of [[1e12, "T"], [1e9, "B"], [1e6, "M"], [1e3, "K"]]) if (a >= size || Math.round(a * 1000 / size) / 1000 >= 1000) return String(Math.round(v / size * 10) / 10) + letter;
  }
  return v.toLocaleString("en-US", {maximumFractionDigits: a >= 100 ? 1 : a >= 0.1 || a === 0 ? 2 : 4});
}
function chartVal(v, unit, compact) {
  if (v == null) return "n/a";
  const text = chartNum(v, compact);
  if (["$", "\u20ac", "\u00a3", "\u00a5"].includes(unit)) return (v < 0 ? "-" : "") + unit + text.replace("-", "");
  return text + (unit === "%" ? "%" : unit ? " " + unit : "");
}
function niceTicks(low, high, most) {   // round numbers that cover low to high, about `most` of them
  if (!(high > low)) { high = low + 1; low = low - (low > 0 ? Math.min(low, 1) : 1); }
  const rough = (high - low) / Math.max(most, 1), power = Math.pow(10, Math.floor(Math.log10(rough))), unit = rough / power;
  const step = (unit <= 1 ? 1 : unit <= 2 ? 2 : unit <= 2.5 ? 2.5 : unit <= 5 ? 5 : 10) * power;
  const first = Math.floor(low / step + 1e-9) * step, ticks = [];
  for (let t = first; t < high + step * (1 - 1e-9); t += step) ticks.push(Math.abs(t) < step * 1e-9 ? 0 : Number(t.toPrecision(12)));
  return ticks;
}
function isoDay(text) { const [y, m, d] = text.split("-").map(Number); return Date.UTC(y, m - 1, d) / 864e5; }
function chartDay(n, year) { const d = new Date(n * 864e5); return d.getUTCDate() + " " + MONTHS[d.getUTCMonth()] + (year ? " " + d.getUTCFullYear() : ""); }
function barPath(x0, x1, y, h) {   // a bar from the baseline x0 to its data end x1: square at the baseline, rounded at the end
  const r = Math.min(3, Math.abs(x1 - x0), h / 2), s = x1 >= x0 ? 1 : -1;
  return "M" + x0 + " " + y + "H" + (x1 - s * r) + "Q" + x1 + " " + y + " " + x1 + " " + (y + r) + "V" + (y + h - r) + "Q" + x1 + " " + (y + h) + " " + (x1 - s * r) + " " + (y + h) + "H" + x0 + "Z";
}
function columnPath(x, w, y0, y1) {   // a column standing on y0 with its cap at y1
  const r = Math.min(3, w / 2, Math.abs(y0 - y1));
  return "M" + x + " " + y0 + "V" + (y1 + r) + "Q" + x + " " + y1 + " " + (x + r) + " " + y1 + "H" + (x + w - r) + "Q" + (x + w) + " " + y1 + " " + (x + w) + " " + (y1 + r) + "V" + y0 + "Z";
}
function chartLegend(names, shape, colors) {   // shape and colors: one for every name, or one each
  const box = el("div", "legend");
  names.forEach((name, n) => { const one = el("span"), key = el("i", (Array.isArray(shape) ? shape[n] : shape) || ""); key.style.setProperty("--c", seriesColor(colors ? colors[n] : n)); one.appendChild(key); one.appendChild(document.createTextNode(name)); box.appendChild(one); });
  return box;
}
function chartTable(head, rows, most) {   // the numbers themselves, for reading exactly and for a screen reader
  const more = el("details", "numbers"), table = el("table"), top = el("tr");
  more.appendChild(el("summary", "", "Numbers"));
  head.forEach(h => top.appendChild(el("th", "", h))); table.appendChild(top);
  for (const row of rows.slice(0, most || 60)) { const tr = el("tr"); row.forEach((cell, i) => tr.appendChild(el(i ? "td" : "th", "", cell))); table.appendChild(tr); }
  more.appendChild(table);
  if (rows.length > (most || 60)) more.appendChild(el("div", "left", "and " + (rows.length - (most || 60)) + " more rows"));
  return more;
}
function xLabels(svg, labels, at, y, low, high) {   // the labels under a plot: all when they fit, else the first, the last and those between with room
  if (!labels.length) return;
  const wide = labels.map(l => textWide(l, 11)), place = i => Math.max(low + wide[i] / 2, Math.min(high - wide[i] / 2, at(i)));
  let step = 1;
  while (step < labels.length && labels.some((l, i) => i % step === 0 && i + step < labels.length && place(i) + wide[i] / 2 + 8 > place(i + step) - wide[i + step] / 2)) step++;
  const last = labels.length - 1, picks = [];
  for (let i = 0; i <= last; i += step) picks.push(i);
  if (picks[picks.length - 1] !== last) { while (picks.length > 1 && place(picks[picks.length - 1]) + wide[picks[picks.length - 1]] / 2 + 8 > place(last) - wide[last] / 2) picks.pop(); picks.push(last); }
  for (const i of picks) svg.appendChild(sv("text", {x: place(i), y, "text-anchor": "middle", class: "ax"}, labels[i]));
}
function yAxis(svg, ticks, unit, x0, x1, yOf) {   // hairlines across the plot, each with its number at the left
  const compact = Math.max(...ticks.map(Math.abs)) >= 10000;
  for (const t of ticks) {
    svg.appendChild(sv("line", {x1: x0, x2: x1, y1: yOf(t), y2: yOf(t), class: t === 0 ? "base" : "grid"}));
    svg.appendChild(sv("text", {x: x0 - 6, y: yOf(t) + 4, "text-anchor": "end", class: "ax"}, chartVal(t, unit, compact)));
  }
}
function yGutter(ticks, unit) { const compact = Math.max(...ticks.map(Math.abs)) >= 10000; return Math.max(...ticks.map(t => textWide(chartVal(t, unit, compact), 11))) + 10; }

function drawChart(d, W, small) {
  const box = el("div", "viz" + (small ? " small" : "")), unit = d.unit || "", series = d.series || [], labels = d.labels || [];
  const names = series.map(s => s.name), many = series.length > 1, value = v => chartVal(v, unit, false);
  const svg = sv("svg", {role: "img", "aria-label": d.title + ": " + (d.type === "share" ? "parts of a whole" : d.type === "stacked100" ? "100% stacked bar chart" : d.type.replace("_", " ") + " chart") + ". The numbers are in the table under it."});
  let H = 0, legend = null, table = null;
  const tip = (node, text) => { node.setAttribute("data-tip", text); return node; };
  if (d.type === "bar" || d.type === "stacked" || d.type === "stacked100") {
    const pct = d.type === "stacked100", stacked = pct || d.type === "stacked", thick = stacked ? 16 : many ? 11 : 16, group = stacked ? thick : series.length * thick + (series.length - 1) * 2, pitch = group + (many && !stacked ? 12 : 10);
    const totals = labels.map((_, i) => series.reduce((sum, s) => sum + Math.max(s.values[i] || 0, 0), 0));
    const all = stacked ? totals : series.flatMap(s => s.values.filter(v => v != null));
    const low = Math.min(0, ...all), high = Math.max(0, ...all), span = (high - low) || 1;   // 100% stacked: every row is as long as the longest, and its parts are shares of it
    const shown = stacked ? totals.map(value) : series.flatMap(s => s.values.map(value)), valueW = Math.max(...shown.map(t => textWide(t, 12))) + 8;
    const labelW = Math.min(Math.max(...labels.map(l => textWide(l, 12.5))), W * (small ? 0.36 : 0.32)), x0 = labelW + 10 + (low < 0 ? valueW : 0), x1 = W - valueW, xOf = v => x0 + (v - low) / span * (x1 - x0);
    H = labels.length * pitch + 2;
    labels.forEach((label, i) => {
      const top = i * pitch + 6;
      const name = sv("text", {x: labelW, y: top + group / 2 + 4, "text-anchor": "end", class: "lab"}, fitText(label, labelW, 12.5));
      if (textWide(label, 12.5) > labelW) tip(name, label);
      svg.appendChild(name);
      if (stacked) {
        let at = xOf(0);
        series.forEach((s, n) => {
          const v = Math.max(s.values[i] || 0, 0), wide = v / (pct ? totals[i] || 1 : span) * (x1 - x0), share = totals[i] ? Math.round(v / totals[i] * 100) : 0;
          if (wide <= 0) return;
          const lastOne = !series.slice(n + 1).some(later => (later.values[i] || 0) > 0), w = Math.max(wide - (lastOne ? 0 : 2), 1);
          const mark = lastOne ? sv("path", {d: barPath(at, at + w, top, thick), fill: seriesColor(n)}) : sv("rect", {x: at, y: top, width: w, height: thick, fill: seriesColor(n)});
          svg.appendChild(tip(mark, label + "\n" + s.name + ": " + value(s.values[i]) + (totals[i] ? " (" + Math.round(v / totals[i] * 100) + "% of " + value(totals[i]) + ")" : "")));
          if (pct && textWide(share + "%", 11) + 8 <= w) svg.appendChild(sv("text", {x: at + 5, y: top + thick / 2 + 4, class: "in tiny" + (n % 8 === 3 ? " dark" : "")}, share + "%"));
          at += wide;
        });
        svg.appendChild(sv("text", {x: (pct ? x1 : at) + 6, y: top + thick / 2 + 4, class: "val"}, value(totals[i])));
        return;
      }
      series.forEach((s, n) => {
        const v = s.values[i], y = top + n * (thick + 2);
        if (v == null) { svg.appendChild(sv("text", {x: xOf(0) + 6, y: y + thick / 2 + 4, class: "ax"}, "n/a")); return; }
        const end = v > 0 ? Math.max(xOf(v), xOf(0) + 2) : v < 0 ? Math.min(xOf(v), xOf(0) - 2) : xOf(0);
        if (v) svg.appendChild(tip(sv("path", {d: barPath(xOf(0), end, y, thick), fill: seriesColor(n)}), label + "\n" + (s.name ? s.name + ": " : "") + value(v)));
        svg.appendChild(sv("text", {x: v < 0 ? end - 6 : end + 6, y: y + thick / 2 + 4, "text-anchor": v < 0 ? "end" : "start", class: "val"}, value(v)));
      });
    });
    svg.insertBefore(sv("line", {x1: xOf(0), x2: xOf(0), y1: 2, y2: H, class: "base"}), svg.firstChild);
    if (many) legend = chartLegend(names);
    const cell = (s, i) => value(s.values[i]) + (pct && totals[i] && s.values[i] != null ? " (" + Math.round(Math.max(s.values[i], 0) / totals[i] * 100) + "%)" : "");
    table = chartTable(["", ...(many || stacked ? names : [d.title])].concat(stacked ? ["Total"] : []), labels.map((l, i) => [l, ...series.map(s => cell(s, i))].concat(stacked ? [value(totals[i])] : [])));
  } else if (d.type === "share" || d.type === "donut") {
    const parts = series[0].values.map(v => Math.max(v || 0, 0)), total = parts.reduce((a, b) => a + b, 0) || 1, tall = small ? 22 : 28;
    const exact = parts.map(v => v / total * 100), percent = exact.map(Math.floor), order = exact.map((e, i) => i).sort((a, b) => (exact[b] - percent[b]) - (exact[a] - percent[a]));
    for (let i = 0, left = 100 - percent.reduce((a, b) => a + b, 0); i < left; i++) percent[order[i % order.length]]++;   // whole percents that add up to 100
    const said = parts.map((v, i) => v > 0 && percent[i] === 0 ? "<1%" : percent[i] + "%");
    H = tall + 4;
    let at = 0;
    if (d.type === "donut") {   // a ring: each part an arc from twelve o'clock on, the whole written in the middle
      const R = small ? 62 : 84, r = R * 0.6, cx = R + 2, cy = R + 2, point = (turn, far) => (cx + far * Math.sin(turn * 2 * Math.PI)).toFixed(2) + " " + (cy - far * Math.cos(turn * 2 * Math.PI)).toFixed(2);
      H = 2 * R + 4;
      const live = parts.filter(v => v > 0).length;
      parts.forEach((v, n) => {
        if (v <= 0) return;
        const gap = live > 1 ? 0.004 : 0, a = at / total + gap / 2, b = (at + v) / total - gap / 2, big = b - a > 0.5 ? 1 : 0;
        const ring = live === 1 ? "M" + point(0, R) + "A" + R + " " + R + " 0 1 1 " + point(0.5, R) + "A" + R + " " + R + " 0 1 1 " + point(0, R) + "ZM" + point(0, r) + "A" + r + " " + r + " 0 1 0 " + point(0.5, r) + "A" + r + " " + r + " 0 1 0 " + point(0, r) + "Z"
          : "M" + point(a, R) + "A" + R + " " + R + " 0 " + big + " 1 " + point(b, R) + "L" + point(b, r) + "A" + r + " " + r + " 0 " + big + " 0 " + point(a, r) + "Z";
        svg.appendChild(tip(sv("path", {d: ring, fill: seriesColor(n), "fill-rule": "evenodd"}), labels[n] + "\n" + value(series[0].values[n]) + ", " + said[n]));
        at += v;
      });
      svg.appendChild(sv("text", {x: cx, y: cy + 1, "text-anchor": "middle", class: "val big"}, chartVal(parts.reduce((a, b) => a + b, 0), unit, true)));
      svg.appendChild(sv("text", {x: cx, y: cy + 17, "text-anchor": "middle", class: "ax"}, "Total"));
    }
    else parts.forEach((v, n) => {
      const wide = v / total * W; if (wide <= 0) return;
      const w = Math.max(wide - 2, 1);
      svg.appendChild(tip(sv("rect", {x: at, y: 2, width: w, height: tall, rx: 4, fill: seriesColor(n)}), labels[n] + "\n" + value(series[0].values[n]) + ", " + said[n]));
      if (textWide(said[n], 12) + 12 <= w) svg.appendChild(sv("text", {x: at + 6, y: 2 + tall / 2 + 4, class: "in" + (n % 8 === 3 ? " dark" : "")}, said[n]));
      at += wide;
    });
    const list = el("table", "parts"), same = unit === "%" && Math.abs(total - 100) < 1e-9;
    parts.forEach((v, n) => {
      const tr = el("tr"), key = el("td"), sw = el("i"); sw.style.setProperty("--c", seriesColor(n)); key.appendChild(sw); key.appendChild(document.createTextNode(labels[n]));
      tr.appendChild(key); tr.appendChild(el("td", "n", said[n])); if (!same) tr.appendChild(el("td", "n", value(series[0].values[n]))); list.appendChild(tr);
    });
    const sum = el("tr", "sum"); sum.appendChild(el("td", "", "Total")); sum.appendChild(el("td", "n", "100%")); if (!same) sum.appendChild(el("td", "n", value(parts.reduce((a, b) => a + b, 0)))); list.appendChild(sum);
    legend = list;
  } else if (d.type === "column" || d.type === "stacked_column" || d.type === "combo" || d.type === "waterfall") {
    // Columns of every kind stand on one scale. column: a series beside the next. stacked_column: a series on the
    // one before. combo: the first series as columns, the others as lines over them, on the same scale. waterfall:
    // each column starts where the one before it ended, and the last is what they add up to.
    const fall = d.type === "waterfall", piled = d.type === "stacked_column", combo = d.type === "combo", bars = combo ? series.slice(0, 1) : series, lines = combo ? series.slice(1) : [];
    const steps = fall ? series[0].values.map(v => v || 0) : [], sum = steps.reduce((a, b) => a + b, 0), run = [];
    steps.reduce((at, v, i) => { run.push(i ? [at, at + v] : [0, v]); return at + v; }, 0);
    if (fall) run.push([0, sum]);
    const n = fall ? run.length : series[0].values.length, shownLabels = fall ? labels.concat(["Total"]) : labels.length === n ? labels : series[0].values.map((_, i) => String(i + 1));
    const totals = piled ? shownLabels.map((_, i) => series.reduce((a, s) => a + Math.max(s.values[i] || 0, 0), 0)) : [];
    const all = fall ? run.flat() : piled ? totals : series.flatMap(s => s.values.filter(v => v != null));
    const ticks = niceTicks(Math.min(0, ...all), Math.max(0, ...all), small ? 3 : 4), low = ticks[0], top = ticks[ticks.length - 1], x0 = yGutter(ticks, unit), x1 = W - 4, plot = small ? 110 : 190;
    const yOf = v => 10 + (1 - (v - low) / (top - low)) * plot, band = (x1 - x0) / n, side = piled || fall ? 1 : bars.length;
    const group = Math.max(Math.min(side > 1 ? 18 * side + 2 * (side - 1) : 24, band - (band > 6 ? Math.min(band * 0.2, 8) : 0)), 1), wide = Math.max((group - 2 * (side - 1)) / side, 1);
    const signed = v => (v > 0 ? "+" : "") + value(v), capOf = i => fall ? (i === 0 || i === n - 1 ? value(run[i][1]) : signed(steps[i])) : piled ? value(totals[i]) : value(series[0].values[i]);
    const caps = n <= 14 && (side === 1) && !combo && shownLabels.every((_, i) => textWide(capOf(i), 11) <= band - 2);
    const column = (x, w, from, to, color, flat) => {   // from the value `from` to the value `to`; rounded at `to` unless another part stands on it
      const a = yOf(from), b = to >= from ? Math.min(yOf(to), a - 2) : Math.max(yOf(to), a + 2);
      return to >= from && !flat ? sv("path", {d: columnPath(x, w, a, b), fill: color}) : sv("rect", {x, y: Math.min(a, b), width: w, height: Math.abs(a - b), fill: color, rx: flat ? 0 : 2});
    };
    H = plot + 30;
    yAxis(svg, ticks, unit, x0, x1, yOf);
    const hits = [];   // what the pointer finds goes over every mark, so it is added last
    shownLabels.forEach((label, i) => {
      const left = x0 + i * band + (band - group) / 2;
      let said = "";
      if (fall) {
        const [from, to] = run[i], whole = i === 0 || i === n - 1;
        if (to !== from) svg.appendChild(column(left, group, from, to, seriesColor(whole ? 0 : to > from ? 2 : 1), false));
        else svg.appendChild(sv("line", {x1: left, x2: left + group, y1: yOf(to), y2: yOf(to), stroke: seriesColor(0), "stroke-width": 2}));
        if (i < n - 2) svg.appendChild(sv("line", {x1: left + group, x2: left + band, y1: yOf(to), y2: yOf(to), class: "link"}));   // to the next column's start
        if (caps) svg.appendChild(sv("text", {x: left + group / 2, y: Math.min(yOf(from), yOf(to)) - 5, "text-anchor": "middle", class: "val small"}, capOf(i)));
        said = whole ? value(to) : signed(steps[i]) + "\nRunning total: " + value(to);
      } else if (piled) {
        let at = 0;
        series.forEach((s, k) => {
          const v = Math.max(s.values[i] || 0, 0); if (v <= 0) return;
          const lastOne = !series.slice(k + 1).some(later => (later.values[i] || 0) > 0), part = column(left, group, at, at + v, seriesColor(k), !lastOne);
          if (!lastOne && part.getAttribute("height") > 3) part.setAttribute("height", part.getAttribute("height") - 2), part.setAttribute("y", Number(part.getAttribute("y")) + 2);   // a gap of the ground between parts
          svg.appendChild(part); at += v;
        });
        if (caps) svg.appendChild(sv("text", {x: left + group / 2, y: yOf(totals[i]) - 5, "text-anchor": "middle", class: "val small"}, capOf(i)));
        said = series.map(s => s.name + ": " + value(s.values[i])).join("\n") + "\nTotal: " + value(totals[i]);
      } else {
        bars.forEach((s, k) => {
          const v = s.values[i], x = left + k * (wide + 2);
          if (v) svg.appendChild(column(x, wide, 0, v, seriesColor(k), false));
          if (caps && v != null) svg.appendChild(sv("text", {x: x + wide / 2, y: (v < 0 ? yOf(0) : yOf(v)) - 5, "text-anchor": "middle", class: "val small"}, value(v)));
        });
        said = series.map(s => (s.name ? s.name + ": " : "") + value(s.values[i])).join("\n");
      }
      hits.push(tip(sv("rect", {x: x0 + i * band, y: 10, width: band, height: plot, class: "hit"}), label + "\n" + said));
    });
    lines.forEach((s, k) => {   // a combo's lines, through the middle of each label's place
      let pts = [];
      const marks = [];
      const flush = () => { if (pts.length > 1) svg.appendChild(sv("polyline", {points: pts.join(" "), stroke: seriesColor(k + 1), class: "line"})); pts = []; };
      s.values.forEach((v, i) => {
        if (v == null) { flush(); return; }
        const x = x0 + i * band + band / 2; pts.push(x.toFixed(1) + "," + yOf(v).toFixed(1));
        if (n <= 31) marks.push(sv("circle", {cx: x, cy: yOf(v), r: 3.5, fill: seriesColor(k + 1), class: "dot"}));
      });
      flush(); marks.forEach(m => svg.appendChild(m));
    });
    hits.forEach(h => svg.appendChild(h));
    xLabels(svg, shownLabels, i => x0 + i * band + band / 2, plot + 26, x0, x1);
    if (fall) { legend = chartLegend(["Increase", "Decrease", "Total"], "", [2, 1, 0]); table = chartTable(["", "Change", "Running total"], shownLabels.map((l, i) => [l, i === 0 || i === n - 1 ? "" : signed(steps[i]), value(run[i][1])])); }
    else {
      if (many) legend = chartLegend(names, combo ? names.map((_, k) => k ? "line" : "") : "");
      table = chartTable(["", ...(many ? names : [d.title])].concat(piled ? ["Total"] : []), shownLabels.map((l, i) => [l, ...series.map(s => value(s.values[i]))].concat(piled ? [value(totals[i])] : [])));
    }
  } else if (d.type === "line" || d.type === "area") {
    // An area is a line with the ground under it filled, so it starts at zero; several areas stand one on the other,
    // and the top edge is their total.
    const area = d.type === "area", heap = area && many, n = Math.max(...series.map(s => s.values.length));
    const drawn = series.map((s, k) => heap ? s.values.map((_, i) => series.slice(0, k + 1).reduce((a, t) => a + (t.values[i] || 0), 0)) : s.values);
    const real = drawn.flatMap(vs => vs.filter(v => v != null)).concat(area ? [0] : []);
    const ticks = niceTicks(Math.min(...real), Math.max(...real), small ? 3 : 4), low = ticks[0], top = ticks[ticks.length - 1], plot = small ? 120 : 200;
    const ends = many ? 0 : textWide(value(series[0].values.filter(v => v != null).slice(-1)[0]), 12) + 12, x0 = yGutter(ticks, unit), x1 = W - Math.max(ends, 8);
    const xOf = i => n > 1 ? x0 + 4 + i / (n - 1) * (x1 - x0 - 8) : (x0 + x1) / 2, yOf = v => 10 + (1 - (v - low) / (top - low)) * plot, dots = n <= 31 && !heap;
    H = plot + 30;
    yAxis(svg, ticks, unit, x0, x1, yOf);
    series.forEach((s, k) => {
      let run = [];
      const vs = drawn[k], under = i => heap && k ? yOf(drawn[k - 1][i]) : yOf(0), text = pts => pts.map(([x, y]) => x.toFixed(1) + "," + y.toFixed(1)).join(" ");
      const flush = () => {
        if (area && run.length > 1) svg.appendChild(sv("polygon", {points: text(run.map(([x, y]) => [x, y])) + " " + text(run.slice().reverse().map(([x, , i]) => [x, under(i)])), fill: seriesColor(k), "fill-opacity": heap ? 0.72 : 0.22, class: "area"}));
        if (run.length > 1) svg.appendChild(sv("polyline", {points: text(run), stroke: heap ? "var(--ground)" : seriesColor(k), class: "line"}));
        run = [];
      };
      vs.forEach((v, i) => {
        if (v == null) { flush(); return; }
        run.push([xOf(i), yOf(v), i]);
        const alone = (i === 0 || vs[i - 1] == null) && (i === vs.length - 1 || vs[i + 1] == null), lastOne = !vs.slice(i + 1).some(later => later != null);
        if (!heap && (dots || alone || lastOne)) svg.appendChild(sv("circle", {cx: xOf(i), cy: yOf(v), r: lastOne || alone ? 4 : 3, fill: seriesColor(k), class: "dot"}));
        if (lastOne && !many) svg.appendChild(sv("text", {x: xOf(i) + 8, y: yOf(v) + 4, class: "val"}, value(v)));
      });
      flush();
    });
    const named = i => labels.length === n ? labels[i] : labels.length === 2 && n > 2 ? (i === 0 ? labels[0] : i === n - 1 ? labels[1] : "Point " + (i + 1) + " of " + n) : "Point " + (i + 1);
    const band = n > 1 ? (x1 - x0 - 8) / (n - 1) : x1 - x0;
    for (let i = 0; i < n; i++) svg.appendChild(tip(sv("rect", {x: xOf(i) - band / 2, y: 10, width: band, height: plot, class: "hit"}), named(i) + "\n" + series.map(s => (s.name ? s.name + ": " : "") + value(s.values[i])).join("\n") + (heap ? "\nTotal: " + value(drawn[drawn.length - 1][i]) : "")));
    if (labels.length === n) xLabels(svg, labels, xOf, plot + 26, x0, W);
    else if (labels.length === 2) { svg.appendChild(sv("text", {x: x0, y: plot + 26, class: "ax"}, labels[0])); svg.appendChild(sv("text", {x: x1, y: plot + 26, "text-anchor": "end", class: "ax"}, labels[1])); }
    if (many) legend = chartLegend(names, heap ? "" : "line");
    table = chartTable(["", ...(many ? names : [d.title])], Array.from({length: n}, (_, i) => [named(i), ...series.map(s => value(s.values[i]))]));
  } else if (d.type === "spark") {
    const nameW = Math.min(Math.max(0, ...names.map(t => textWide(t, 12.5))), W * 0.4), ends = series.map(s => { const real = s.values.filter(v => v != null); return real.length ? chartVal(real[0], unit, true) + " \u2192 " + chartVal(real[real.length - 1], unit, true) : "n/a"; });
    const endW = Math.max(...ends.map(t => textWide(t, 12))), x0 = nameW + (nameW ? 10 : 0), x1 = Math.min(W - endW - 12, x0 + 220), pitch = 30;
    H = series.length * pitch;
    series.forEach((s, k) => {
      const real = s.values.filter(v => v != null), low = Math.min(...real), high = Math.max(...real), n = s.values.length, top = k * pitch + 5, tall = pitch - 12;
      const xOf = i => n > 1 ? x0 + 3 + i / (n - 1) * (x1 - x0 - 6) : (x0 + x1) / 2, yOf = v => high > low ? top + (1 - (v - low) / (high - low)) * tall : top + tall / 2;
      svg.appendChild(sv("text", {x: nameW, y: top + tall / 2 + 4, "text-anchor": "end", class: "lab"}, fitText(s.name, nameW, 12.5)));
      let run = [];
      const flush = () => { if (run.length > 1) svg.appendChild(sv("polyline", {points: run.join(" "), stroke: seriesColor(k), class: "line"})); run = []; };
      s.values.forEach((v, i) => { if (v == null) flush(); else run.push(xOf(i).toFixed(1) + "," + yOf(v).toFixed(1)); });
      flush();
      const lastAt = s.values.reduce((at, v, i) => v != null ? i : at, -1);
      if (lastAt >= 0) svg.appendChild(sv("circle", {cx: xOf(lastAt), cy: yOf(s.values[lastAt]), r: 3, fill: seriesColor(k), class: "dot"}));
      svg.appendChild(sv("text", {x: x1 + 10, y: top + tall / 2 + 4, class: "val"}, ends[k]));
      svg.appendChild(tip(sv("rect", {x: 0, y: k * pitch, width: W, height: pitch, class: "hit"}), s.name + "\n" + (real.length ? "From " + value(real[0]) + " to " + value(real[real.length - 1]) + "; lowest " + value(low) + ", highest " + value(high) : "No numbers")));
    });
    const longest = Math.max(...series.map(s => s.values.length));
    table = chartTable(["", ...names], Array.from({length: longest}, (_, i) => [String(i + 1), ...series.map(s => i < s.values.length ? value(s.values[i]) : "")]));
  } else if (d.type === "scatter") {
    const points = series.flatMap(s => s.values), xs = niceTicks(Math.min(...points.map(p => p[0])), Math.max(...points.map(p => p[0])), small ? 3 : 5), ys = niceTicks(Math.min(...points.map(p => p[1])), Math.max(...points.map(p => p[1])), small ? 3 : 4);
    const plot = small ? 130 : 220, x0 = yGutter(ys, unit), x1 = W - 12, xOf = v => x0 + 6 + (v - xs[0]) / (xs[xs.length - 1] - xs[0]) * (x1 - x0 - 12), yOf = v => 10 + (1 - (v - ys[0]) / (ys[ys.length - 1] - ys[0])) * plot;
    H = plot + 30;
    yAxis(svg, ys, unit, x0, x1, yOf);
    const compact = Math.max(...xs.map(Math.abs)) >= 10000;
    xLabels(svg, xs.map(t => chartNum(t, compact)), i => xOf(xs[i]), plot + 26, 0, W);
    series.forEach((s, k) => s.values.forEach(([x, y]) => svg.appendChild(tip(sv("circle", {cx: xOf(x), cy: yOf(y), r: 4.5, fill: seriesColor(k), class: "dot"}), (s.name || d.title) + "\n" + chartNum(x, false) + ", " + value(y)))));
    if (many) legend = chartLegend(names, "dot");
    table = chartTable([many ? "Series" : "", "x", "y"], series.flatMap(s => s.values.map(([x, y]) => [s.name, chartNum(x, false), value(y)])));
  } else if (d.type === "gantt") {
    const starts = d.start.map(isoDay), ends = d.end.map(isoDay), first = Math.min(...starts), last = Math.max(...ends) + 1, span = last - first, years = new Date(first * 864e5).getUTCFullYear() !== new Date((last - 1) * 864e5).getUTCFullYear();
    const dates = starts.map((a, i) => a === ends[i] ? chartDay(a, years) : chartDay(a, years && new Date(a * 864e5).getUTCFullYear() !== new Date(ends[i] * 864e5).getUTCFullYear()) + " to " + chartDay(ends[i], years));
    const worded = !small && W >= 520, dateW = worded ? Math.max(...dates.map(t => textWide(t, 12))) + 12 : 0, labelW = Math.min(Math.max(...labels.map(l => textWide(l, 12.5))), W * (small ? 0.4 : 0.3));
    const x0 = labelW + 10, x1 = W - dateW - 4, xOf = day => x0 + (day - first) / span * (x1 - x0), pitch = 24, head = 20;
    H = head + labels.length * pitch + 4;
    // the line of days: a tick at each month's first day (each week's Monday in a short schedule, each January in a long one)
    const marks = [];
    if (span <= 45) { for (let day = first + ((11 - first % 7) % 7); day < last; day += 7) marks.push([day, chartDay(day)]); }   // day 4 since 1970 was a Monday
    else { const from = new Date(first * 864e5); for (let y = from.getUTCFullYear(), m = from.getUTCMonth(); ; m++) { const day = Date.UTC(y, m, 1) / 864e5; if (day >= last) break; if (day >= first && (span <= 800 || (m % 12 + 12) % 12 === 0 || span <= 1500 && m % 3 === 0)) { const at = new Date(day * 864e5); marks.push([day, MONTHS[at.getUTCMonth()] + (at.getUTCMonth() === 0 || !marks.length ? " " + at.getUTCFullYear() : "")]); } }
    }
    let edge = -1e9;
    for (const [day, text] of marks) {
      svg.appendChild(sv("line", {x1: xOf(day), x2: xOf(day), y1: head - 4, y2: H, class: "grid"}));
      if (xOf(day) > edge && xOf(day) + textWide(text, 11) <= x1 + 4) { svg.appendChild(sv("text", {x: xOf(day) + 3, y: 11, class: "ax"}, text)); edge = xOf(day) + textWide(text, 11) + 10; }
    }
    labels.forEach((label, i) => {
      const y = head + i * pitch + 5, a = xOf(starts[i]), b = xOf(ends[i] + 1), said = label + "\n" + dates[i] + (ends[i] > starts[i] ? " (" + (ends[i] - starts[i] + 1) + " days)" : "");
      const name = sv("text", {x: labelW, y: y + 11, "text-anchor": "end", class: "lab"}, fitText(label, labelW, 12.5));
      if (textWide(label, 12.5) > labelW) tip(name, label);
      svg.appendChild(name);
      if (i) svg.appendChild(sv("line", {x1: x0, x2: x1, y1: y - 5, y2: y - 5, class: "row"}));
      if (ends[i] === starts[i]) { const c = (a + b) / 2; svg.appendChild(tip(sv("path", {d: "M" + c + " " + (y - 1) + "l7 8l-7 8l-7 -8Z", fill: seriesColor(0)}), said)); }   // one day: a milestone
      else svg.appendChild(tip(sv("rect", {x: a, y, width: Math.max(b - a, 3), height: 14, rx: 3, fill: seriesColor(0)}), said));
      if (worded) svg.appendChild(sv("text", {x: x1 + 12, y: y + 11, class: "val"}, dates[i]));
    });
    const today = d.today ? isoDay(d.today) + 0.5 : null;
    if (today != null && today > first && today < last) {
      svg.appendChild(sv("line", {x1: xOf(today), x2: xOf(today), y1: head - 4, y2: H, class: "mark"}));
      svg.appendChild(sv("text", {x: xOf(today), y: H + 12, "text-anchor": "middle", class: "ax"}, "Today")); H += 14;
    }
    table = chartTable(["Step", "Starts", "Ends"], labels.map((l, i) => [l, chartDay(starts[i], true), chartDay(ends[i], true)]), 200);
  }
  svg.setAttribute("viewBox", "0 0 " + W + " " + Math.ceil(H)); svg.setAttribute("width", W); svg.setAttribute("height", Math.ceil(H));
  box.style.maxWidth = W + "px";
  box.appendChild(svg);
  if (legend) box.appendChild(legend);
  if (d.more) box.appendChild(el("div", "left", "The first " + labels.length + " of " + (labels.length + d.more) + " are drawn."));
  if (d.note) box.appendChild(el("div", "left", d.note));
  if (table) box.appendChild(table);
  return box;
}
function chartWidth(type, room) { return Math.max(260, Math.min(room, type === "spark" ? 460 : type === "share" || type === "donut" ? 560 : 640)); }

const shownFolds = new Set();   // the closing lines whose steps are open
function fileButton(label, command, title) { const b = el("button", "", label); b.dataset.run = command; if (title) b.title = title; return b; }
function drawItem(item) {
  let node = document.getElementById("i" + item.n);
  const fresh = !node;
  if (fresh) { node = el("div"); node.id = "i" + item.n; }
  const open = node.classList.contains("open");
  node.className = "item " + item.kind + (open ? " open" : "") + (item.fold ? " folded" + (shownFolds.has(item.fold) ? " show" : "") : "");
  if (item.fold) node.dataset.fold = item.fold;
  node.textContent = "";
  if (item.kind === "reply") {
    node.innerHTML = item.parts.map(p => p.h).join("");
  } else if (item.kind === "starter") {
    const b = el("button"); b.innerHTML = item.parts[0].h; b.dataset.fill = item.fill; node.appendChild(b);
  } else if (item.kind === "you" && item.data) {
    if (item.data.when) node.appendChild(el("span", "when", item.data.when));   // when it was sent, set by the page: no ruled line of terminal type
    node.appendChild(document.createTextNode(item.data.text));
  } else if (item.kind === "saved" && item.data) {
    // the files a request changed: each with what can be done next. What a file is called is put in as text.
    const head = el("h6", "", "Saved"), undo = fileButton("Undo", item.data.turn ? "/undo card " + item.data.turn : "/undo", "Puts back every file this request changed. Asks first.");
    head.appendChild(undo); node.appendChild(head);
    for (const f of item.data.files) {
      if (f.name === "PROJECT.md") continue;   // Eustace's own record of the project: said in one line below, not offered as a file
      const row = el("div", "savedfile"); row.appendChild(el("b", "", f.name)); row.appendChild(el("small", "", (f.new ? "New" : "Changed") + " \u00b7 " + f.folder));
      row.appendChild(fileButton("Open", "/open " + f.n)); row.appendChild(fileButton("Show in folder", "/show " + f.n)); node.appendChild(row);
    }
    if (item.data.more) node.appendChild(el("div", "savedfile", "and " + item.data.more + " more"));
    if (item.data.files.some(f => f.name === "PROJECT.md")) node.appendChild(el("div", "savedfile dim", "Project notes updated"));
  } else if (item.kind === "error" && item.data) {
    // a request that could not be finished: what happened, what to do, and one button that sends it again
    node.appendChild(el("h6", "", item.data.head)); node.appendChild(el("p", "", item.data.text));
    if (item.data.request) { const again = el("button", "", "Try again"); again.dataset.again = item.n; again.title = "Sends the same request again"; node.appendChild(again); }
  } else if (item.kind === "chart" && item.data) {
    node.appendChild(el("h5", "", item.data.title));
    node.appendChild(drawChart(item.data, chartWidth(item.data.type, ($("talk").clientWidth || 640) - 4), false));
  } else if (item.kind === "tip" && item.data) {
    node.appendChild(document.createTextNode("Tip: " + item.data.text + " "));
    const stop = el("button", "", "Stop tips"); stop.dataset.run = "/tips off"; stop.dataset.stay = "1"; node.appendChild(stop);
  } else if (item.kind === "summary") {
    // the line that closes a request: a click shows or hides the steps Eustace took
    const b = el("button", "", item.data ? item.data.text : "");
    b.dataset.steps = item.n; b.title = "Show or hide the steps Eustace took"; b.setAttribute("aria-expanded", String(shownFolds.has(item.n)));
    node.appendChild(b);
  } else {
    for (const part of item.parts) {
      const pre = el("pre", part.d ? (part.r ? "d r" : "d") : part.p ? "p" : ""); pre.innerHTML = part.h; node.appendChild(pre);
    }
    if (item.kind === "detail") node.classList.add("alld");
  }
  if (fresh) $("talk").insertBefore(node, $("preview"));
  if (item.kind === "saved" || item.kind === "summary") ageSaved();
  if (item.kind === "you" && fresh) document.querySelectorAll("#talk .item.error").forEach(node => node.classList.add("old"));   // Try again is for the newest request only
  hasSteps();
}
function ageSaved() {   // Open, Show in folder and Undo mean the newest request: an older request's card keeps its names and loses its buttons
  const all = [...document.querySelectorAll("#talk .item.saved, #talk .item.summary")];
  all.forEach((node, at) => { if (node.classList.contains("saved")) node.classList.toggle("old", all.slice(at + 1).length > 0); });
}
function hasSteps() {
  const any = S.items.some(i => i.kind === "tool" || i.kind === "detail"), b = $("details");
  b.disabled = !any; b.title = any ? "Show every step Eustace took" : "Nothing to show yet";
}
function drawAll() {
  const talk = $("talk"); talk.textContent = "";
  const p = el("div", "item reply"); p.id = "preview"; talk.appendChild(p);
  for (const item of S.items) drawItem(item);
  drawPreview();
}
function drawPreview() { $("preview").innerHTML = S.preview || ""; }
function drawBar() {
  const b = S.bar || {};
  $("il5").textContent = b.il5 || ""; $("il5").classList.toggle("on", !!b.il5);
  $("updatesays").textContent = b.update ? "Eustace " + b.update + " is available" : ""; $("update").classList.toggle("on", !!b.update);
  const badges = $("badges"); badges.textContent = "";
  for (const badge of b.badges || []) badges.appendChild(el("span", "badge", badge));
  // one word says how things stand; the rest (model, size, credits, key, folder) is behind a click on it
  // "Working" for as long as a request runs, between its steps too; a waiting question outranks everything
  const busy = S.mode === "busy" && asked && !S.ended, asking = (S.mode === "menu" || S.mode === "line") && !S.ended, word = b.word || ["Ready", "ok"];
  $("stateproject").textContent = b.project || "";
  $("stateword").textContent = asking ? "Needs you" : busy && word[1] === "ok" ? "Working" : word[0];
  $("state").className = asking ? "warn" : busy && word[1] === "ok" ? "busy" : word[1] === "ok" ? "" : word[1];
  const panel = $("statepanel"); panel.textContent = "";
  for (const [label, text, cls] of [["Project", b.project, ""], ["Folder", b.folder, ""], ["Model", b.model, ""], ["Conversation", b.tokens, ""],
                                    ["Credits", b.credits, b.credits_state], ["API key", b.api, b.api_state]])
    if (text) { panel.appendChild(el("span", "", label)); panel.appendChild(el("div", cls || "", unlabelled(label, text))); }
  fitBar();
}
function unlabelled(label, text) {
  // a row says its label once: "API key: Locked", not "API key: API key locked"; "Credits: 41% left"
  const rest = label === "API key" ? text.replace(/^(Checking )?API key /, "$1") : label === "Credits" ? text.replace(" credits left", " left") : text;
  return rest === "OK" ? rest : rest.charAt(0).toUpperCase() + rest.slice(1);
}
function fitBar() {
  // A top row with more to say than it has room for: the project's name gives way first, then the letters of
  // Eustace's own name beside the head. The status word, its dot and the badges stay: they are what warns.
  const top = $("top");
  $("stateproject").classList.remove("off"); $("word").classList.remove("off");
  if (top.scrollWidth > top.clientWidth) $("stateproject").classList.add("off");
  if (top.scrollWidth > top.clientWidth) $("word").classList.add("off");
}
function approvalCard(ask, shownAt) {
  // An approval, drawn from what Eustace says it is about: one sentence, only what changes, two buttons. The
  // rest is one click away. Every word of it is put in as text. Nothing is chosen until a button is clicked.
  const card = ask.card, body = $("cardbody"), more = $("cardmore"), choices = $("choices"), keys = ask.options.map(o => o[0]);
  const label = key => (ask.options.find(o => o[0] === key) || ["", ""])[1];
  const lines = card.said.replace(" with /undo.", ".").split("\n");
  body.appendChild(el("div", "said", lines[0]));
  if (lines.length > 1) body.appendChild(el("div", "fine", lines.slice(1).join("\n")));
  if (card.cells.length) {
    const table = el("table"), head = el("tr");
    for (const h of ["", "Before", "After"]) head.appendChild(el("th", "", h));
    table.appendChild(head);
    for (const [column, was, now] of card.cells) { const tr = el("tr"); tr.appendChild(el("th", "", column)); tr.appendChild(el("td", "was", was || "(empty)")); tr.appendChild(el("td", "now", now || "(empty)")); table.appendChild(tr); }
    if (card.cells_more) { const tr = el("tr"), td = el("td", "", "and " + card.cells_more + " more changed " + (card.cells_more === 1 ? "cell" : "cells") + " under Show details"); td.colSpan = 3; tr.appendChild(td); table.appendChild(tr); }
    body.appendChild(table);
  } else if (card.lines.length) {
    const pre = el("pre", "mono");
    for (const [mark, text] of card.lines) pre.appendChild(el("div", mark === "-" ? "del" : mark === "+" ? "add" : "", (mark ? mark + " " : "") + text));
    if (card.more) pre.appendChild(el("div", "", "... and " + card.more + " more " + (card.more === 1 ? "line" : "lines") + " under Show details"));
    body.appendChild(pre);
  }
  const verb = /undo/i.test(label("yes")) ? "Undo" : /save/i.test(label("yes")) ? "Save" : /run/i.test(label("yes")) ? "Run" : /search/i.test(label("yes")) ? "Search" : "Allow";
  // "Don't ask again" beside the buttons lasts only until Eustace is closed. A rule for good is a step of its own,
  // behind a link, with its own button and what it means in words: never one stray click from Save.
  const session = keys.includes("all"), rules = keys.filter(k => k === "rule");
  let box = null;
  const answer = key => { if (performance.now() - Math.max(shownAt, uncovered) >= GRACE) post("answer", {id: ask.id, key}); };
  const yes = el("button", "main", verb); yes.dataset.key = "yes";
  yes.addEventListener("click", () => answer(box && box.checked ? "all" : "yes"));
  const no = el("button", "", "Don\u2019t " + verb.toLowerCase()); no.dataset.key = "no";
  no.addEventListener("click", () => answer(null));
  choices.appendChild(yes); choices.appendChild(no);
  if (session) {
    const row = el("label"); box = el("input"); box.type = "checkbox"; row.appendChild(box);
    row.appendChild(document.createTextNode("Don\u2019t ask again for this kind of change, until I close Eustace"));
    box.addEventListener("change", () => { $("note").textContent = box.checked ? (ask.notes || {}).all || "" : ""; });
    more.appendChild(row);
  }
  for (const key of rules) {
    // "Yes, and never ask again for changes like this in <folder>" reads here as the end of "Never ask again ..."
    const tail = label(key).replace(/^Yes, and (never ask again |always allow )?/, "") || label(key);
    const open = el("button", "link", "Never ask again\u2026"), rule = el("div", "forgood"); rule.hidden = true; open.setAttribute("aria-expanded", "false");
    rule.appendChild(document.createTextNode(verb + " this, and never ask again " + tail + ", on any day. Settings, under Permissions, lists these and removes them. "));
    const always = el("button", "", verb + " and never ask again"); always.addEventListener("click", () => answer(key)); rule.appendChild(always);
    open.addEventListener("click", () => { rule.hidden = !rule.hidden; open.setAttribute("aria-expanded", String(!rule.hidden)); toEnd(); });
    more.appendChild(open); more.appendChild(rule);
  }
  if (keys.includes("tell")) { const tell = el("button", "link", "Tell Eustace what to do instead"); tell.addEventListener("click", () => answer("tell")); more.appendChild(tell); }
  if (card.details) {
    const show = el("button", "link", "Show details"), pre = el("pre", "mono", card.details); pre.hidden = true; show.setAttribute("aria-expanded", "false");
    show.addEventListener("click", () => { pre.hidden = !pre.hidden; show.textContent = pre.hidden ? "Show details" : "Hide details"; show.setAttribute("aria-expanded", String(!pre.hidden)); toEnd(); });
    more.appendChild(show); more.appendChild(pre);
  }
}
let gone = false;
function drawState() {
  if (S.go) {   // an update: this window becomes the update screen, and the Eustace that drew it ends
    if (!gone) { gone = true; location.replace(S.go); }
    return;
  }
  const mode = S.ended ? "ended" : S.mode;
  if (mode === "input") asked = true;
  // the line that says what Eustace is doing gives way to its question: the card says what is asked
  $("status").classList.toggle("on", !!S.status && !S.ended && mode !== "menu" && mode !== "line");
  working(!!S.status && !S.ended);
  $("status").lastElementChild.textContent = S.status || "";
  const q = $("queued"); q.textContent = "";
  const waits = S.queued || [];
  // a typed command is not a note for the work under way: it runs when that is done, and what was sent after it follows it
  const held = waits.findIndex(text => /^\s*\//.test(text));
  waits.slice(0, 3).forEach((text, at) => {
    const row = el("div", "", held >= 0 && at >= held ? "Sending when Eustace is done: " : "Sending at the next step: "); row.appendChild(el("span", "", text.replace(/\s+/g, " "))); q.appendChild(row);
  });
  if (waits.length > 3) q.appendChild(el("div", "", "and " + (waits.length - 3) + " more"));
  if (waits.length) { const back = el("button", "link", "Take back"); back.id = "unqueue"; back.title = "Puts what is waiting back in the box"; q.appendChild(back); }
  const ask = S.ask || {};
  const menu = mode === "menu", line = mode === "line";
  $("card").classList.toggle("on", menu || line);
  $("lineask").classList.toggle("on", line);
  $("choices").style.display = menu ? "" : "none";
  $("note").style.display = menu ? "" : "none";
  if ((menu || line) && ask.id !== shownAsk) {
    shownAsk = ask.id;
    $("question").textContent = menu ? (ask.card ? ask.card.head : ask.question) : (ask.prompt || "Your answer:");
    const choices = $("choices"); choices.textContent = ""; $("cardbody").textContent = ""; $("cardmore").textContent = "";
    $("card").classList.toggle("approval", menu && !!ask.card);
    if (menu && ask.card) {
      $("note").textContent = "";
      approvalCard(ask, performance.now());
      if (document.activeElement !== $("box") || !$("box").value) document.activeElement.blur();
    } else if (menu) {
      // A question that names no choice to start on highlights none: Enter alone then approves nothing. And a
      // click or key in the first moment after a question appears was meant for what was there before it.
      const shownAt = performance.now();
      $("note").textContent = "";
      ask.options.forEach(([key, label], n) => {
        const b = el("button", n === ask.index ? "main" : "", label);
        b.dataset.key = key;
        b.addEventListener("focus", () => { $("note").textContent = (ask.notes || {})[key] || ""; });
        b.addEventListener("click", () => { if (performance.now() - Math.max(shownAt, uncovered) >= GRACE) post("answer", {id: ask.id, key}); });
        choices.appendChild(b);
      });
      const first = ask.index == null ? null : choices.children[ask.index];
      // The keys go to the question unless something is being typed in the box
      if (first) first.focus(); else if (document.activeElement !== $("box") || !$("box").value) document.activeElement.blur();
    } else { $("line").value = ""; $("line").focus(); }
    toEnd();
  }
  if (mode === "input" && ask.id !== shownAsk) {
    shownAsk = ask.id;
    if (ask.prefill && (!$("box").value || $("box").value === filled)) { $("box").value = filled = ask.prefill; grow(); }   // over nothing, or over the last request put back and left as it was
    $("box").focus();
  }
  $("stop").hidden = mode !== "busy";
  $("box").placeholder = menu ? "Answer with the buttons above (what you type here is sent afterward)"
    : line ? "Type your answer here or in the box above"
    : mode === "busy" ? "Eustace is working. What you send now joins at its next step" : "Ask Eustace";
  // Esc is named only while it does something, and for what it does then
  $("keyesc").hidden = !(mode === "busy" || menu || line);
  $("keyesc").lastChild.textContent = mode === "busy" ? " stops Eustace" : " answers no";
  for (const b of [$("newtalk"), $("earlier"), $("paneopen"), $("updatenow")]) b.disabled = mode !== "input";
  if ((menu || line) && document.body.classList.contains("home")) show("talk");
  // away from the conversation there is no message box: one slim row says what Eustace is doing, and leads back
  // ... and a question that waits there is said on every screen, in the window's title too (the taskbar shows it)
  const busy = mode === "busy" && !!S.status, waiting = menu || line;
  document.body.classList.toggle("busy", busy || waiting);
  $("working").children[1].textContent = waiting ? "Eustace has a question for you" : S.status || "";
  $("working").lastElementChild.textContent = waiting ? "Answer" : "Show";
  document.title = waiting ? "Eustace is asking" : "Eustace";
  if (mode === "input" && lastMode !== "input" && document.body.classList.contains("home")) loadHome();
  else if (document.body.classList.contains("map") && busy && S.status !== readAt && /^Reading \d+ of \d+/.test(S.status)) loadMap();   // each document's facts land on the map as it is read
  readAt = S.status;
  if (mode !== lastMode) drawBar();
  lastMode = mode;
  $("over").classList.toggle("on", !!S.ended || lost);
  if (S.ended) { try { window.close(); } catch (e) {} }
}

function apply(event) {
  const stick = nearEnd();
  if (event.t === "all") {
    S = event.state; lost = false; if (!opened) { useKept(); measure(); } drawAll(); drawBar(); drawState(); drawSide(); toEnd();
    // Eustace opens on Home when there are projects, unless a question is already waiting in the conversation
    if (!opened) { opened = true; if (S.start === "home" && S.mode !== "menu" && S.mode !== "line" && !S.ended) show("home"); }
    return;
  }
  if (event.t === "item") {
    const at = S.items.findIndex(i => i.n === event.item.n);
    if (at < 0) S.items.push(event.item); else S.items[at] = event.item;
    drawItem(event.item);
  } else if (event.t === "clear") { S.items = []; S.preview = ""; drawAll(); }
  else if (event.t === "drop") { S.items = S.items.filter(i => i.kind !== event.kind); for (const n of document.querySelectorAll(".item." + event.kind)) n.remove(); }
  else if (event.t === "hello") hello();   // /animation: asked for, so it plays whatever Windows says of animations
  else if (event.t === "did") { did(event); if (screen !== "talk") loadHome(); if (screen === "map") loadMap(); }
  else if (event.t === "box") { const box = $("box"); box.value = event.text + (box.value ? "\n" + box.value : ""); grow(); box.focus(); }
  else if (event.t === "set") {
    Object.assign(S, event.set);
    if ("preview" in event.set) drawPreview();
    if ("bar" in event.set || "status" in event.set) drawBar();
    if ("side" in event.set || "pane" in event.set || "side_has" in event.set) drawSide();
    drawState();
  }
  if (stick) toEnd();
}

function grow() { const box = $("box"); box.style.height = "auto"; box.style.height = Math.min(box.scrollHeight, innerHeight * 0.4) + "px"; }
function send(text, stay) {
  text = text == null ? $("box").value : text;
  if (!text.trim() || S.ended) return;
  if (text === $("box").value) { $("box").value = ""; grow(); }
  if (/^\/help\s*$/i.test(text)) { hideSuggest(); return show("help"); }   // typed /help is the Help screen, not the terminal's manual
  sent.push(text); if (sent.length > 200) sent.shift();
  sentAt = -1; hideSuggest();
  // a message Eustace did not take (too long, or the page lost it) goes back into the box: nothing typed is lost unsaid
  post("send", {text}).then(r => {
    if (r && r.ok) return;
    const box = $("box"); if (!box.value) { box.value = text; grow(); }
    say(text.length > SENT_LIMIT ? "That message is too long to send. Shorten it, or save it as a file and ask Eustace to read the file." : "That message was not sent. Try again.", box, true);
  });
  if (!stay && document.body.classList.contains("home")) show("talk"); toEnd();
}
// A button's command. It was not typed, so the conversation does not show it as typed. With stay, what it says
// comes back as a short note on this screen (the "did" event) and nothing moves; without, it runs in the conversation.
function run(command, stay, then, lists) {
  if (S.ended || !command) return;
  const data = {text: command, stay: !!stay}; if (then) data.then = then; if (lists) data.lists = true;
  post("do", data); if (!stay) { show("talk"); toEnd(); }
}
// What came of a press is said where it was pressed, under the row or the field it belongs to, and it stays there
// until the next press or another screen. Nothing pops up elsewhere and fades. The screens are drawn again from
// their data, so the place is kept as a description of the control (whereOf) and found again after each drawing.
const HOSTS = ".setrow, .row, .place, .mode, .settle, .pform, .keyrow, li, #compose";
const ROOTS = "#homein, #mappanel, #mapempty, #mapbar, dialog, #foot, #top";
let NOTE = null, pressed = null;
function whereOf(node) {
  if (!node || !node.isConnected) return null;
  const root = node.closest(ROOTS);
  return {root: root ? root.id : "", tag: node.tagName, id: node.id, data: JSON.stringify(node.dataset), label: node.getAttribute("aria-label") || node.title || node.textContent,
          shows: node.matches("select, [role=switch], [role=radio]")};   // the control shows its own state: a change that worked needs no sentence
}
function findAt(at) {
  if (!at) return null;
  if (at.id) return $(at.id);
  const root = at.root ? $(at.root) : document.body; if (!root) return null;
  const all = [...root.querySelectorAll(at.tag)];
  return (at.data !== "{}" && all.find(n => JSON.stringify(n.dataset) === at.data)) || all.find(n => (n.getAttribute("aria-label") || n.title || n.textContent) === at.label) || null;
}
function placeNote() {
  if (!NOTE) return;
  const node = findAt(NOTE.at), fallback = screen === "talk" ? $("compose") : screen === "map" ? $("mappanel").firstElementChild : $("homein").querySelector("h1");
  if (NOTE.el.isConnected && NOTE.by === (node || fallback)) return;
  NOTE.by = node || fallback; if (!NOTE.by) return;
  const host = !node ? fallback : node.closest("dialog") && node.matches("input, select, textarea") ? node : node.closest(HOSTS) || node;
  if (host.id === "compose") host.before(NOTE.el); else host.after(NOTE.el);
}
function clearNote() { if (NOTE) NOTE.el.remove(); NOTE = null; }
function say(text, node, bad) {
  clearNote(); if (!text) return;
  const e = document.createElement("div"); e.className = "said" + (bad ? " bad" : ""); e.setAttribute("role", bad ? "alert" : "status"); e.textContent = text;
  NOTE = {el: e, at: node ? whereOf(node) : pressed, by: null};
  placeNote();
}
const BUSY = "Eustace is working. Try again when it is done.";
for (const kind of ["click", "change"]) document.addEventListener(kind, e => {   // before any handler: the control this press is about, and the last press's note goes
  const control = e.target.closest && e.target.closest("button, select, [role=button], [data-command]");
  if (!control || (kind === "click" && control.tagName === "SELECT")) return;
  clearNote(); pressed = whereOf(control);
}, true);
document.addEventListener("input", e => { if (NOTE && NOTE.by === e.target) clearNote(); }, true);   // an answer being corrected: its error has been read
new MutationObserver(() => { if (NOTE && !NOTE.el.isConnected) placeNote(); }).observe(document.body, {childList: true, subtree: true});
// One way to say a day and a time everywhere: "Today 8:52 AM", "Tue, Dec 29", and the year only when it is not this one.
let TODAY = "";   // the day Eustace counts as today, once a screen has said it
function when(text, clock) {
  if (!text) return "";
  const t = String(text).trim().replace(" ", "T"), timed = /T\d\d:\d\d/.test(t), d = new Date(timed ? t : t.slice(0, 10) + "T12:00:00");
  if (isNaN(d)) return String(text);
  const now = TODAY ? new Date(TODAY + "T12:00:00") : new Date(), same = (a, b) => a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
  const hour = timed && clock !== false ? d.toLocaleTimeString(undefined, {hour: "numeric", minute: "2-digit"}) : "";
  if (same(d, now)) return hour ? "Today " + hour : "Today";
  const opts = {weekday: "short", month: "short", day: "numeric"}; if (d.getFullYear() !== now.getFullYear()) opts.year = "numeric";
  return d.toLocaleDateString(undefined, opts) + (hour ? ", " + hour : "");
}
function blank(title, text, button, command, stay) {   // a screen with nothing on it yet: what it is for, and the one thing to do
  const b = el("div", "blank"); b.appendChild(el("h3", "", title)); if (text) b.appendChild(el("p", "", text));
  if (button) { const go = el("button", "main", button); go.dataset.command = command; if (stay) go.dataset.stay = "1"; b.appendChild(go); }
  return b;
}
function matches() {
  const text = $("box").value;
  if (!/^\/\S*$/.test(text)) return [];
  return (S.commands || []).filter(([name]) => name.startsWith(text)).slice(0, 40);
}
function hideSuggest() { $("suggest").classList.remove("on"); pick = -1; }
function drawSuggest() {
  const found = matches(), box = $("suggest");
  if (!found.length || (found.length === 1 && found[0][0] === $("box").value)) return hideSuggest();
  box.textContent = "";
  found.forEach(([name, what], n) => {
    const row = el("div", n === pick ? "at" : ""); row.appendChild(el("b", "", name)); row.appendChild(el("span", "", what));
    row.addEventListener("mousedown", e => { e.preventDefault(); $("box").value = name + " "; hideSuggest(); $("box").focus(); });
    box.appendChild(row);
  });
  box.classList.add("on");
  const at = box.children[pick]; if (at) at.scrollIntoView({block: "nearest"});
}

$("box").addEventListener("input", () => { grow(); pick = -1; drawSuggest(); });
$("box").addEventListener("keydown", e => {
  const box = $("box"), open = $("suggest").classList.contains("on"), found = open ? matches() : [];
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    // the list is open: Enter takes the row picked, or the first when what is typed is only part of a command's name
    const whole = found.some(([name]) => name === box.value), take = pick >= 0 ? found[pick] : whole ? null : found[0];
    if (open && take) { box.value = take[0] + " "; hideSuggest(); } else send();
  } else if (open && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
    e.preventDefault(); pick = (pick + (e.key === "ArrowDown" ? 1 : -1) + found.length + (pick < 0 && e.key === "ArrowUp" ? 1 : 0)) % found.length; drawSuggest();
  } else if (open && e.key === "Tab") { e.preventDefault(); box.value = (found[Math.max(pick, 0)] || [box.value])[0] + " "; hideSuggest(); }
  else if (e.key === "ArrowUp" && sent.length && (!box.value || (sentAt >= 0 && box.value === sent[sentAt]))) {   // only over an empty box or a recalled message left as it was: never over something typed
    e.preventDefault(); if (sentAt < 0) { draft = box.value; sentAt = sent.length; }
    sentAt = Math.max(sentAt - 1, 0); box.value = sent[sentAt]; grow();
  } else if (e.key === "ArrowDown" && sentAt >= 0 && box.value === sent[sentAt]) {
    e.preventDefault(); sentAt += 1;
    if (sentAt >= sent.length) { sentAt = -1; box.value = draft; } else box.value = sent[sentAt]; grow();
  }
});
$("go").addEventListener("click", () => { send(); $("box").focus(); });
$("stop").addEventListener("click", () => post("stop"));
$("queued").addEventListener("click", e => { if (e.target.id === "unqueue") post("unqueue"); });
$("lineok").addEventListener("click", () => post("line", {id: (S.ask || {}).id, text: $("line").value}));
$("line").addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); $("lineok").click(); } });
$("choices").addEventListener("keydown", e => {
  const all = [...$("choices").children], at = all.indexOf(document.activeElement);
  if (["ArrowRight", "ArrowDown"].includes(e.key)) { e.preventDefault(); all[(at + 1) % all.length].focus(); }
  else if (["ArrowLeft", "ArrowUp"].includes(e.key)) { e.preventDefault(); all[(at - 1 + all.length) % all.length].focus(); }
});
document.addEventListener("keydown", e => {
  // a question with buttons is open and the focus is somewhere else (a click in the conversation): the arrow keys
  // and Enter go back to its buttons. Enter then only puts the focus there, so nothing is approved by a stray key.
  if (S.mode === "menu" && !S.ended && !$("card").contains(document.activeElement) && (document.activeElement !== $("box") || !$("box").value)
      && ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Enter", "Tab"].includes(e.key)) {
    const first = $("choices").children[(S.ask || {}).index || 0];
    if (first) { e.preventDefault(); first.focus(); }
    return;
  }
  if (e.key !== "Escape") return;
  if (!$("moremenu").hidden || !$("statepanel").hidden) return menus("");
  if (screen === "home" && homeAt != null && S.mode === "input") { e.preventDefault(); return leaveProject(); }   // Esc on a project's page goes back to Home
  if ($("suggest").classList.contains("on")) return hideSuggest();
  if (S.mode === "menu" || S.mode === "line" || S.mode === "busy") { e.preventDefault(); post("stop"); }
});
$("newtalk").addEventListener("click", () => { if (S.mode === "input") run("/new"); });
$("earlier").addEventListener("click", () => show("earlier"));
$("working").addEventListener("click", () => show("talk"));
function menus(which) {   // More and the status: one of them open at most, and a click elsewhere or Esc closes it
  for (const [button, panel] of [["more", "moremenu"], ["state", "statepanel"]]) {
    const open = which === button && $(panel).hidden; $(panel).hidden = !open; $(button).setAttribute("aria-expanded", String(open));
  }
}
$("more").addEventListener("click", e => { e.stopPropagation(); menus("more"); if (!$("moremenu").hidden && e.detail === 0) $("moremenu").firstElementChild.focus(); });   // detail 0: opened with a key
$("morewrap").addEventListener("focusout", e => { if (!$("moremenu").hidden && !$("morewrap").contains(e.relatedTarget)) menus(""); });
$("morewrap").addEventListener("keydown", e => {   // a menu: the arrow keys walk it, Home and End jump, Esc gives the focus back to More
  const items = [...$("moremenu").children], at = items.indexOf(document.activeElement);
  if (e.key === "Escape" && !$("moremenu").hidden) { e.preventDefault(); e.stopPropagation(); menus(""); $("more").focus(); return; }
  if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) return;
  if ($("moremenu").hidden) { if (e.key !== "ArrowDown" || e.target.id !== "more") return; menus("more"); }
  e.preventDefault();
  items[e.key === "Home" ? 0 : e.key === "End" ? items.length - 1 : at < 0 ? 0 : (at + (e.key === "ArrowDown" ? 1 : items.length - 1)) % items.length].focus();
});
$("state").addEventListener("click", e => { e.stopPropagation(); menus("state"); });
document.addEventListener("click", e => { if (!e.target.closest("#statepanel")) menus(""); for (const h of document.querySelectorAll(".hint.on")) if (!h.contains(e.target)) h.classList.remove("on"); });
$("talk").addEventListener("click", e => {
  const again = e.target.closest("[data-again]");
  if (again) { const failed = S.items.find(i => i.n === Number(again.dataset.again)); if (failed && S.mode === "input") send(failed.data.request); return; }
  const fill = e.target.closest("[data-fill]");
  if (fill) { $("box").value = fill.dataset.fill; grow(); $("box").focus(); return; }
  const act = e.target.closest("[data-run]");
  if (act) { if (S.mode === "input") run(act.dataset.run, act.dataset.stay === "1"); return; }
  const steps = e.target.closest("[data-steps]");
  if (steps) {
    const n = Number(steps.dataset.steps), open = !shownFolds.has(n); if (open) shownFolds.add(n); else shownFolds.delete(n);
    steps.setAttribute("aria-expanded", String(open));
    for (const node of document.querySelectorAll('#talk .item[data-fold="' + n + '"]')) node.classList.toggle("show", open);
    return;
  }
  const first = e.target.closest(".item.tool pre:first-child");
  if (first && !String(getSelection())) first.parentNode.classList.toggle("open");
});
$("updatenow").addEventListener("click", () => { if (S.mode === "input") run("/update"); });
$("updatelater").addEventListener("click", () => post("later", {version: (S.bar || {}).update}));
$("details").addEventListener("click", () => { $("details").setAttribute("aria-pressed", String(document.body.classList.toggle("details"))); });
// The colors follow Windows: light or dark, as its own setting says, with no switch of Eustace's to keep in step.
matchMedia("(prefers-color-scheme: light)").addEventListener("change", redraw);
redraw();
if (document.documentElement.dataset.hello === "full" && !still.matches) hello();

// A mark of a chart says what it is when the pointer is on it: data-tip, its first line in bold.
document.addEventListener("mousemove", e => {
  const mark = e.target.closest && e.target.closest("[data-tip]"), tip = $("tip");
  if (!mark) { tip.style.display = "none"; return; }
  if (tip.dataset.of !== mark.dataset.tip) { const [first, ...rest] = mark.dataset.tip.split("\n"); tip.textContent = ""; tip.appendChild(el("b", "", first)); tip.appendChild(document.createTextNode(rest.join("\n"))); tip.dataset.of = mark.dataset.tip; }
  tip.style.display = "block";
  const w = tip.offsetWidth, h = tip.offsetHeight;
  tip.style.left = Math.max(8, Math.min(innerWidth - w - 8, e.clientX + 14)) + "px"; tip.style.top = (e.clientY + 18 + h > innerHeight ? e.clientY - h - 10 : e.clientY + 18) + "px";
});
document.addEventListener("scroll", () => { $("tip").style.display = "none"; }, true);
// ---- home: today, the projects, one project. Everything from a record is put in as text, never as HTML ----
let homeAt = null;   // null: the lists; a number: that project's page
const openGroups = new Set();   // the groups of Home shown whole ("Show all")
function day(text) { return when(text, false); }
function days(n) { return n + (n === 1 ? " day" : " days"); }
function group(title, count, rows, empty, most) {
  const g = el("div", "group"), h = el("h3", "", title);
  if (count != null) h.appendChild(el("small", "", String(count)));
  g.appendChild(h);
  if (!rows.length && empty) g.appendChild(el("div", "empty", empty));
  const cut = most && rows.length > most && !openGroups.has(title);
  for (const row of cut ? rows.slice(0, most) : rows) g.appendChild(row);
  if (most && rows.length > most) { const all = el("button", "showall", cut ? "Show all " + rows.length : "Show fewer"); all.dataset.all = title; g.appendChild(all); }
  return g;
}
function merged(items) {
  // an action and the schedule step for the same work (same project, same words, same day) are one row: the first is kept, with the
  // other's number beside its own. Two actions with the same words stay two rows, and so does a task that comes round again on a later
  // day: the column chart counts them the same way (agent.board.ahead).
  const seen = new Map(), out = [];
  for (const item of items) {
    // the same day too: a task that comes round again ("Send the weekly report") is a row each time; two actions with the same words are two rows
    const key = item.number + "\n" + String(item.task || item.what).trim().toLowerCase() + "\n" + String(item.date || ""), first = seen.get(key);
    if (first && first.kind !== item.kind) {
      if (item.code && !first.codes.includes(item.code)) first.codes.push(item.code);
      if (first.kind === "step" && item.kind === "action") Object.assign(first, item, {codes: first.codes});   // the action says whose move it is and how late; the step gave its place in the list
      continue;
    }
    const row = Object.assign({}, item, {codes: [item.code, ...(item.also || [])].filter(Boolean)}); if (!first) seen.set(key, row); out.push(row);   // "also": the schedule step this action stands for
  }
  return out;
}
function itemRow(item, kind) {
  const row = el("button", "row"); row.dataset.project = item.number;
  const what = el("div", "what", item.task || item.what); row.title = item.task || item.what;
  if (item.codes && item.codes.length) what.appendChild(el("span", "code", item.codes.join(" \u00b7 ")));
  row.appendChild(what);
  const more = el("div", "more");
  more.appendChild(el("span", kind === "overdue" ? "late" : kind === "week" ? "" : "soon", said(item, kind)));
  more.appendChild(document.createTextNode("  \u00b7  " + item.project + (item.who ? "  \u00b7  " + owner(item) : "")));
  row.appendChild(more);
  return row;
}
function owner(item) {   // whose move it is, in one form: "Yours" or "Waiting on (name)". A tracker's own "WAITING ON INTERNAL" is said in sentence case.
  if (item.mine) return "Yours";
  let who = String(item.who).trim();
  if (/^WAITING ON\s/.test(who)) who = who.toLowerCase();   // only a tracker's own status is put in lower case: a name in capitals (ACME, IT) stays as written
  who = who.replace(/^waiting on\s+/i, "");
  return "Waiting on " + who;
}
// ---- Home is a dashboard: the one thing to start with, the counts, what the next two weeks hold, and every
// project's schedule on one time line. The lists it is made from are under it.
let dueTab = "";   // the list shown under the charts: "" is the first that has anything
let dueDay = "";   // the one day whose things that list shows instead, after its column in the chart was pressed: "" is no one day
const DAY = 86400000, dayNo = text => Math.round(Date.parse(String(text).slice(0, 10) + "T00:00:00Z") / DAY), dayText = n => new Date(n * DAY).toISOString().slice(0, 10);
function tag(kind, text) { return el("span", "tag " + kind, text); }
function key(color, text, hollow) { const k = el("span", "key"); const i = el("i", hollow ? "hollow" : ""); i.style.setProperty("--c", color); k.appendChild(i); k.appendChild(document.createTextNode(text)); return k; }
function said(item, kind) { return kind === "overdue" ? days(item.days) + " late" : kind === "waiting" ? "Waiting " + days(item.days) + (item.late ? ", " + days(item.late) + " late" : "") : kind === "due_today" ? "Due today" : "Due " + day(item.date); }
function firstThings(lists) {
  // what to start with: what the user has late, what the user has due today, what someone else has late (it needs a
  // nudge before the user's own work of later this week), then the user's week, then the rest of other people's
  const pick = (kind, mine) => lists[kind].filter(i => !!i.mine === mine).map(i => [kind, i]);
  return [...pick("overdue", true), ...pick("due_today", true), ...pick("overdue", false), ...pick("week", true), ...pick("due_today", false), ...pick("week", false)];
}
function firstCard(lists, t, rows) {
  const things = firstThings(lists), card = el("div", "card first");
  card.appendChild(el("h2", "", "Start here"));
  if (!things.length) {
    // "all clear" is said only of projects Eustace can read: one that is not set up, or whose record cannot be read, is not counted
    const unknown = (t.not_set_up || []).length + (t.problems || []).length, known = rows.length - unknown;
    if (unknown && known <= 0) {
      card.appendChild(el("div", "task", "Set up a project to see what is due"));
      card.appendChild(el("div", "say", unknown === 1 ? "Your project is not set up yet." : "None of your " + unknown + " projects is set up yet."));
      return card;
    }
    card.appendChild(el("div", "task", "Nothing is due this week"));
    if (!unknown) { const meta = el("div", "meta"); meta.appendChild(tag("fine", "All clear")); card.appendChild(meta); }
    else card.appendChild(el("div", "say", unknown === 1 ? "1 project is not counted: it is not set up or cannot be read." : unknown + " projects are not counted: they are not set up or cannot be read."));
    return card;
  }
  const [kind, item] = things[0];
  if (kind === "overdue") card.classList.add("overdue");
  card.appendChild(el("div", "task", item.task || item.what));
  const meta = el("div", "meta");
  meta.appendChild(tag(kind === "overdue" ? "late" : kind === "due_today" ? "soon" : "next", said(item, kind)));
  meta.appendChild(el("span", "", item.project)); if (item.who) meta.appendChild(el("span", "", owner(item)));
  if (item.codes && item.codes.length) meta.appendChild(el("span", "", item.codes.join(", ")));
  card.appendChild(meta);
  const acts = el("div", "acts"), open = el("button", "main", "Work on this"); open.dataset.command = "/project " + item.number;
  open.title = "The conversation moves to this project's folder";
  const see = el("button", "", "View project"); see.dataset.project = item.number; see.title = "This project's page: its actions, schedule, and files";
  acts.appendChild(open); acts.appendChild(see); card.appendChild(acts);
  if (things.length > 1) {
    const then = el("div", "then"); then.appendChild(el("h4", "", "Then"));
    for (const [k, i] of things.slice(1, 3)) {
      const b = el("button"); b.dataset.project = i.number; b.appendChild(el("span", "", i.task || i.what));
      b.appendChild(el("small", "", said(i, k) + (i.project === item.project ? "" : "  \u00b7  " + i.project))); b.title = (i.task || i.what) + "\n" + said(i, k) + ", " + i.project + (i.who ? ", " + owner(i) : ""); then.appendChild(b);
    }
    card.appendChild(then);
  }
  return card;
}
const DUE_TABS = [["overdue", "Overdue", "var(--red)", "Overdue"], ["due_today", "Due today", "var(--yellow)", "Due today"], ["week", "Next 7 days", "", "Next 7 days"], ["waiting", "Waiting 14+ days", "", "Waiting 14+ days"]];   // the tile and the tab say the same thing; drawHome puts in the number of days
const GREY = "color-mix(in srgb,var(--dim) 50%,var(--quiet))";   // a mark that is not the user's or is finished: 3 to 1 against the panel in both themes, which --quiet alone is not in light
function shownDue(lists) { return lists[dueTab] && lists[dueTab].length ? dueTab : (DUE_TABS.find(([name]) => lists[name].length) || [""])[0]; }
function aheadCard(lists, ahead) {
  const card = el("div", "card"), tiles = el("div", "tiles"), shown = dueDay ? "" : shownDue(lists);   // while one day's things are listed, no list's tile is lit
  for (const [name, title, color, label] of DUE_TABS) {
    // a tile opens its list under the charts; one that counts nothing has no list to open
    const n = lists[name].length, t = el("button", "tile" + (n ? "" : " none") + (n && name === shown ? " on" : ""));
    if (n) { t.dataset.due = name; t.title = "Show these in the list below"; } else t.disabled = true;
    if (n) t.setAttribute("aria-pressed", String(name === shown));   // the tile of the list shown under the charts
    const b = el("b"); if (n && color) { const i = el("i"); i.style.setProperty("--c", color); b.appendChild(i); } b.appendChild(document.createTextNode(String(n)));
    t.appendChild(b); t.appendChild(el("span", "", label)); tiles.appendChild(t);
  }
  card.appendChild(tiles);
  const h = el("h2", "", "Due in the next " + ahead.days.length + " days"), keys = el("span");
  keys.appendChild(key("var(--blue)", "Yours")); keys.appendChild(key(GREY, "Others")); h.appendChild(keys); card.appendChild(h);
  // what is overdue now stands left of Today: a chart of only what is to come looks calm beside 25 late things. It is on
  // the days' scale up to twice their tallest; past that its bar is full height with a break in it, and its number says the rest
  const late = lists.overdue.length, lateMine = lists.overdue.filter(i => i.mine).length, split = (mine, others) => [mine ? mine + " yours" : "", others ? others + " others" : ""].filter(Boolean).join(", ");
  const tallest = Math.max(1, ...ahead.days.map(d => d.mine + d.others)), most = Math.max(tallest, Math.min(late, tallest * 2)), unit = Math.min(22, 84 / most);
  const cols = el("div", "cols14"), names = el("div", "days14"); cols.style.setProperty("--n", ahead.days.length + (late ? 1 : 0)); names.style.setProperty("--n", ahead.days.length + (late ? 1 : 0));
  // a column with something in it is a button that lists its things under the charts, so the chart is a group of buttons, not one picture; an empty column is not a stop for the keyboard
  cols.setAttribute("role", "group");
  const spoken = [], them = n => n === 1 ? "it" : "them";
  if (late) {   // Late opens the Overdue list, whose tile and tab are lit then: the column is not lit too
    const col = el("button", "col14 late"); col.dataset.due = "overdue"; col.dataset.tip = "Overdue now\n" + split(lateMine, late - lateMine) + "\nClick to list " + them(late) + " below";
    col.setAttribute("aria-label", "Late: " + late + " (" + split(lateMine, late - lateMine) + "). Show " + them(late) + " in the list.");
    col.appendChild(el("em", "", String(late))); const bar = el("i", late > most ? "cut" : ""); bar.style.height = Math.max(4, Math.min(late, most) * unit - 2) + "px"; bar.style.setProperty("--c", "var(--red)"); col.appendChild(bar); cols.appendChild(col);
    const name = el("div", "late", "Late"); name.appendChild(el("small", "", "\u00a0")); names.appendChild(name);
  }
  ahead.days.forEach((d, n) => {
    const date = new Date(d.date + "T12:00:00"), total = d.mine + d.others, on = total && d.date === dueDay, col = el(total ? "button" : "div", "col14" + (on ? " on" : "")), off = [0, 6].includes(date.getDay());
    const full = date.toLocaleDateString(undefined, {weekday: "long", month: "long", day: "numeric"});
    col.dataset.tip = (n ? full : "Today, " + full) + "\n" + (total ? split(d.mine, d.others) + "\n" + (on ? "Click to go back to the lists" : "Click to list " + them(total) + " below") : "Nothing due");
    if (total) {
      col.dataset.day = d.date; col.setAttribute("aria-pressed", String(!!on)); col.setAttribute("aria-label", (n ? full : "Today, " + full) + ": " + total + " (" + split(d.mine, d.others) + "). Show " + them(total) + " in the list.");
      col.appendChild(el("em", "", String(total))); spoken.push((n ? full : "Today") + ": " + split(d.mine, d.others));
    }
    // the least height that can be seen is the whole column's, not each part's: a day of 2 is never taller than a day of 3
    // (a column too short for the 2px between its two parts has them touching: the second part is pulled up over the gap)
    const tall = Math.max(4, total * unit - 2), both = d.mine && d.others, gap = both && tall >= 8 ? 2 : 0, part = both ? Math.max(1, Math.min(tall - gap - 1, Math.round((tall - gap) * d.mine / total))) : tall;
    for (const [count, color, height] of [[d.others, GREY, both ? tall - gap - part : tall], [d.mine, "var(--blue)", part]]) if (count) { const bar = el("i"); bar.style.height = height + "px"; bar.style.setProperty("--c", color); if (both && !gap && color !== GREY) bar.style.marginTop = "-2px"; col.appendChild(bar); }
    cols.appendChild(col);
    // a weekend with nothing due is dimmed; the first of a month says the month, so "31, 1" is not read as one month
    const name = el("div", (off && !total ? "off" : "") + (n ? "" : " now") + (on ? " on" : ""), n ? date.toLocaleDateString(undefined, {weekday: "short"}).slice(0, 2) : "Today");
    name.appendChild(el("small", "", n && date.getDate() === 1 ? date.toLocaleDateString(undefined, {month: "short"}) + " 1" : String(date.getDate()))); names.appendChild(name);
  });
  cols.setAttribute("aria-label", (late ? "Overdue now: " + split(lateMine, late - lateMine) + ". " : "") + "Things due on each of the next " + ahead.days.length + " days. " + (spoken.join("; ") || "Nothing is due."));
  names.setAttribute("aria-hidden", "true");
  if (!spoken.length && !late) { cols.textContent = ""; cols.style.alignItems = "center"; cols.appendChild(el("div", "chartnone", "Nothing is due in the next " + ahead.days.length + " days.")); }
  card.appendChild(cols); card.appendChild(names);
  return card;
}
const LANES = 6;
function lanes(steps) {   // steps that run at the same time go on rows of their own, LANES at most: [the rows, the steps there was no row for]
  const rows = [], rest = [];   // "till" is the last day a step's marks reach: a late step's overrun runs on to today
  for (const step of steps.slice().sort((a, b) => a.from - b.from)) {
    let row = rows.find(r => r[r.length - 1].till < step.from);
    if (!row && rows.length < LANES) { row = []; rows.push(row); }
    (row || rest).push(step);
  }
  return [rows, rest];
}
const FLAG_SAYS = {RED: "Needs attention", AMBER: "Slipping", YELLOW: "Slipping", GREEN: "On track"};
const PLAN_KEYS = [[GREY, "Done"], ["var(--blue)", "Under way"], ["var(--blue)", "To come", true], ["var(--red)", "Late"]];   // "To come" is hollow, in the key as on the line
// A schedule as bars on a time line: Home draws every project's on one line, a project's page draws its own.
function planSteps(steps) {   // the steps that have a day, each with its first and last day as numbers
  return steps.filter(s => s.start || s.end).map(s => { const start = s.start || s.end, end = s.end || s.start; return Object.assign({}, s, {start, end, from: dayNo(start), to: Math.max(dayNo(end), dayNo(start))}); });
}
function planScale(steps, now) {
  // the time line: from six weeks back, or the first step if that is later, to the last step (at least four weeks on, at most six months)
  // a step that starts later than six months on does not stretch the line for everyone: its row says when it starts
  const first = Math.max(Math.min(now - 14, ...steps.map(s => s.from)), now - 42), last = Math.min(Math.max(now + 28, ...steps.filter(s => s.from <= now + 183).map(s => s.to + 1)), now + 183) + 3, span = last - first;
  return {now, first, last, at: n => Math.max(0, Math.min(100, (n - first) / span * 100))};
}
function planAxis(scale) {   // the months and Today along the top, and the lines they drop through the rows
  const {now, first, last, at} = scale, axis = el("div", "axis"), lines = el("div", "planlines");
  for (let d = new Date(dayText(first) + "T00:00:00Z"); dayNo(d.toISOString()) < last; d.setUTCDate(d.getUTCDate() + 1)) {
    if (d.getUTCDate() !== 1) continue;
    const x = at(dayNo(d.toISOString()));
    if (x < 96 && Math.abs(x - at(now)) > 7) { const m = el("span", "", d.toLocaleDateString(undefined, {month: "short", timeZone: "UTC"})); m.style.left = x + "%"; axis.appendChild(m); }
    const g = el("div", "grid"); g.style.left = x + "%"; lines.appendChild(g);
  }
  const t = el("span", "today", "Today"); t.style.left = at(now) + "%"; axis.appendChild(t);
  const line = el("div", "todayline"); line.style.left = at(now) + "%"; lines.appendChild(line);
  return [axis, lines];
}
function planTrack(all, scale, asOf) {   // one schedule's bars, or null when none of its steps is in the months shown. asOf: the day a schedule that cannot be read now was last seen
  // a late step that is not finished is always drawn, however long ago it was to end: its overrun reaches today
  const {now, first, last, at} = scale, steps = all.map(s => Object.assign({}, s, {till: !s.done && s.late ? Math.max(s.to, now - 1) : s.to})), mine = steps.filter(s => s.till >= first && s.from <= last);
  if (!mine.length) return null;
  const track = el("div", "track"), done = all.filter(s => s.done).length;
  track.setAttribute("role", "img"); track.setAttribute("aria-label", "Schedule" + (asOf ? " as of " + day(asOf) : "") + ": " + done + " of " + all.length + " steps done. " + all.filter(s => !s.done).map(s => s.name + (s.late ? ", " + days(s.late) + " late" : ", ends " + day(s.end))).join("; "));
  const [rows, rest] = lanes(mine);
  for (const lane of rows) {
    const l = el("div", "lane");
    for (const s2 of lane) {
      const state = s2.done ? "done" : s2.late ? "late" : s2.state === "now" ? "now" : "planned", bar = el("div", "bar " + state);
      const x = at(s2.from), w = at(s2.to + 1) - x; bar.style.left = x + "%"; bar.style.width = w + "%";
      // a bar that runs off either end of the time line has a square end and a small mark there: it goes on
      if (s2.from < first) bar.classList.add("cutl"); if (s2.to + 1 > last) bar.classList.add("cutr");
      bar.dataset.tip = "Step " + s2.n + ": " + s2.name + "\n" + (s2.owner ? s2.owner + "\n" : "") + (s2.start === s2.end ? day(s2.start) : day(s2.start) + " to " + day(s2.end)) + "\n"
        + (s2.done ? "Done" : s2.late ? days(s2.late) + " late" : s2.state === "now" ? "Under way" : "To come") + (asOf ? "\nAs last seen on " + day(asOf) : "");
      if (s2.to + 1 > first) l.appendChild(bar);   // one that ended before the time line starts has only its overrun to show
      if (state === "late" && now > s2.to + 1) { const over = el("div", "bar over"); over.style.left = at(s2.to + 1) + "%"; over.style.width = at(now) - at(s2.to + 1) + "%"; over.dataset.tip = bar.dataset.tip; if (s2.to + 1 <= first) over.classList.add("cutl"); l.appendChild(over); }
    }
    track.appendChild(l);
  }
  if (rest.length) {   // more at once than there are rows for: one bar over the days they cover, and how many they are
    const l = el("div", "lane"), bar = el("div", "bar more"), a = Math.min(...rest.map(s => s.from)), z = Math.max(...rest.map(s => s.till));
    bar.style.left = at(a) + "%"; bar.style.width = at(z + 1) - at(a) + "%"; if (a < first) bar.classList.add("cutl"); if (z + 1 > last) bar.classList.add("cutr");
    bar.dataset.tip = rest.length + " more " + (rest.length === 1 ? "step runs" : "steps run") + " at the same time\n" + rest.slice(0, 6).map(s => "Step " + s.n + ": " + s.name).join("\n") + (rest.length > 6 ? "\nand " + (rest.length - 6) + " more" : "") + "\nSee the project for all of them";
    l.appendChild(bar); track.appendChild(l);
  }
  return track;
}
// The projects that need the user come first: needs attention (or cannot be read), then slipping, then on track, then
// the ones not set up. Inside each they keep the order the board gives them, which is by name.
const need = p => !p.set_up ? 3 : p.error ? 0 : p.flag === "RED" ? 0 : p.flag === "AMBER" || p.flag === "YELLOW" ? 1 : 2;
const PLAN_ROWS = 6;   // projects shown before "Show all": more when more than that need attention or are slipping
function planCard(board, plans, today) {
  const card = el("div", "card plan"), sets = plans.map(p => [p, planSteps(p.steps)]), of = new Map(sets.map(([p, steps]) => [p.number, steps]));
  // a project whose folder cannot be reached now has number 0, as every such project does: its last-seen schedule is found by its folder
  const stepsOf = p => p.number ? of.get(p.number) || [] : (sets.find(([q]) => !q.number && q.folder === p.folder) || [null, []])[1];
  const rows = board.map((p, n) => [need(p), n, p]).sort((a, b) => a[0] - b[0] || a[1] - b[1]).map(r => r[2]);
  const h = el("h2", "", "Projects"), keys = el("span");
  const steps = sets.flatMap(([, s]) => s), scale = planScale(steps, dayNo(today));
  if (steps.length) for (const [c, t, hollow] of PLAN_KEYS) keys.appendChild(key(c, t, hollow));
  h.appendChild(keys); card.appendChild(h);
  const body = el("div", "planbody");
  if (steps.length) {
    const head = el("div", "planhead"), [axis, lines] = planAxis(scale); head.appendChild(el("div")); head.appendChild(axis);
    card.appendChild(head); body.appendChild(lines);
  }
  const most = Math.max(PLAN_ROWS, rows.filter(p => need(p) < 2).length), cut = rows.length > most + 1 && !openGroups.has("Projects");
  for (const p of cut ? rows.slice(0, most) : rows) {
    const row = el("div", "planrow"); row.dataset.project = p.number; row.setAttribute("role", "button"); row.tabIndex = 0;
    const ok = p.set_up && !p.error, name = el("div", "planname"), l1 = el("div", "l1");
    const dot = el("span", "dot " + (ok ? p.flag || "" : p.error ? "RED" : "")); l1.appendChild(dot);
    if (ok && FLAG_SAYS[p.flag]) dot.dataset.tip = FLAG_SAYS[p.flag] + (p.why ? "\n" + p.why.charAt(0).toUpperCase() + p.why.slice(1) : "");
    const title = el("span", "name", p.name); title.title = p.name; l1.appendChild(title); if (p.here) l1.appendChild(el("span", "here", "Open now"));
    name.appendChild(l1);
    const more = !p.set_up ? "Not set up yet" : p.error ? "Its record cannot be read" : p.next ? p.next.task : p.open ? p.open + " open" : "Nothing open";
    const l2 = el("div", "more"); l2.title = p.error || more;
    if (ok && p.late) l2.appendChild(el("span", "count late", p.late + " late"));
    if (ok && p.unfiled) l2.appendChild(el("span", "count", p.unfiled + " to file"));
    l2.appendChild(document.createTextNode(more + (p.as_of ? "  \u00b7  as of " + day(p.as_of) : "")));
    name.appendChild(l2);
    row.appendChild(name);
    const all = stepsOf(p);
    let track = planTrack(all, scale, p.as_of);
    if (!track) {
      // nothing to draw: the row says why, so that an empty line is never read as "nothing planned"
      const next = all.filter(s => !s.done && s.from > scale.last).sort((a, b) => a.from - b.from)[0], none = el("div", "none");
      const why = !p.set_up ? "" : p.error ? p.error : p.as_of && !all.length ? "This project's folder cannot be reached now" : next ? "Next step starts " + day(next.start) : all.length && all.every(s => s.done) ? "Every step is done" : all.length ? "No step in these months" : "No schedule yet";
      if (why) { const say = el("span", "", why); say.title = why; none.appendChild(say); }
      if (!p.set_up) { const set = el("button", "", "Set up"); set.dataset.command = "/project " + p.number; set.dataset.then = "/project setup"; set.title = "Eustace writes this project's record from what is in its folder, and asks before it saves"; none.appendChild(set); }
      track = el("div", "track"); track.appendChild(none);
    }
    row.appendChild(track);
    if (p.set_up && !p.here) {
      const go = el("button", "go", "Work here"); go.dataset.command = "/project " + p.number; go.title = "The conversation moves to this project's folder";
      row.appendChild(go);
    }
    body.appendChild(row);
  }
  card.appendChild(body);
  if (rows.length > most + 1) { const all = el("button", "showall", cut ? "Show all " + rows.length + " projects" : "Show fewer"); all.dataset.all = "Projects"; card.appendChild(all); }
  return card;
}
function dueCard(lists, ahead) {
  const card = el("div", "card"); card.id = "due"; card.appendChild(el("h2", "", "What is due"));
  const one = dueDay && ahead.days.find(d => d.date === dueDay), shown = one ? "" : shownDue(lists);
  const tabs = el("div", "tabs");
  for (const [name, label] of DUE_TABS) {
    if (!lists[name].length) continue;
    const b = el("button", name === shown ? "on" : "", label); b.dataset.due = name; b.setAttribute("aria-pressed", String(name === shown));
    b.appendChild(el("small", "", String(lists[name].length))); tabs.appendChild(b);
  }
  if (!shown && !one) { card.appendChild(el("div", "empty", "Nothing is overdue, due this week, or waiting on someone else.")); return card; }
  if (tabs.firstChild) card.appendChild(tabs);
  if (one) {   // a column of the chart was pressed: that day's things alone, with the way back to the lists said beside it. No tab is lit, and any tab is a way back too
    const line = el("div", "oneday"); line.setAttribute("role", "status"); line.appendChild(el("span", "", "Showing what is due " + (dueDay === TODAY ? "today" : "on " + day(dueDay))));
    const back = el("button", "", "Back to the lists"); back.dataset.day = ""; line.appendChild(back); card.appendChild(line);
  }
  // a day's things come already paired (agent.board.ahead), one for each the column counts; merged only puts each one's numbers together, as it does for the lists
  const items = one ? merged(one.items || []) : lists[shown], kind = one ? (dueDay === TODAY ? "due_today" : "week") : shown, name = one ? "day " + dueDay : shown, cut = items.length > 5 && !openGroups.has(name);
  for (const item of cut ? items.slice(0, 5) : items) card.appendChild(itemRow(item, kind));
  if (items.length > 5) { const all = el("button", "showall", cut ? "Show all " + items.length : "Show fewer"); all.dataset.all = name; card.appendChild(all); }
  return card;
}
function drawHome(data) {
  // drawing again throws away the button that was pressed: remember which list's tile or tab had the focus, and give it back below
  const root = $("homein"), had = root.contains(document.activeElement) && document.activeElement.dataset.due ? [document.activeElement.dataset.due, document.activeElement.classList.contains("tile")] : null;
  const hadDay = root.contains(document.activeElement) && document.activeElement.dataset.day != null ? document.activeElement.dataset.day : null;   // the same for a day's column of the chart, and for the way back from one day
  root.textContent = "";
  if (data.error) { root.appendChild(el("div", "empty", "Home could not be read: " + data.error)); return; }
  const t = data.today, b = data.board;
  TODAY = t.day;
  const lists = {overdue: merged(t.overdue), due_today: merged(t.due_today), week: merged(t.week), waiting: merged(t.waits || t.waiting)};
  DUE_TABS[3][1] = DUE_TABS[3][3] = "Waiting " + (data.wait_days || 14) + "+ days";
  // one small line: the thing to start with is the largest text on the screen, not the greeting
  root.appendChild(el("h1", "hello", [data.greeting || "Today", new Date(t.day + "T12:00:00").toLocaleDateString(undefined, {weekday: "long", month: "long", day: "numeric"}),
    b.rows.length ? b.rows.length + (b.rows.length === 1 ? " project" : " projects") : ""].filter(Boolean).join("  \u00b7  ")));
  if (!b.rows.length) {
    // a folder is chosen and nothing in it counts as a project: say so, or the same button would only bring the same screen back
    const kept = data.folders || [];
    if (kept.length) root.appendChild(blank("No projects found in " + kept.join(", "), "A folder shows here once it holds a tracker workbook (an Excel file with your actions). "
      + "To start one, open the folder in the conversation and ask Eustace to set it up as a project.", "Choose another folder", "/project folder choose", true));
    else root.appendChild(blank("No projects yet", "Pick the folder that holds your project folders. Each project then shows here with what is due.",
      "Choose your projects folder", "/project folder choose", true));
    return;
  }
  if (dueDay && !data.ahead.days.some(d => d.date === dueDay && d.mine + d.others)) dueDay = "";   // the day has gone by, or nothing is due on it any more
  const dash = el("div", "dash"); dash.appendChild(firstCard(lists, t, b.rows)); dash.appendChild(aheadCard(lists, data.ahead)); root.appendChild(dash);
  root.appendChild(planCard(b.rows, data.ahead.plans, t.day));
  const also = [], numberOf = name => (b.rows.find(r => r.name === name && r.number) || {}).number;
  const alsoRow = (name, text, cls) => { const n = numberOf(name), row = el(n ? "button" : "div", "row" + cls, text); if (n) row.dataset.project = n; return row; };   // a line about a project opens it
  for (const [name, n] of t.unfiled) also.push(alsoRow(name, n + (n === 1 ? " file" : " files") + " to file in " + name, ""));
  for (const [name, why] of t.problems) also.push(alsoRow(name, name + ": " + why, " late"));

  if (b.no_project) also.push(el("div", "row", b.no_project + (b.no_project === 1 ? " conversation is" : " conversations are") + " not in a project"));
  const any = dueDay || DUE_TABS.some(([name]) => lists[name].length);   // with nothing in any list, "Start here" has already said so; a day past the week can still be listed
  const under = el("div"); if (any) under.appendChild(dueCard(lists, data.ahead));
  const side = el("div", "stack"), mail = mailCard(data, b.rows); if (mail) side.appendChild(mail);
  if (also.length) { const card = el("div", "card"); card.appendChild(el("h2", "", "Also")); for (const row of also) card.appendChild(row); side.appendChild(card); }
  if (side.firstChild) { if (any) under.className = "cols due"; under.appendChild(side); }
  root.appendChild(under);
  if (had) {   // a pressed tile hands the focus to the tab of the list it opened; a tile that was only stood on keeps it
    const find = kind => root.querySelector(kind + '[data-due="' + had[0] + '"]'), to = had[1] && had[0] !== dueTab ? find(".tile") : find("#due .tabs button") || find(".tile");
    if (to) to.focus({preventScroll: true});
  }
  // a pressed day keeps the keyboard on its column; the way back hands it to the tab of the list that is shown again
  if (hadDay != null) { const to = (hadDay && root.querySelector('.col14[data-day="' + hadDay + '"]')) || root.querySelector("#due .tabs button.on") || root.querySelector("#due .tabs button"); if (to) to.focus({preventScroll: true}); }
}
// Email on Home: what Eustace filed today, each with a way to say it went to the wrong project, and the emails it
// asks about. The card is there only when it has one of the two: "nothing was filed" is not news.
let wrongOpen = "";   // the filed email whose "Wrong project" choices are showing
function mailCard(data, rows) {
  const asks = data.mail || [], today = (data.mail_filed || []).filter(f => String(f.at).slice(0, 10) === TODAY), st = data.mail_status || {};
  if (!asks.length && !today.length) return null;
  const card = el("div", "card mail"), h = el("h2", "", "Email");
  if (st.at) h.appendChild(el("span", "", st.said ? "Outlook could not be read at " + when(st.at).replace(/^Today /, "") : "Checked " + when(st.at)));
  card.appendChild(h);
  if (asks.length) {
    card.appendChild(el("h4", "", asks.length === 1 ? "1 email might belong to a project" : asks.length + " emails might belong to a project"));
    const cut = asks.length > 3 && !openGroups.has("Asks");
    for (const m of cut ? asks.slice(0, 3) : asks) card.appendChild(askRow(m));
    if (asks.length > 3) { const all = el("button", "showall", cut ? "Show all " + asks.length : "Show fewer"); all.dataset.all = "Asks"; card.appendChild(all); }
  }
  if (today.length) {
    card.appendChild(el("h4", "", "Filed today")).appendChild(el("small", "", String(Math.max(today.length, st.today || 0))));
    const cut = today.length > 4 && !openGroups.has("Filed"), others = rows.filter(p => p.set_up && !p.error && p.number);
    for (const f of cut ? today.slice(0, 4) : today) {
      const r = el("div", "row filedrow"), text = el("div"), what = el("div", "what", f.subject || "(no subject)"); what.title = f.subject || "";
      text.appendChild(what); text.appendChild(el("div", "more", (f.project || "A project that is gone") + "  \u00b7  " + when(f.at).replace(/^Today /, "") + (f.there ? "" : "  \u00b7  its copy is no longer there")));
      r.appendChild(text);
      const id = String(f.id || "").toLowerCase();
      if (id && f.there) {
        const open = wrongOpen === id, b = el("button", "", "Wrong project"); b.dataset.wrong = id; b.setAttribute("aria-expanded", String(open)); r.appendChild(b);
        if (open) {
          // where it should have gone, or nowhere: Eustace's copy is moved or removed, and the email itself stays in Outlook
          const fix = el("div", "acts"), pick = el("select"), move = el("button", "main", "Move"), out = el("button", "", "Not a project email");
          pick.setAttribute("aria-label", "The project this email belongs to"); pick.appendChild(new Option("Move to\u2026", ""));
          for (const p of others) if (p.name !== f.project) pick.appendChild(new Option(p.name, String(p.number)));
          move.disabled = true; move.dataset.stay = "1"; move.dataset.wrongmove = id;
          out.dataset.command = "/mail wrong " + id; out.dataset.stay = "1"; out.title = "Removes the copy Eustace saved in the project. The email stays in Outlook.";
          if (pick.options.length > 1) { fix.appendChild(pick); fix.appendChild(move); } fix.appendChild(out); r.appendChild(fix);
        }
      }
      card.appendChild(r);
    }
    if (today.length > 4) { const all = el("button", "showall", cut ? "Show all " + today.length : "Show fewer"); all.dataset.all = "Filed"; card.appendChild(all); }
  }
  return card;
}
// An email Eustace did not file by itself because its subject line says too little: one click says where it goes.
function askRow(m) {
  const r = el("div", "row setrow askrow"), text = el("div"), acts = el("div", "acts");
  text.appendChild(el("div", "what", m.subject || "(no subject)")); text.appendChild(el("div", "more", when(m.received) + (m.why ? "  \u00b7  Mentions " + m.why : "")));
  for (const p of m.projects) { const b = el("button", "", p.name); b.dataset.command = "/mail yes " + m.id + " " + p.number; b.dataset.stay = "1"; b.title = "Saves the email in this project's folder"; acts.appendChild(b); }
  const no = el("button", "", "None of these"); if (m.projects.length < 2) no.textContent = "Not this project";
  no.dataset.command = "/mail no " + m.id; no.dataset.stay = "1"; no.title = "Leaves the email alone, and this conversation is not asked about again"; acts.appendChild(no);
  r.appendChild(text); r.appendChild(acts);
  return r;
}
// Project email is filed while the window is open and nothing is going on: the page only says when, Eustace decides
// whether (/mail auto). Never while a request runs, a question is open, something is typed, or a screen is being edited.
let mailAsked = Date.now();
setInterval(() => {
  const every = __MAIL_EVERY__ * 1000;
  if (Date.now() - mailAsked < every || S.ended || S.mode !== "input" || $("box").value || !["home", "talk"].includes(screen)) return;
  mailAsked = Date.now(); post("do", {text: "/mail auto", stay: true});
}, 60000);
function cells(row, values) { for (const v of values) { const td = el("td", v[1] || "", v[0]); row.appendChild(td); } return row; }
function drawProject(p) {
  const root = $("homein"); root.textContent = "";
  const back = el("button", "", "\u2190 Home"); back.id = "back"; root.appendChild(back);
  if (!p || p.error) { root.appendChild(el("div", "empty", p ? "This project could not be read: " + p.error : "That project is no longer on the list.")); return; }
  const d = p.digest || {};
  const head = el("div", "head");
  const flag = d.error ? "RED" : p.flag || d.flag || "", why = p.why || d.why || "";
  const dot = el("span", "dot " + flag); if (FLAG_SAYS[flag] && !d.error) dot.dataset.tip = FLAG_SAYS[flag] + (why ? "\n" + why.charAt(0).toUpperCase() + why.slice(1) : "");
  const h = el("h1"); h.appendChild(dot); h.appendChild(document.createTextNode(p.name)); head.appendChild(h);
  if (p.set_up && !p.here) { const open = el("button", "main", "Work in this project"); open.dataset.command = "/project " + p.number; open.title = "The conversation moves to this project's folder"; head.appendChild(open); }
  else if (p.here) head.appendChild(el("span", "here", "Open now"));
  root.appendChild(head);
  // why the project has its color comes first: it is what the page is opened for. The folder follows.
  root.appendChild(el("div", "sub", (why ? why.charAt(0).toUpperCase() + why.slice(1) + "  \u00b7  " : "") + p.folder));
  if (!p.set_up) {
    const none = blank("Not set up yet", "This folder has no project record yet. Eustace writes one from what is in the folder, and asks before it saves.", "Set up", "/project " + p.number);
    none.querySelector("button").dataset.then = "/project setup"; root.appendChild(none); return;
  }
  if (d.error) { root.appendChild(el("div", "empty late", d.error)); return; }
  const cols = el("div", "cols"), left = el("div", "pane"), right = el("div", "pane");
  const acts = el("table", "plain"); cells(acts.appendChild(el("tr")), [["Action"], ["Who"], ["Due"]]).querySelectorAll("td").forEach(td => { const th = el("th", "", td.textContent); td.replaceWith(th); });
  // a row is a way in: it opens the conversation, in this project, with the action named and nothing sent
  const ask = (tr, what) => { tr.dataset.example = "About " + what + ": "; if (!p.here) tr.dataset.open = "/project " + p.number; tr.tabIndex = 0; tr.setAttribute("role", "button"); tr.title = "Ask Eustace about this"; return tr; };
  // what is late comes first, the latest at the top; then by the day it is due; what has no day is last
  const order = d.actions.map((a, n) => [a, n]).sort(([a, i], [c, j]) => (c.overdue || 0) - (a.overdue || 0) || (a.due || "9999").localeCompare(c.due || "9999") || i - j).map(r => r[0]);
  for (const a of order) ask(cells(acts.appendChild(el("tr")), [[a.id + "  " + a.task], [a.mine ? "Yours" : /^WAITING ON\s/.test(a.who) ? a.who.charAt(0) + a.who.slice(1).toLowerCase() : a.who], [a.overdue ? days(a.overdue) + " late" : a.due ? day(a.due) : "No date", "n " + (a.overdue ? "late" : "")]]), (a.id + " (" + a.task + ")").trim());
  const ag = group("Open actions", d.actions.length, [], d.actions.length ? null : "No open actions."); if (d.actions.length) ag.appendChild(acts); left.appendChild(ag);
  const todo = d.steps.filter(s => !s.done);
  if (d.steps.length) {
    const st = el("table", "plain"); cells(st.appendChild(el("tr")), [["Step"], ["Owner"], ["When"]]).querySelectorAll("td").forEach(td => { const th = el("th", "", td.textContent); td.replaceWith(th); });
    // each date holds together, so a narrow column breaks the line at "to" and never cuts a date off
    const hold = text => text.replace(/ /g, "\u00a0"), span = s2 => !s2.start || !s2.end || s2.start === s2.end ? hold(day(s2.end || s2.start)) : hold(day(s2.start)) + " to " + hold(day(s2.end));
    const whole = openGroups.has("Schedule");
    for (const s2 of whole ? todo : todo.slice(0, 12)) {
      const tr = ask(cells(st.appendChild(el("tr")), [[s2.n + "  " + s2.name], [s2.mine ? "Yours" : s2.owner], [span(s2), "when " + (s2.late ? "late" : "")]]), "step " + s2.n + " (" + s2.name + ")");
      if (s2.late) tr.lastChild.appendChild(el("small", "", days(s2.late) + " late"));
    }
    const sg = group("Schedule", todo.length ? todo.length + " of " + d.steps.length + " to go" : "all " + d.steps.length + " done", [], todo.length ? null : "Every step is done.");
    // the schedule as Home draws it, above its table: the whole of it, done steps too
    const all = planSteps(d.steps), scale = planScale(all, dayNo(String(p.day || TODAY))), track = all.length && planTrack(all, scale);
    if (track) {
      const solo = el("div", "solo"), head = el("div", "planhead"), [axis, lines] = planAxis(scale), body = el("div", "planbody"), row = el("div", "planrow"), keys = el("div", "keys");
      head.appendChild(axis); solo.appendChild(head); body.appendChild(lines); row.appendChild(track); body.appendChild(row); solo.appendChild(body);
      for (const [c, t, hollow] of PLAN_KEYS) keys.appendChild(key(c, t, hollow)); solo.appendChild(keys); sg.appendChild(solo);
    }
    if (todo.length) sg.appendChild(st);
    if (todo.length > 12) { const all = el("button", "showall", whole ? "Show fewer" : "Show all " + todo.length); all.dataset.all = "Schedule"; sg.appendChild(all); }
    left.appendChild(sg);
  }
  if (d.unfiled.length) left.appendChild(group("To file", d.unfiled.length, d.unfiled.map(n => el("div", "row", n)), null, 12));
  const facts = d.overview.map(([k, v]) => { const r = el("div", "row"); r.appendChild(el("div", "more", k)); r.appendChild(el("div", "", v)); return r; });
  if (d.last && d.last.length) { const r = el("div", "row"); r.appendChild(el("div", "more", "Last logged, " + day(d.last[0]))); r.appendChild(el("div", "", d.last[1])); facts.push(r); }
  if (facts.length) right.appendChild(group("Overview", null, facts));
  if (d.notes.length) right.appendChild(group("Notes for Eustace", d.notes.length, d.notes.map(([n]) => el("div", "row", n)), null, 8));
  right.appendChild(group("Conversations", p.chats.length, p.chats.map(c => {
    const r = el("button", "row"); r.dataset.command = "/resume " + c.n; r.appendChild(el("div", "what", c.title || "Conversation " + c.n)); r.appendChild(el("div", "more", when(c.when))); return r;
  }), "No saved conversations in this project yet.", 12));
  cols.appendChild(left); cols.appendChild(right); root.appendChild(cols);
}
// ---- settings: each control changes its setting where it is. Nothing here moves to another screen. ----
function setRow(label, value, control) {
  const r = el("div", "row setrow"), text = el("div"); text.appendChild(el("div", "", label)); if (value) text.appendChild(el("div", "more", value)); r.appendChild(text);
  if (control) r.appendChild(control);
  return r;
}
function switchOf(on, command, label) {   // a switch runs the setting's own command and stays on this screen
  const b = el("button", "switch"); b.setAttribute("role", "switch"); b.setAttribute("aria-checked", String(!!on)); b.setAttribute("aria-label", label);
  b.dataset.command = command + (on ? " off" : " on"); b.dataset.stay = "1";
  return b;
}
function stayButton(label, command) { const b = el("button", "", label); b.dataset.command = command; b.dataset.stay = "1"; return b; }
let settingsDrawn = 0;
function controlKey(e) { return !e || !$("homein").contains(e) ? "" : e.id || e.dataset.mode || e.getAttribute("aria-label") || e.title || e.textContent; }
function drawSettings(d) {
  const root = $("homein"), had = controlKey(document.activeElement); root.textContent = "";
  settingsDrawn = performance.now();
  if (had) setTimeout(() => { const again = [...root.querySelectorAll("button, select")].find(e => !e.disabled && controlKey(e) === had); if (again && screen === "set") again.focus({preventScroll: true}); }, 0);
  if (!d || d.error) { root.appendChild(el("div", "empty", "Settings could not be read" + (d ? ": " + d.error : "."))); return; }
  root.appendChild(el("h1", "", "Settings"));
  const col = el("div", "pane"); col.style.maxWidth = "720px"; col.style.marginTop = "14px";
  services = d.services || []; services.current = d.service_url;
  const model = el("select"); model.id = "setmodel"; model.setAttribute("aria-label", "Model");
  for (const [id, label] of d.models) model.appendChild(new Option(label, id, false, id === d.model));
  col.appendChild(group("AI service", null, [
    (() => { const b = el("button", "", "Change"); b.id = "newsvc"; b.disabled = !!d.service_fixed; if (d.service_fixed) b.title = d.service_fixed;
             return setRow("Service", d.service === "the AI service" ? d.service_url : d.service, b); })(),
    setRow("Model", "", model),
    ...(d.credits ? [setRow("Credits", d.credits)] : []),   // no row for what the service has not said
    (() => { const r = setRow("API key", d.api.replace(/^API key /, "").replace(/^./, c => c.toUpperCase()), stayButton("Check now", "/key"));
             const b = el("button", "", "Replace key"), two = el("span", "pair"); b.id = "newkey"; two.appendChild(b); two.appendChild(r.lastChild); r.appendChild(two); return r; })()]));
  // Permissions: how Eustace asks (one of two ways), what that means for each thing it does, and what was allowed for good
  const mode = el("div", "mode"); mode.setAttribute("role", "radiogroup"); mode.setAttribute("aria-label", "When Eustace asks");
  const blocked = d.elevated ? "Auto mode is not available while Eustace runs as Administrator." : d.no_auto;   // why Auto mode cannot be chosen, or ""
  for (const [on, title, text] of [[false, "Ask first", "Eustace shows each change and each command, and waits for your yes."],
                                   [true, "Auto mode", "Until Eustace closes, it reads and saves files, and runs commands that only look things up, without asking."]]) {
    const b = el("button"); b.setAttribute("role", "radio"); b.setAttribute("aria-checked", String(d.auto === on)); b.dataset.mode = on ? "auto" : "ask";
    b.tabIndex = d.auto === on ? 0 : -1;   // one stop for the pair; the arrow keys move between the two
    b.appendChild(el("b", "", title)); b.appendChild(el("span", "", text));
    if (on && blocked) b.disabled = true; else if (d.auto !== on) { b.dataset.command = "/auto " + (on ? "on" : "off"); b.dataset.stay = "1"; }
    mode.appendChild(b);
  }
  const asks = el("div", "asks");
  for (const a of d.asks) {
    const what = el("div", "", a.what), notes = [a.note, a.rules && a.asks ? "Except what is under Always allowed" : ""].filter(Boolean);
    if (notes.length) what.appendChild(el("small", "", notes.join(". ")));
    const say = el("div", "say"); say.appendChild(tag(a.asks ? "" : "next", a.asks ? "Asks first" : "Goes ahead"));
    asks.appendChild(what); asks.appendChild(say);
  }
  const perms = group("Permissions", null, [mode]);
  if (blocked) perms.appendChild(el("div", "empty", blocked));
  if (d.folders.length) {
    perms.appendChild(d.projects.off ? setRow("In your projects folder", "Eustace asks before each change, because " + d.projects.off.replace(/^This PC/, "this PC"))
      : d.projects.asks.length === d.folders.length ? setRow("In your projects folder", "Eustace asks before each change, as anywhere else")
      : setRow("In your projects folder", "Eustace saves documents, reads files and runs commands that only look things up, without asking first", switchOf(d.projects.on, "/permissions projects", "Work in your projects folder without asking")));
    for (const [folder, why] of d.projects.asks) perms.appendChild(setRow("Still asks in", folder + ", because the folder " + why));
  }
  const now = el("h3", "", "What Eustace asks about now"); now.style.borderTop = "1px solid var(--line)"; perms.appendChild(now); perms.appendChild(asks);
  if (d.session.length) perms.appendChild(setRow("Not asked again in this conversation", d.session.join(", ")));
  col.appendChild(perms);
  // a saved rule is one thing Eustace may do in one folder, or one command: the folders first, each with all it may do there
  const places = new Map(), commands = [], other = [], bad = [];
  for (const rule of d.rules) {
    if (!rule.valid) bad.push(rule); else if (rule.kind === "command") commands.push(rule); else if (rule.kind === "other") other.push(rule);
    else { const key = rule.kind + "\n" + rule.target; if (!places.has(key)) places.set(key, []); places.get(key).push(rule); }
  }
  const remove = (rule, label) => { const b = el("button", "", label); b.dataset.command = "/permissions remove " + rule.n + " " + rule.rule; b.dataset.stay = "1"; b.dataset.remove = "1"; b.title = rule.rule; return b; };
  const allowed = [];
  for (const rules of places.values()) {
    const place = el("div", "place"), where = el("div", "where", rules[0].target);
    where.appendChild(el("small", "", rules[0].kind === "folder" ? "and the folders in it" : "this file only")); place.appendChild(where);
    const may = el("div", "may");
    for (const rule of rules) { const chip = el("span", "", rule.what), x = remove(rule, "\u00d7"); x.setAttribute("aria-label", "Stop allowing: " + rule.what + " in " + rule.target); chip.appendChild(x); may.appendChild(chip); }
    place.appendChild(may); allowed.push(place);
  }
  const cut = commands.length > 4 && !openGroups.has("commands");
  for (const rule of cut ? commands.slice(0, 4) : commands) {
    const r = el("div", "row cmdrow"), text = el("div"); text.appendChild(el("div", "more", rule.under && !rule.target ? "Runs without asking: almost every command" : "Runs without asking: " + rule.what.toLowerCase())); if (rule.target) text.appendChild(el("code", "", rule.target + (rule.under ? " \u2026" : "")));
    r.appendChild(text); r.appendChild(remove(rule, "Remove")); allowed.push(r);
  }
  if (cut) { const all = el("button", "showall", "Show all " + commands.length + " commands"); all.dataset.all = "commands"; allowed.push(all); }
  for (const rule of other) allowed.push(setRow("Goes ahead without asking", rule.rule, remove(rule, "Remove")));
  for (const rule of bad) allowed.push(setRow("Not a valid rule, ignored", rule.rule, remove(rule, "Remove")));
  const kept = group(d.elevated ? "Always allowed (not while Eustace runs as Administrator)" : "Always allowed", d.rules.length - bad.length || null, allowed,
    "Nothing yet. When Eustace asks, choosing \u201cDon\u2019t ask again\u201d adds the folder or the command here.");
  col.appendChild(kept);
  col.appendChild(group("App", null, [
    ...(d.folders.length ? d.folders.map((folder, n) => { const b = stayButton("Remove", "/project folder remove " + (n + 1)); b.dataset.remove = "1"; b.title = "Eustace stops looking for projects here. Nothing in the folder changes."; b.setAttribute("aria-label", "Remove projects folder " + folder); return setRow(n ? "" : "Projects folder", folder, b); })
      : [setRow("Projects folder", "Not chosen yet", stayButton("Choose folder", "/project folder choose"))]),
    ...(d.folders.length ? [setRow("Projects in another folder too?", "", stayButton("Add a folder", "/project folder choose"))] : []),
    d.update ? setRow("Eustace " + d.update + " is available", "Updating closes Eustace and installs it", stayButton("Update", "/update")) : setRow("Updates", "You have Eustace " + d.version, stayButton("Check for updates", "/update check"))]));
  root.appendChild(col);
}
// ---- help: what Eustace can do, as requests to start from. The rest is closed until asked for. ----
function fold(title, body, open) { const f = el("details", "fold"); f.open = !!open; f.appendChild(el("summary", "", title)); f.appendChild(body); return f; }
function tryRow(what, example) {
  const r = el("button", "row try"); r.dataset.example = example; r.title = "Puts this in the message box for you to change or send";
  r.appendChild(el("div", "what", what)); r.appendChild(el("div", "more", example.trim()));
  return r;
}
function drawHelp(d) {
  const root = $("homein"); root.textContent = "";
  if (!d || d.error) { root.appendChild(el("div", "empty", "Help could not be shown" + (d ? ": " + d.error : "."))); return; }
  root.appendChild(el("h1", "", "Help"));
  root.appendChild(el("div", "sub", "Choose an example to start from it."));
  const cols = el("div", "cols"), left = el("div", "pane"), right = el("div", "pane");
  d.groups.forEach((g, n) => (n % 2 ? right : left).appendChild(group(g.job, null, g.items.map(i => tryRow(i.what, i.example)))));
  if (d.own.length) right.appendChild(group("Your saved procedures", null, d.own.map(i => tryRow(i.what, i.example))));
  cols.appendChild(left); cols.appendChild(right); root.appendChild(cols);
  const keys = el("div", "keys"); for (const [key, what] of d.keys) { keys.appendChild(el("b", "", key)); keys.appendChild(el("span", "", what)); }
  root.appendChild(fold("Keyboard shortcuts", keys));
  const typed = el("div", "keys"); for (const [name, what] of d.commands) { typed.appendChild(el("b", "mono", name)); typed.appendChild(el("span", "", what)); }
  root.appendChild(fold("Typed commands", typed));
  const fix = el("div"); fix.appendChild(el("div", "row", d.fix));
  for (const p of d.problems) { const r = el("div", "row"); r.appendChild(el("div", "what", "A saved procedure did not load: " + p.name)); r.appendChild(el("div", "more", p.why + ". " + p.fix)); r.lastChild.style.whiteSpace = "normal"; fix.appendChild(r); }
  root.appendChild(fold("Fix a problem", fix, d.problems.length > 0));
  // Show steps lists what Eustace did in plain words. The raw account of each step is for whoever supports Eustace.
  const tech = el("label", "row"), box = el("input"); box.type = "checkbox"; box.checked = document.body.classList.contains("tech");
  box.addEventListener("change", () => { document.body.classList.toggle("tech", box.checked); (S.kept = S.kept || {}).tech = box.checked; post("keep", {tech: box.checked}); });
  tech.appendChild(box); tech.appendChild(document.createTextNode(" Show the technical details of each step (tool data and service messages) when Show steps is on"));
  root.appendChild(fold("Technical details", tech));
  root.appendChild(el("div", "sub", "Eustace " + d.version));
}
// ---- earlier conversations: a list of its own, not a question printed into the conversation ----
function drawEarlier(d) {
  const root = $("homein"); root.textContent = "";
  if (!d || d.error) { root.appendChild(el("div", "empty", "The conversations could not be listed" + (d ? ": " + d.error : "."))); return; }
  const head = el("div", "head"); head.appendChild(el("h1", "", "Earlier conversations"));
  const cancel = el("button", "", "Cancel"); cancel.id = "earliercancel"; head.appendChild(cancel);
  root.appendChild(head);
  if (!d.rows.length) { root.appendChild(blank("No earlier conversations yet")); return; }
  root.appendChild(group("Saved conversations", d.rows.length, d.rows.map(c => {
    const r = el("button", "row"); r.dataset.command = "/resume " + c.n;
    const what = el("div", "what", c.title || "Conversation " + c.n); r.appendChild(what);
    const more = el("div", "more"); if (c.project) { more.appendChild(el("span", "chip", c.project)); more.appendChild(document.createTextNode("  ")); }
    more.appendChild(document.createTextNode(when(c.when) + (c.last ? "  \u00b7  " + c.last : ""))); r.appendChild(more);
    return r;
  })));
}
// ---- drafts: what a row says is put in as text ----
function drawDrafts(d) {
  const root = $("homein"); root.textContent = "";
  if (!d || d.error) { root.appendChild(el("div", "empty", "The drafts could not be shown" + (d ? ": " + d.error : "."))); return; }
  const head = el("div", "head"); head.appendChild(el("h1", "", "Drafts"));
  if (d.drafts_at) { const again = el("button", "", "Check Outlook"); again.id = "mailread"; again.title = "Reads the drafts again"; head.appendChild(again); }
  root.appendChild(head);
  root.appendChild(el("div", "sub", "Eustace never sends. Open a draft to finish it in Outlook."));
  if (!d.drafts_at) {
    const none = blank("Outlook has not been checked yet", "", "Check Outlook");
    none.querySelector("button").id = "mailread"; delete none.querySelector("button").dataset.command; root.appendChild(none); return;
  }
  root.appendChild(group("Waiting in Outlook", d.drafts.length, d.drafts.map(m => {
    const r = el("div", "row setrow"), text = el("div"); text.appendChild(el("div", "what", m.subject || "(no subject)")); if (m.when) text.appendChild(el("div", "more", when(m.when))); r.appendChild(text);
    const b = el("button", "", "Open in Outlook"); b.dataset.draft = m.n; r.appendChild(b); return r;
  }), "No drafts are waiting."));
}
// ---- history: the requests that changed files ----
function drawActivity(d) {
  const root = $("homein"); root.textContent = "";
  if (!d || d.error) { root.appendChild(el("div", "empty", "History could not be shown" + (d ? ": " + d.error : "."))); return; }
  const head = el("div", "head"); head.appendChild(el("h1", "", "History"));
  if (d.entries.length) { const undo = el("button", "", "Undo a request..."); undo.dataset.command = "/undo list"; undo.title = "Lists what can be undone and asks which. Nothing is undone by this click."; head.appendChild(undo); }
  root.appendChild(head);
  if (!d.entries.length) { root.appendChild(blank("No file changes yet", "When Eustace changes a file, the request shows here and can be undone for " + d.days + " days.")); return; }
  root.appendChild(el("div", "sub", "Files Eustace changed in the last " + d.days + " days. Any request can be undone."));
  for (const e of d.entries) {
    const t = new Date(e.when), clock = isNaN(t) ? "" : t.toLocaleTimeString(undefined, {hour: "numeric", minute: "2-digit"});
    const rows = e.files.slice(0, 12).map(f => {
      const r = el("div", "row setrow"), text = el("div");
      text.appendChild(el("div", "what", f.name === "PROJECT.md" ? "Project notes (kept by Eustace)" : f.name)); text.appendChild(el("div", "more", (f.project ? f.project + "  \u00b7  " : "") + f.folder)); r.appendChild(text);
      r.appendChild(el("span", "more " + (f.gone ? "late" : f.new ? "fine" : ""), f.gone ? "No longer there" : f.new ? "New" : "Changed"));
      return r;
    });
    if (e.files.length > 12) rows.push(el("div", "empty", "and " + (e.files.length - 12) + " more"));
    root.appendChild(group(e.request ? "\u201c" + e.request + "\u201d" : "Changes at " + (clock || "an earlier time"), when(e.when), rows));
  }
  if (d.entries.length >= d.most) root.appendChild(el("div", "empty", "Only the newest " + d.most + " requests are shown."));
}
let screen = "talk";
const SCREENS = {home: ["home", () => drawHome], set: ["settings", () => drawSettings], mail: ["drafts", () => drawDrafts], log: ["activity", () => drawActivity],
                 help: ["help", () => drawHelp], earlier: ["earlier", () => drawEarlier], people: ["people", () => drawPeople]};
// A screen is drawn again whole, so the control that had the keyboard is found again by what it is: its kind, what
// it does and what it says. Without this every click on a tab of Home would send the keyboard back to the top.
function mark(node) {
  if (!node || !$("homein").contains(node)) return null;
  return {tag: node.tagName, cls: node.classList[0] || "", data: JSON.stringify(node.dataset), text: node.dataset.due || node.dataset.all ? "" : node.textContent};
}
function refocus(kept) {
  if (!kept || $("homein").contains(document.activeElement)) return;
  const data = JSON.parse(kept.data);
  const node = (data.due && $("homein").querySelector('.tabs [data-due="' + data.due + '"]'))    // a tile's list is under the charts: the keyboard goes with it
    || [...$("homein").querySelectorAll(kept.tag)].find(n => (n.classList[0] || "") === kept.cls && JSON.stringify(n.dataset) === kept.data && (!kept.text || n.textContent === kept.text));
  if (node) node.focus({preventScroll: true});
}
let drawnHome = "", homeBack = null;   // what the screen was last drawn from; where Home was left for a project's page
function loadHome(quiet) {
  // quiet: asked by the clock or by coming back to the window, not by the user. The screen is drawn again only if something changed.
  const at = homeAt, on = screen;
  if (on === "map") return quiet ? undefined : loadMap();
  if (!SCREENS[on]) return;
  const project = on === "home" && at != null, what = project ? "project/" + at : SCREENS[on][0];
  fetch(base + what).then(r => r.json()).then(data => {
    if (at !== homeAt || on !== screen) return;
    const text = what + JSON.stringify(data);
    if (quiet && text === drawnHome) return;
    const kept = mark(document.activeElement), top = $("home").scrollTop;
    (project ? drawProject : SCREENS[on][1]())(data); drawnHome = text;
    if (on === "home" && !project && homeBack) { $("home").scrollTop = homeBack.top; refocus(homeBack.kept); homeBack = null; }
    else { if (quiet) $("home").scrollTop = top; refocus(kept); }
  }).catch(() => {});
}
// Home shows what the records on this PC say, and they change while it is open: Eustace files an email, the user
// saves the tracker in Excel. It is read again when the window is come back to, and once a minute while it shows.
function freshen() { if (screen === "home" && !document.hidden && S.mode === "input") loadHome(true); }
addEventListener("focus", freshen); document.addEventListener("visibilitychange", freshen); setInterval(freshen, 60000);
function show(tab) {
  const side = tab !== "talk";
  if (side && screen !== tab && tab !== "map") $("homein").textContent = "";
  if (screen !== tab) clearNote();   // a note about one screen does not follow to the next
  screen = tab; menus("");
  document.body.classList.toggle("home", side); document.body.classList.toggle("map", tab === "map");
  document.body.classList.toggle("people", tab === "people");
  for (const name of ["home", "talk", "mail", "map", "people", "log", "set", "help"]) $("tab-" + name).classList.toggle("on", tab === name);
  for (const name of ["log", "set"]) { if (tab === name) $("tab-" + name).setAttribute("aria-current", "page"); else $("tab-" + name).removeAttribute("aria-current"); }
  $("tab-talk").classList.toggle("on", tab === "talk" || tab === "earlier");
  $("more").classList.toggle("on", ["mail", "log", "set"].includes(tab));
  if (side) { loadHome(); if (tab !== "map" && !$("homein").contains(document.activeElement)) $("home").focus({preventScroll: true}); }   // so that Page Down, End and the arrows scroll the screen
  else { measure(); toEnd(); $("box").focus(); }
  fitBar();
}
$("tab-home").addEventListener("click", () => { homeAt = null; homeBack = null; show("home"); });
for (const name of ["talk", "set", "map", "mail", "log", "help", "people"]) $("tab-" + name).addEventListener("click", e => {
  const inMenu = !!e.target.closest("#moremenu"); show(name); if (inMenu) $("more").focus();   // the menu closes: the focus goes back to its button, not to nowhere
});
$("homein").addEventListener("input", e => {
  if (e.target.id === "pfind") { PP.query = e.target.value; return drawPeople(PP.data); }
  if (e.target.id === "pjoin") { PP.joinFind = e.target.value; PP.focus = true; return drawPeople(PP.data); }
  if (e.target.closest(".pform")) e.target.setCustomValidity("");
});
$("homein").addEventListener("keydown", e => {
  const radio = e.target.closest && e.target.closest(".mode [role=radio]");
  if (radio && ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(e.key)) {
    const other = [...radio.parentNode.querySelectorAll("[role=radio]")].find(b => b !== radio && !b.disabled);
    if (other) { e.preventDefault(); other.focus(); other.click(); }
    return;
  }
  const edit = e.target.closest(".pform input");
  if (edit && e.key === "Enter") { e.preventDefault(); return savePerson(); }
  if (e.target.id === "porgname" && e.key === "Enter") { e.preventDefault(); return nameOrg(); }
  if (PP.naming && e.key === "Escape" && e.target.closest(".porg h3")) { e.preventDefault(); PP.naming = false; return drawPeople(PP.data); }
  if (PP.join && e.key === "Escape" && e.target.closest(".pside")) { e.preventDefault(); PP.join = false; return drawPeople(PP.data); }
  if (PP.edit && e.key === "Escape" && e.target.closest(".pside")) { e.preventDefault(); PP.edit = false; return drawPeople(PP.data); }   // from Save and Cancel too
  if ((e.key === "Enter" || e.key === " ") && e.target.matches("[role=button]")) { e.preventDefault(); e.target.click(); }
  if ((e.key === "ArrowRight" || e.key === "ArrowLeft") && e.target.closest(".tabs")) {      // the arrows move along a row of tabs
    const tabs = [...e.target.closest(".tabs").querySelectorAll("button")], next = tabs[(tabs.indexOf(e.target) + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
    if (next) { e.preventDefault(); next.focus(); }
  }
});
$("homein").addEventListener("change", e => {
  if (e.target.id === "setmodel") { if (S.mode === "input") run("/model " + e.target.value, true); else { say(BUSY); loadHome(); } return; }
});
// a new API key: typed into a box of its own and sent as its own message, never as a command and never shown
// another AI service: the list Eustace knows the addresses of, or any address typed in; sent with its key as one message
let services = [];
function svcShow() {   // the address follows the service chosen; only "another service" leaves it to be typed, and a server on this PC needs no key
  const url = $("svcpick").value, other = url === "";
  if (!other) $("svcurl").value = url;
  $("svcurl").readOnly = !other;
  $("svckey").required = !/^http:\/\/(localhost|127\.0\.0\.1)[:/]/.test($("svcurl").value);
  $("svckey").placeholder = $("svckey").required ? "" : "Not needed for a model on this PC";
}
$("svcpick").addEventListener("change", () => { if ($("svcpick").value === "") $("svcurl").value = ""; svcShow(); if ($("svcpick").value === "") $("svcurl").focus(); });
$("svcurl").addEventListener("input", svcShow);
// Both boxes stay open while the service is asked: a key it refuses is said under the key's field, with the box
// still there to correct it, and only what worked closes the box. trying names the box that waits for its answer.
let trying = "";
function tryBox(box, field, what, data, wait) {
  trying = box; for (const b of $(box).querySelectorAll("button.main")) b.disabled = true;
  say(wait, $(field)); post(what, data);
}
function did(event) {
  const box = event.box === "key" ? "keybox" : event.box === "service" ? "svcbox" : "", open = box && trying === box && $(box).open;
  if (box) { if (trying === box) trying = ""; for (const b of $(box).querySelectorAll("button.main")) b.disabled = false; }
  if (!box) return pressed && pressed.shows && /^\u2713/.test(event.said) ? clearNote() : say(event.said, null, /^Error\b/.test(event.said));
  const row = $(box === "keybox" ? "newkey" : "newsvc");
  if (!open) return say(event.said, row, !event.ok);
  if (event.ok) { $(box).close(""); return say(event.said, row); }
  const field = $(box === "keybox" ? "keyin" : event.field === "key" ? "svckey" : "svcurl");
  say(event.said, field, true); field.focus(); field.select();
}
$("svccancel").addEventListener("click", () => $("svcbox").close(""));
$("svcbox").querySelector("form").addEventListener("submit", e => {
  e.preventDefault();
  const url = $("svcurl").value.trim(), key = $("svckey").value.trim(); if (!url || trying) return;
  tryBox("svcbox", "svckey", "service", {url, key}, "Checking the service\u2026");
});
$("svcbox").addEventListener("close", () => { $("svckey").value = ""; if (NOTE && NOTE.el.closest("dialog")) clearNote(); const back = $("newsvc"); if (back) back.focus(); });
$("keycancel").addEventListener("click", () => $("keybox").close(""));   // not a submit button: Enter in the box must mean Replace
$("keybox").querySelector("form").addEventListener("submit", e => {
  e.preventDefault();
  const key = $("keyin").value.trim(); if (!key || trying) return;
  tryBox("keybox", "keyin", "key", {key}, "Checking the key\u2026");
});
$("keybox").addEventListener("close", () => { $("keyin").value = ""; if (NOTE && NOTE.el.closest("dialog")) clearNote(); const back = $("newkey"); if (back) back.focus(); });
$("homein").addEventListener("change", e => {   // a project chosen for a wrongly filed email: "Move" then has somewhere to move it
  const row = e.target.closest(".filedrow"); if (!row || !e.target.matches("select")) return;
  const move = row.querySelector("[data-wrongmove]"); move.disabled = !e.target.value;
  if (e.target.value) move.dataset.command = "/mail wrong " + move.dataset.wrongmove + " " + Number(e.target.value); else delete move.dataset.command;
});
$("homein").addEventListener("click", e => {
  if (e.target.id === "newsvc") {
    if (S.mode !== "input") return say(BUSY);
    const pick = $("svcpick"); pick.textContent = "";
    for (const [name, url] of services) pick.appendChild(new Option(name, url));
    pick.appendChild(new Option("Another service (type its address)", ""));
    const at = services.find(s => s[2]); pick.value = at ? at[1] : ""; $("svcurl").value = at ? at[1] : services.current || ""; $("svckey").value = "";
    svcShow(); $("svcbox").showModal(); pick.focus(); return;
  }
  if (e.target.id === "newkey") { if (S.mode !== "input") return say(BUSY); $("keyin").value = ""; $("keybox").showModal(); $("keyin").focus(); return; }
  const hint = e.target.closest(".hint > button"); if (hint) { e.stopPropagation(); hint.parentNode.classList.toggle("on"); return; }
  const wrong = e.target.closest("[data-wrong]"); if (wrong) { wrongOpen = wrongOpen === wrong.dataset.wrong ? "" : wrong.dataset.wrong; return loadHome(); }
  const all = e.target.closest("[data-all]"); if (all) { if (!openGroups.delete(all.dataset.all)) openGroups.add(all.dataset.all); return loadHome(); }
  const toList = () => setTimeout(() => { const card = $("due"); if (card) card.scrollIntoView({block: "nearest", behavior: still.matches ? "auto" : "smooth"}); }, 150);
  const col = e.target.closest("[data-day]");
  if (col) { const of = col.dataset.day; dueDay = of === dueDay ? "" : of; loadHome(); if (dueDay) toList(); return; }   // a day's column of the chart shows that day's things alone; pressed again, or "Back to the lists", shows the lists again
  const due = e.target.closest("[data-due]");
  if (due) { dueTab = due.dataset.due; dueDay = ""; const tile = due.classList.contains("tile") || due.classList.contains("col14"); loadHome(); if (tile) toList(); return; }
  const example = e.target.closest("[data-example]");
  if (example && example.dataset.open && S.mode === "input") run(example.dataset.open);   // a row of a project's page: the conversation goes to that project first
  if (example) { show("talk"); const box = $("box"); box.value = example.dataset.example; grow(); box.focus(); box.setSelectionRange(box.value.length, box.value.length); return; }
  if (e.target.closest("#earliercancel")) return show("talk");
  if (screen === "people" && PP.data) {
    const view = e.target.closest("[data-view]"), person = e.target.closest("[data-person]"), edit = e.target.closest("[data-edit]");
    const save = e.target.closest("[data-save]"), act = e.target.closest("[data-people]"), back = e.target.closest("[data-back]");
    const join = e.target.closest("[data-join]"), pick = e.target.closest("[data-same]"), apart = e.target.closest("[data-apart]"), naming = e.target.closest("[data-orgname]");
    if (view) { PP.view = view.dataset.view; return drawPeople(PP.data); }
    if (person) { const p = PP.data.people[Number(person.dataset.person)]; if (p) { PP.key = p.key === PP.key ? "" : p.key; PP.edit = PP.join = false; drawPeople(PP.data); } return; }
    if (edit) { PP.edit = edit.dataset.edit === "1"; PP.join = false; PP.field = edit.dataset.field || ""; return drawPeople(PP.data); }
    if (join) { PP.join = join.dataset.join === "1"; PP.joinFind = ""; PP.edit = false; return drawPeople(PP.data); }
    if (pick) return samePerson(pick.dataset.same);
    if (apart) { if (S.mode === "input") run("/people " + apart.dataset.apart.replace(/\s+/g, " ").trim() + " separate", true); else say(BUSY); return; }
    if (naming) { if (naming.dataset.orgname === "save") return nameOrg(); PP.naming = naming.dataset.orgname === "edit"; return drawPeople(PP.data); }
    if (save) return savePerson();
    if (act) { peopleCommand(act.dataset.people); return; }
    if (back) { if (S.mode === "input") run("/people " + back.dataset.back.replace(/\s+/g, " ").trim() + " bring back", true); else say(BUSY); return; }
  }
  if (e.target.closest("#back")) return leaveProject();
  const check = e.target.closest("#mailread");
  if (check) {   // the button says so itself until the screen is drawn again with what Outlook gave
    if (S.mode === "input") { check.disabled = true; check.textContent = "Checking Outlook\u2026"; run("/drafts", true, null, true); }
    else say(BUSY);
    return;
  }
  const draft = e.target.closest("[data-draft]");
  if (draft) { if (S.mode === "input" && Number(draft.dataset.draft)) run("/drafts " + Number(draft.dataset.draft), true); return; }     // stays here: the list is drawn again when the command is done
  const command = e.target.closest("[data-command]");
  if (command) {
    if (S.mode !== "input") return say(BUSY);
    if (command.dataset.remove && performance.now() - settingsDrawn < 700) return;   // the list just moved up under the pointer: not a second Remove
    if (command.matches(".switch")) command.setAttribute("aria-checked", String(command.getAttribute("aria-checked") !== "true"));   // at once; the screen is drawn again from the setting itself when the command is done
    return run(command.dataset.command, command.dataset.stay === "1", command.dataset.then);
  }
  const project = e.target.closest("[data-project]");
  if (project && Number(project.dataset.project)) {
    // Home is left where it is: "Home" on the project's page comes back to the same place, with the keyboard on what was clicked
    homeBack = screen === "home" && homeAt == null ? {top: $("home").scrollTop, kept: mark(project)} : null;
    homeAt = Number(project.dataset.project); if (screen !== "home") show("home"); else loadHome(); $("home").scrollTop = 0;
  }
});
function leaveProject() { homeAt = null; loadHome(); }

// ---- people: everyone the projects involve, by office and by project, and one person's card ----
const PP = {data: null, view: "office", query: "", key: "", name: "", edit: false, field: "", join: false, joinFind: "", naming: false};
const FIELD = {name: "Name", title: "Title", office: "Office", organization: "Organization", reports: "Reports to", email: "Email", phone: "Phone", notes: "Notes"};
function plural(n, word) { return n + " " + word + (n === 1 ? "" : "s"); }
function personSeen(p) {   // every word typed is somewhere in what the card and the panel say of them, in any order
  const words = PP.query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const all = [called(p), p.title, p.office, p.org, p.mail, ...p.projects.map(x => x.name)].join("\n").toLowerCase();
  return words.every(w => all.includes(w));
}
function shortDay(text) {   // "Dec 14", with the year when it is not this one
  const d = new Date(String(text).slice(0, 10) + "T12:00:00"); if (!text || isNaN(d)) return String(text || "");
  const now = TODAY ? new Date(TODAY + "T12:00:00") : new Date(), opts = {month: "short", day: "numeric"}; if (d.getFullYear() !== now.getFullYear()) opts.year = "numeric";
  return d.toLocaleDateString(undefined, opts);
}
function dayRange(from, to) {   // "Jan 11 to 15, 2027": the month and the year are said once where both days share them
  const a = new Date(String(from).slice(0, 10) + "T12:00:00"), b = new Date(String(to).slice(0, 10) + "T12:00:00");
  if (isNaN(a) || isNaN(b)) return [from, to].filter(Boolean).join(" to ");
  if (from === to) return shortDay(from);
  if (a.getFullYear() !== b.getFullYear()) return shortDay(from) + " to " + shortDay(to);
  const month = d => d.toLocaleDateString(undefined, {month: "short"}), now = TODAY ? new Date(TODAY + "T12:00:00") : new Date();
  return month(a) + " " + a.getDate() + " to " + (a.getMonth() === b.getMonth() ? "" : month(b) + " ") + b.getDate() + (b.getFullYear() !== now.getFullYear() ? ", " + b.getFullYear() : "");
}
function called(p) { return (p.style ? p.style + " " : "") + p.name; }   // with how they are addressed: "Dr. Ana Lee"
function badge(cls, text) { return el("span", "pbadge " + cls, text); }
function personCard(i, project) {   // `project`: the project the card is shown under, in the view by project
  const p = PP.data.people[i], b = el("button", "pcard" + (p.review ? " rev" : "") + (p.me ? " me" : "") + (p.key === PP.key ? " on" : "") + (p.depth && PP.view === "office" ? " pdeep" : ""));
  const waiting = project ? p.waiting_in[project] || 0 : p.waiting_count;
  b.dataset.person = i;
  const top = el("div", "ptop"); top.appendChild(el("span", "pname", called(p)));
  if (p.me) top.appendChild(badge("you", "You"));
  if (waiting) top.appendChild(badge("wait", waiting + " waiting"));
  if (p.review) { const g = badge("rev", "review"); g.title = p.review + ". Open to settle it."; top.appendChild(g); }
  b.appendChild(top);
  if (p.title || p.box) b.appendChild(el("div", "ptitle", p.title || "Shared mailbox"));
  if (p.emails) b.appendChild(el("div", "pmore", plural(p.emails, "email") + (p.last ? "  \u00b7  " + shortDay(p.last) : "")));
  return b;
}
function personBox(title, small, list, project) {
  const shown = list.filter(i => personSeen(PP.data.people[i]));
  if (!shown.length) return null;
  const box = el("div", "pbox"), h = el("h4", "", title || "Office not known");
  box.dataset.cards = shown.length;   // an office takes as many of the chart's even columns as it has people (fitBoxes)
  if (small) h.appendChild(el("small", "", small));
  box.appendChild(h);
  const cards = el("div", "pcards"); for (const i of shown) cards.appendChild(personCard(i, project)); box.appendChild(cards);
  return box;
}
function fieldRow(p, field, value, note) {   // a detail nobody has on record is shown only where it can be typed in
  if (!PP.edit && !value) return document.createDocumentFragment();
  const r = el("div", "pfield"); r.appendChild(el("span", "plabel", FIELD[field]));
  if (PP.edit) {
    const input = el("input"); input.type = "text"; input.autocomplete = "off"; input.maxLength = 200; input.value = value; input.dataset.field = field; input.dataset.was = value; input.setAttribute("aria-label", FIELD[field]);
    r.appendChild(input);
  } else {
    const v = el("span", "pvalue", value);
    if (note) v.appendChild(el("small", "", " " + note));
    r.appendChild(v);
  }
  return r;
}
function actionRows(title, list, count) {
  const out = [el("h4", "", title + "  \u00b7  " + count)];
  for (const a of list) {
    const r = el("div", "pitem"), what = el("div", "what", a.task); if (a.id) what.appendChild(el("span", "code", a.id)); r.appendChild(what);
    if (a.number) { r.dataset.project = a.number; r.setAttribute("role", "button"); r.tabIndex = 0; r.title = "Open " + a.project; }
    const more = el("div", "more", a.project); more.appendChild(el("span", a.late ? "late" : "", a.late ? "  \u00b7  " + a.late + " late" : a.due ? "  \u00b7  due " + shortDay(a.due) : "")); r.appendChild(more);
    out.push(r);
  }
  if (count > list.length) out.push(el("div", "more", "and " + (count - list.length) + " more"));
  return out;
}
function personPanel() {
  const side = el("div", "pside"), d = PP.data, p = d.people.find(x => x.key === PP.key);
  if (!p) {
    const todo = d.people.filter(x => x.review);
    side.appendChild(el("div", "pnote", todo.length ? plural(todo.length, "person").replace("persons", "people") + " marked \u201creview\u201d. Open one to settle where they sit."
      : "Choose a person to see their open actions, availability, and contact details."));
    return side;
  }
  side.appendChild(el("h2", "", called(p)));
  if (p.title || p.office || p.org) side.appendChild(el("div", "sub", [p.title, p.office, p.org].filter(Boolean).join("  \u00b7  ")));
  if (p.review && !PP.edit) {   // what is theirs to settle, with the one step that settles it
    const n = el("div", "pnote"), does = el("div", "pdo"); n.appendChild(document.createTextNode(p.review + "."));
    if (p.other_office) {
      const keep = el("button", "", "Keep " + p.office); keep.dataset.people = "confirm"; does.appendChild(keep);
      const use = el("button", "", "Use " + p.other_office); use.dataset.people = "office " + p.other_office; does.appendChild(use);
    } else { const set = el("button", "", p.placed ? "Add the office" : "Add the organization"); set.dataset.edit = "1"; set.dataset.field = p.placed ? "office" : "organization"; does.appendChild(set); }
    n.appendChild(does); side.appendChild(n);
  }
  if (PP.join && !p.box && !p.me) {   // the other entry that is this same person: picked from the list, the nearest names first
    side.appendChild(el("h4", "", "Same Person As"));
    const find = el("input", "pjoin"); find.type = "search"; find.id = "pjoin"; find.placeholder = "Find the other entry"; find.autocomplete = "off"; find.maxLength = 80; find.value = PP.joinFind; find.setAttribute("aria-label", "Find the other entry"); side.appendChild(find);
    const words = PP.joinFind.toLowerCase().split(/\s+/).filter(Boolean), last = p.name.toLowerCase().split(" ").pop();
    const others = d.people.filter(x => x !== p && !x.box && (words.length ? words.every(w => (x.name + " " + x.mail).toLowerCase().includes(w)) : x.name.toLowerCase().split(" ").pop() === last));
    for (const x of others.slice(0, 8)) { const b = el("button", "ppick", called(x)); b.dataset.same = x.key; b.appendChild(el("small", "", [x.title, x.mail].filter(Boolean).join("  \u00b7  "))); side.appendChild(b); }
    if (!others.length) side.appendChild(el("div", "more", words.length ? "Nobody matches." : "Type part of the other entry\u2019s name."));
    const acts = el("div", "pacts"), cancel = el("button", "", "Cancel"); cancel.dataset.join = "0"; acts.appendChild(cancel); side.appendChild(acts);
    return side;
  }
  // what is waiting on them and when they are away come first: that is what the screen is opened for
  if (!PP.edit) {
    if (p.waiting_count) for (const e of actionRows("Their Open Actions", p.waiting, p.waiting_count)) side.appendChild(e);
    if (p.yours_count) for (const e of actionRows("Your Open Actions", p.yours, p.yours_count)) side.appendChild(e);
    if (p.away.length) {
      side.appendChild(el("h4", "", "Availability"));
      for (const a of p.away) { const r = el("div", "pitem"); r.appendChild(el("div", "what", "Away " + dayRange(a.from, a.to))); r.appendChild(el("div", "more", [a.why, a.project].filter(Boolean).join("  \u00b7  "))); side.appendChild(r); }
    }
  }
  const form = el("div", PP.edit ? "pform" : "");
  const rows = document.createDocumentFragment();
  { const add = row => rows.appendChild(row);
  if (!p.box) {
    if (PP.edit) for (const [field, value] of [["title", p.title], ["office", p.office], ["organization", p.org]]) add(fieldRow(p, field, value));   // read, they are the line under the name
    add(fieldRow(p, "reports", p.reports, p.reports && !p.reports_sure ? "(unconfirmed)" : ""));
  }
  add(fieldRow(p, "email", p.mail));
  add(fieldRow(p, "phone", p.phone));
  add(fieldRow(p, "notes", p.notes)); }
  if (rows.childNodes.length) { form.appendChild(el("h4", "", PP.edit ? "Edit " + p.name : "Contact Details")); form.appendChild(rows); side.appendChild(form); }   // no heading over nothing
  if (PP.edit) {
    const acts = el("div", "pacts"), save = el("button", "main", "Save"), cancel = el("button", "", "Cancel"); save.dataset.save = "1"; cancel.dataset.edit = "0";
    acts.appendChild(save); acts.appendChild(cancel); side.appendChild(acts);
    side.appendChild(el("div", "more", "Kept in " + d.file + ". A field left empty goes back to what Eustace finds."));
    return side;
  }
  if (p.projects.length && !p.me) {
    side.appendChild(el("h4", "", "Projects"));
    for (const x of p.projects) { const r = el("div", "pproj", x.name); if (x.role) r.appendChild(el("small", "", x.role)); side.appendChild(r); }
  }
  if (p.mail_list.length) {
    const h = el("h4", "", "Recent Correspondence"); if (p.mostly_cc && !p.me) h.appendChild(el("small", "", "  \u00b7  usually copied")); side.appendChild(h);
    const how = p.me ? {from: "from you", to: "to you", cc: "copied to you"} : {from: "from them", to: "to them", cc: "copied to them"};
    for (const [n, m] of p.mail_list.entries()) { const r = el("div", "pitem"); r.appendChild(el("div", "what", m.subject || "(no subject)"));
      r.dataset.people = "folder " + (n + 1); r.setAttribute("role", "button"); r.tabIndex = 0; r.title = "Show this saved email in its folder"; r.appendChild(el("div", "more", [shortDay(m.sent), how[m.how], m.project].filter(Boolean).join("  \u00b7  "))); side.appendChild(r); }
    if (p.emails > p.mail_list.length) side.appendChild(el("div", "more", "and " + (p.emails - p.mail_list.length) + " earlier"));
  }
  const acts = el("div", "pacts");
  if (p.mail && !p.me) { const b = el("button", "main", "Draft an email"); b.dataset.people = "draft"; b.title = "Starts in the conversation. Eustace never sends an email."; acts.appendChild(b); }
  { const b = el("button", "", "Edit"); b.dataset.edit = "1"; b.title = "Correct the title, office, organization, or how to reach them"; acts.appendChild(b); }
  if (!p.confirmed && !p.review && !p.box && !p.me) { const b = el("button", "", "Confirm as shown"); b.dataset.people = "confirm"; acts.appendChild(b); }
  if (!p.me) { const b = el("button", "", "Leave out"); b.dataset.people = "leave out"; b.title = "Stops listing this person. They can be brought back from the foot of this screen."; acts.appendChild(b); }
  if (!p.me && !p.box) {   // the two that change who a person is sit apart from the everyday buttons
    const also = el("div", "palso");
    { const b = el("button", "plink", "Same person as\u2026"); b.dataset.join = "1"; b.title = "Two entries for one person (Bob Stone in a tracker, Robert Stone in the emails) become one"; also.appendChild(b); }
    { const b = el("button", "plink", "This is me"); b.dataset.people = "me"; b.title = "Their organization then counts as yours"; also.appendChild(b); }
    side.appendChild(also);
  }
  side.appendChild(acts);
  return side;
}
function orgName(org) { return /^[^\s@]+\.[^\s@]+$/.test(org) ? org.toLowerCase() : org; }   // a web domain reads as one; a name from a signature stays as written
function drawPeople(d) {
  const root = $("homein"), typing = document.activeElement && document.activeElement.id === "pfind", caret = typing ? document.activeElement.selectionStart : 0;
  const was = root.querySelector(".pside"), same = was && was.dataset.key === PP.key + "|" + PP.edit, kept = same ? was.scrollTop : 0;   // the panel of the same person keeps its place
  const typed = same && PP.edit ? [...was.querySelectorAll(".pform input")].map(i => [i.dataset.field, i.value]) : [];   // and what is typed in its form, when the page is drawn again under it
  const inField = document.activeElement && document.activeElement.matches && document.activeElement.matches(".pform input") ? document.activeElement : null;
  if (same && inField && !PP.field) PP.field = inField.dataset.field;
  const fieldCaret = inField ? inField.selectionStart : null;
  const held = document.activeElement && document.activeElement.closest && document.activeElement.closest(".pcard, .pseg button");
  const holding = held ? (held.dataset.view ? "[data-view=\"" + held.dataset.view + "\"]" : "card") : "";
  root.textContent = "";
  if (!d || d.error) { root.appendChild(el("div", "empty", "The people could not be shown" + (d ? ": " + d.error : "."))); return; }
  PP.data = d;
  const open = d.people.find(p => p.key === PP.key);
  if (open) PP.name = open.name;
  else if (PP.key && !PP.key.includes("@")) {   // someone with no address is known by their name until one is kept for them: the panel follows them to it
    const now = d.people.filter(p => p.name === PP.name && p.key.includes("@"));
    if (now.length === 1) PP.key = now[0].key;
  }
  const todo = d.people.filter(p => p.review).length + d.unplaced.length;
  const head = el("div", "head"); head.appendChild(el("h1", "", "People"));
  if (!d.people.length && !d.left_out.length) {
    root.appendChild(head);
    root.appendChild(blank("No people yet", "People are read from the emails saved in your project folders and from the contacts in your trackers. Save an email to a project and they show here."));
    return;
  }
  const seg = el("span", "pseg");
  for (const [view, label] of [["office", "By office"], ["project", "By project"], ["review", "Review" + (todo ? " " + todo : "")]]) { const b = el("button", PP.view === view ? "on" : "", label); b.dataset.view = view; seg.appendChild(b); }
  head.appendChild(seg);
  const find = el("input"); find.type = "search"; find.id = "pfind"; find.placeholder = "Find a person"; find.autocomplete = "off"; find.maxLength = 80; find.value = PP.query; find.setAttribute("aria-label", "Find a person"); head.appendChild(find);
  head.appendChild(el("span", "pcount", (d.more > 0 ? d.people.length + " of " + d.total + " people" : plural(d.people.length, "person").replace("persons", "people")) + (d.me ? "  \u00b7  you are " + d.me : "")));
  root.appendChild(head);
  const sub = el("div", "sub", "From your saved emails and trackers. ");
  const how = el("span", "hint"), q = el("button", "", "?"); q.title = "How this works"; q.setAttribute("aria-label", "How this works"); how.appendChild(q);
  how.appendChild(el("div", "", "Read on this PC from " + plural(d.mail, "saved email") + " and your trackers. Nothing is sent to the AI service for it. What you correct is kept in " + d.file + "."
    + (d.unread ? " " + plural(d.unread, "saved email") + " could not be read." : "")));
  sub.appendChild(how); root.appendChild(sub);
  if (d.problem) root.appendChild(el("div", "pnote", d.problem));
  if (!d.me && d.people.length) root.appendChild(el("div", "pnote", "Eustace cannot tell which of these people is you, so it cannot tell your organization from the others. Open your own entry and choose This is me."));
  const wrap = el("div", "ppl"), main = el("div", "pmain");
  if (!d.people.length) main.appendChild(el("div", "empty", "No people found yet. They are read from the emails saved in your project folders and from the contacts in your trackers."));
  if (PP.view === "office") for (const g of d.orgs) {
    const boxes = g.offices.map(o => {
      const b = personBox(g.inside === null ? "" : o.office, "", o.people);
      if (b && g.inside === false && !o.office) b.removeChild(b.firstChild);   // an office is kept for the user's own organization: outside it, no heading says one is missing
      return b; }).filter(Boolean);
    if (!boxes.length) continue;
    const n = g.offices.reduce((sum, o) => sum + o.people.length, 0), count = plural(n, "person").replace("persons", "people");
    const org = el("div", "porg"), h = el("h3", "", g.inside === true ? "" : orgName(g.org) || "Organization not known");
    if (g.inside !== true) h.appendChild(el("small", "", (g.inside === false ? "Outside  \u00b7  " : "") + count));
    else if (PP.naming) {   // the user's own organization is called what they call it; its mail domain is only where it was read from
      const name = el("input"); name.type = "text"; name.id = "porgname"; name.maxLength = 80; name.autocomplete = "off"; name.placeholder = "Name of your organization"; name.value = d.home_name; name.setAttribute("aria-label", "Name of your organization"); h.appendChild(name);
      const save = el("button", "main", "Save"); save.dataset.orgname = "save"; h.appendChild(save); const cancel = el("button", "", "Cancel"); cancel.dataset.orgname = "cancel"; h.appendChild(cancel);
    } else {
      h.appendChild(document.createTextNode(d.home_name || "Your organization"));
      h.appendChild(el("small", "", (d.home_name ? "Your organization  \u00b7  " : "") + [orgName(g.org), count].filter(Boolean).join("  \u00b7  ")));
      const name = el("button", "plink", d.home_name ? "Rename" : "Name it"); name.dataset.orgname = "edit"; name.title = "What to call your organization here"; h.appendChild(name);
    }
    org.appendChild(h);
    if (g.inside === null) for (const b of boxes) { b.removeChild(b.firstChild); org.appendChild(b); } else { const grid = el("div", "poffices"); for (const b of boxes) grid.appendChild(b); org.appendChild(grid); }
    main.appendChild(org);
  }
  if (PP.view === "project") {
    for (const proj of d.projects) {
      const boxes = proj.roles.map(r => personBox(r.role, "", r.people, proj.name)).filter(Boolean);
      if (!boxes.length) continue;
      const org = el("div", "porg"), h = el("h3", "", proj.name); org.appendChild(h);
      const grid = el("div", "poffices"); for (const b of boxes) grid.appendChild(b); org.appendChild(grid); main.appendChild(org);
    }
    if (d.people.length && !d.projects.length) main.appendChild(el("div", "empty", "Nobody is tied to a project yet."));
  }
  if (PP.view === "review") {
    const list = d.people.map((p, i) => i).filter(i => d.people[i].review);
    const box = personBox("Needs Review", "", list);
    if (box) { const org = el("div", "porg"); org.appendChild(box); main.appendChild(org); } else if (!d.unplaced.length) main.appendChild(el("div", "empty", list.length ? "None of them match." : "Nothing to review."));
    if (d.unplaced.length) {   // an action whose holder is a surname two people share is not dropped: the tracker is where it is put right
      const org = el("div", "porg"), h = el("h3", "", "Open Actions With No Clear Holder"); h.appendChild(el("small", "", "Name the person in full in the tracker")); org.appendChild(h);
      for (const u of d.unplaced) {
        const r = el("div", "pitem"), what = el("div", "what", u.task); if (u.id) what.appendChild(el("span", "code", u.id)); r.appendChild(what);
        r.appendChild(el("div", "more", "\u201c" + u.who + "\u201d could be " + u.could.join(" or ") + "  \u00b7  " + u.project + (u.late ? "  \u00b7  " + u.late + " late" : u.due ? "  \u00b7  due " + shortDay(u.due) : "")));
        if (u.number) { r.dataset.project = u.number; r.setAttribute("role", "button"); r.tabIndex = 0; r.title = "Open " + u.project; }
        org.appendChild(r);
      }
      main.appendChild(org);
    }
  }
  if (PP.view !== "review" && d.people.length && !main.querySelector(".pcard")) main.appendChild(el("div", "empty", "Nobody matches \u201c" + PP.query.trim() + "\u201d."));
  if (d.left_out.length) {
    const out = el("div", "pout"); out.appendChild(el("span", "", "Left out: "));
    for (const g of d.left_out) {   // two of one name are told apart by their addresses
      const twin = d.left_out.some(x => x !== g && x.name === g.name), b = el("button", "plink", twin && g.key !== g.name ? g.name + " (" + g.key + ")" : g.name);
      b.dataset.back = g.key; b.title = "List " + g.name + " again"; out.appendChild(b);
    }
    main.appendChild(out);
  }
  if (d.joined.length) {
    const out = el("div", "pout"); out.appendChild(el("span", "", "Joined: "));
    for (const g of d.joined) { const b = el("button", "plink", g.name + " (now " + g.now + ")"); b.dataset.apart = g.key; b.title = "List " + g.name + " apart from " + g.now + " again"; out.appendChild(b); }
    main.appendChild(out);
  }
  const side = personPanel(); side.dataset.key = PP.key + "|" + PP.edit;
  wrap.appendChild(main); wrap.appendChild(side); root.appendChild(wrap);
  side.scrollTop = kept; fitBoxes();
  { const f = $("pjoin") || $("porgname"); if (f && (PP.focus || !typing)) { f.focus(); f.setSelectionRange(f.value.length, f.value.length); } PP.focus = false; }
  for (const [field, value] of typed) { const i = side.querySelector(".pform input[data-field=\"" + field + "\"]"); if (i) i.value = value; }
  if (typing) { const f = $("pfind"); f.focus(); f.setSelectionRange(caret, caret); }
  else if (holding) { const f = holding === "card" ? root.querySelector(".pcard.on") : root.querySelector(holding); if (f) f.focus({preventScroll: true}); }   // a card opened from the keyboard keeps the keyboard
  const editing = root.querySelector(".pform input[data-field=\"" + (PP.field || "") + "\"]") || root.querySelector(".pform input"); PP.field = "";
  if (editing && !typing && document.activeElement === document.body) { editing.focus(); if (same && fieldCaret !== null) editing.setSelectionRange(fieldCaret, fieldCaret); }
}
function fitBoxes() {   // even columns: every card is one column wide, and an office spans as many columns as it has people, up to the row
  for (const g of document.querySelectorAll("#homein .poffices")) {
    for (const b of g.children) b.style.setProperty("--span", 1);   // counted with every office one column wide: a span past the row would add columns of its own
    const cols = getComputedStyle(g).gridTemplateColumns.split(" ").length;
    for (const b of g.children) b.style.setProperty("--span", Math.max(1, Math.min(Number(b.dataset.cards) || 1, cols)));
  }
}
function peopleCommand(rest) {   // the command /people, with the person's address (or name) where a number would go; the screen is drawn again when it is done
  const p = PP.data && PP.data.people.find(x => x.key === PP.key);
  if (!p) return false;
  if (S.mode !== "input") { say(BUSY); return false; }
  const key = p.key.replace(/\s+/g, " ").trim();
  if (rest === "me") run("/people me " + key, true);
  else run("/people " + key + " " + rest, rest !== "draft");
  return true;
}
function samePerson(other) {   // the open entry and the one picked are one person: the one with an address is the one kept
  const p = PP.data.people.find(x => x.key === PP.key), q = PP.data.people.find(x => x.key === other);
  if (!p || !q) return;
  if (S.mode !== "input") return say(BUSY);
  const flat = key => key.replace(/\s+/g, " ").trim(), kept = p.mail && !q.mail ? p : q;
  run("/people " + flat(p.key) + " same as " + flat(q.key), true);
  PP.join = false; PP.key = kept.key; PP.name = kept.name; drawPeople(PP.data);
}
function nameOrg() {
  const box = $("porgname"); if (!box) return;
  if (S.mode !== "input") return say(BUSY);
  run("/people my organization " + box.value.replace(/\s+/g, " ").trim(), true); PP.naming = false; drawPeople(PP.data);
}
function savePerson() {   // one Save for the whole form: each field that changed is its own /people command, run one after another
  const p = PP.data && PP.data.people.find(x => x.key === PP.key), inputs = [...$("homein").querySelectorAll(".pform input")];
  if (!p || !inputs.length) return;
  const changes = [];
  for (const input of inputs) {
    const text = input.value.replace(/\s+/g, " ").trim();
    if (input.dataset.field === "email" && text && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(text)) { input.setCustomValidity("This does not read as an email address"); input.reportValidity(); return; }
    if (text !== input.dataset.was) changes.push(input.dataset.field + (text ? " " + text : ""));
  }
  if (!changes.length) { PP.edit = false; return drawPeople(PP.data); }
  if (S.mode !== "input") return say(BUSY);
  const key = p.key.replace(/\s+/g, " ").trim(), commands = changes.map(c => "/people " + key + " " + c);
  run(commands[0], true, commands.slice(1)); PP.edit = false; drawPeople(PP.data);
}

// ---- connections: the facts, each a box, placed so that near ones sit together, and the links drawn between them ----
const KIND = {clash: ["Conflict", "var(--red)"], tight: ["No room", "var(--yellow)"], behind: ["Tracker behind", "var(--cyan)"],
              due: ["Due", "var(--yellow)"], unlogged: ["Not logged", "var(--dim)"]};
const HUES = ["var(--blue)", "var(--magenta)", "var(--green)", "var(--cyan)", "var(--yellow)"];
const CW = 172, CH = 92, FAR = 0.5, NS = "http://www.w3.org/2000/svg";
const M = {data: null, sig: "", Y: [], slot: [], cols: 0, rows: 0, k: 1, x: 0, y: 0, fit: 1, off: new Set(), query: "", linked: false, recent: false,
           pick: null, item: null, cells: [], of: [], asked: 0, kind: "", chose: false, lay: ""};
const CROWDED = 60;   // with more facts than this a map of all of them is too small to read: it opens on the connected ones
function seeded(a) { return () => { a |= 0; a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
// Places n points in the plane so that near ones in the given distances stay near (t-SNE, the exact small-n form).
function tsne(dist, n, perplexity, steps) {
  const P = new Float64Array(n * n), target = Math.log(perplexity), row = new Float64Array(n);
  for (let i = 0; i < n; i++) {
    let lo = -Infinity, hi = Infinity, beta = 1;
    for (let t = 0; t < 60; t++) {
      let sum = 0;
      for (let j = 0; j < n; j++) { row[j] = j === i ? 0 : Math.exp(-dist[i * n + j] * dist[i * n + j] * beta); sum += row[j]; }
      let H = 0;
      for (let j = 0; j < n; j++) { row[j] /= sum || 1; if (row[j] > 1e-9) H -= row[j] * Math.log(row[j]); }
      if (Math.abs(H - target) < 1e-4) break;
      if (H > target) { lo = beta; beta = hi === Infinity ? beta * 2 : (beta + hi) / 2; } else { hi = beta; beta = lo === -Infinity ? beta / 2 : (beta + lo) / 2; }
    }
    for (let j = 0; j < n; j++) P[i * n + j] = row[j];
  }
  for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) { const v = Math.max((P[i * n + j] + P[j * n + i]) / (2 * n), 1e-12); P[i * n + j] = P[j * n + i] = v; }
  const rand = seeded(1220), Y = new Float64Array(n * 2).map(() => (rand() - 0.5) * 1e-2), vel = new Float64Array(n * 2), num = new Float64Array(n * n);
  for (let it = 0; it < steps; it++) {
    let qsum = 0;
    for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) { const dx = Y[2 * i] - Y[2 * j], dy = Y[2 * i + 1] - Y[2 * j + 1], v = 1 / (1 + dx * dx + dy * dy); num[i * n + j] = num[j * n + i] = v; qsum += 2 * v; }
    const boost = it < 100 ? 4 : 1, momentum = it < 120 ? 0.5 : 0.8;
    for (let i = 0; i < n; i++) {
      let gx = 0, gy = 0;
      for (let j = 0; j < n; j++) if (j !== i) { const m = (boost * P[i * n + j] - num[i * n + j] / qsum) * num[i * n + j]; gx += m * (Y[2 * i] - Y[2 * j]); gy += m * (Y[2 * i + 1] - Y[2 * j + 1]); }
      vel[2 * i] = momentum * vel[2 * i] - 48 * gx; vel[2 * i + 1] = momentum * vel[2 * i + 1] - 48 * gy;
    }
    for (let k = 0; k < n * 2; k++) Y[k] += vel[k];
  }
  return Y;
}
// Gives each point its own cell so that the total distance moved is the least possible (the assignment problem).
function assign(cost) {
  const n = cost.length, m = cost[0].length, u = new Float64Array(n + 1), v = new Float64Array(m + 1), p = new Int32Array(m + 1), way = new Int32Array(m + 1);
  for (let i = 1; i <= n; i++) {
    p[0] = i; let j0 = 0; const minv = new Float64Array(m + 1).fill(Infinity), used = new Uint8Array(m + 1);
    do {
      used[j0] = 1; const i0 = p[j0]; let delta = Infinity, j1 = 0;
      for (let j = 1; j <= m; j++) if (!used[j]) { const cur = cost[i0 - 1][j - 1] - u[i0] - v[j]; if (cur < minv[j]) { minv[j] = cur; way[j] = j0; } if (minv[j] < delta) { delta = minv[j]; j1 = j; } }
      for (let j = 0; j <= m; j++) if (used[j]) { u[p[j]] += delta; v[j] -= delta; } else minv[j] -= delta;
      j0 = j1;
    } while (p[j0] !== 0);
    do { const j1 = way[j0]; p[j0] = p[j1]; j0 = j1; } while (j0);
  }
  const out = new Int32Array(n); for (let j = 1; j <= m; j++) if (p[j]) out[p[j] - 1] = j - 1; return out;
}
function near(i, j) { return i === j ? 100 : i < j ? M.data.near[i][j - i - 1] : M.data.near[j][i - j - 1]; }
function projectOf(number) { return M.data.projects.find(p => p.number === number) || {name: "", number}; }
function hue(number) { return HUES[Math.max(0, M.data.projects.findIndex(p => p.number === number)) % HUES.length]; }
function label(it) { return it.text; }
function from(it) { return it.record ? projectOf(it.project).name + ": the tracker" : it.title; }
function tie() {   // which connections each fact is in, and whether the map opens on the connected facts alone
  const d = M.data; M.of = d.items.map(() => []);
  for (const link of d.links) for (const i of link.items) M.of[i].push(link);
  if (!M.chose) M.linked = d.items.length > CROWDED && M.of.some(of => of.length);
  const b = $("maplinked"); b.classList.toggle("on", M.linked); b.setAttribute("aria-pressed", String(M.linked));
}
function place() {   // each fact on the map gets a spot between 0 and 1 both ways, from how near they are, then one cell each
  const all = M.data.items.map((_, i) => i), tied = all.filter(i => M.of[i].length), ids = M.linked && tied.length ? tied : all;
  const n = ids.length, view = $("mapview"), W = view.clientWidth || 800, H = view.clientHeight || 500;
  if (n < 4) M.Y = Array.from({length: n}, (_, i) => [n > 1 ? i / (n - 1) : 0.5, 0.5]);
  else {
    const dist = new Float64Array(n * n);
    for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) dist[i * n + j] = 1 - near(ids[i], ids[j]) / 100;
    const Y = tsne(dist, n, Math.max(2, Math.min(8, (n - 1) / 3)), n > 150 ? 350 : 600);
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    for (let i = 0; i < n; i++) { x0 = Math.min(x0, Y[2 * i]); x1 = Math.max(x1, Y[2 * i]); y0 = Math.min(y0, Y[2 * i + 1]); y1 = Math.max(y1, Y[2 * i + 1]); }
    M.Y = Array.from({length: n}, (_, i) => [(Y[2 * i] - x0) / (x1 - x0 || 1), (Y[2 * i + 1] - y0) / (y1 - y0 || 1)]);
  }
  M.cols = Math.max(1, Math.min(n, Math.round(Math.sqrt(n * (W / H) * (CH / CW))) || 1)); M.rows = Math.ceil(n / M.cols) || 1;
  const cells = M.cols * M.rows;
  const got = n ? assign(M.Y.map(([x, y]) => Array.from({length: cells}, (_, c) => { const dx = x * (M.cols - 1) - c % M.cols, dy = y * (M.rows - 1) - Math.floor(c / M.cols); return dx * dx + dy * dy; }))) : [];
  M.slot = all.map(() => -1); ids.forEach((i, at) => { M.slot[i] = got[at]; });      // -1: a fact that is not on the map as it is laid out now
}
function relay() { place(); build(); frame(null, false); paint(); M.lay = JSON.stringify([M.linked, M.of.map(of => of.length > 0)]); }
function build() {   // the cells, where place() put them
  const stage = $("stage"), d = M.data; stage.textContent = "";
  const svg = document.createElementNS(NS, "svg"); svg.id = "lines"; stage.appendChild(svg);
  stage.style.width = M.cols * CW + "px"; stage.style.height = M.rows * CH + "px";
  M.cells = d.items.map((it, i) => {
    const s = M.slot[i]; if (s < 0) return null;
    const c = el("button", "cell" + (M.of[i].length ? " has" : "")); c.dataset.item = i; c.style.setProperty("--c", hue(it.project));
    it.cx = (s % M.cols) * CW + CW / 2; it.cy = Math.floor(s / M.cols) * CH + CH / 2;
    c.style.left = (it.cx - CW / 2 + 4) + "px"; c.style.top = (it.cy - CH / 2 + 4) + "px";
    const k = el("div", "k"); k.appendChild(el("span", "", it.kind));
    if (M.of[i].length) { const f = el("span", "flag" + (M.of[i].some(l => l.kind === "clash") ? "" : " soft"), String(M.of[i].length)); k.appendChild(f); }
    c.appendChild(k); c.appendChild(el("b", "", label(it)));
    c.title = label(it) + "\nFrom " + from(it) + (it.record ? "" : "\n" + projectOf(it.project).name) + (M.of[i].length ? "\n" + M.of[i].length + (M.of[i].length === 1 ? " connection" : " connections") : "");
    stage.appendChild(c); return c;
  });
  const bar = $("mapprojects"); bar.textContent = "";
  for (const p of d.projects) {
    const b = el("button"); b.dataset.toggle = p.number; b.style.setProperty("--c", hue(p.number)); b.setAttribute("aria-pressed", String(!M.off.has(p.number)));
    b.appendChild(el("i")); b.appendChild(el("span", "", p.name)); b.appendChild(el("small", "", String(d.items.filter(it => it.project === p.number).length)));
    bar.appendChild(b);
  }
}
function move(glide) {
  const stage = $("stage"); stage.classList.toggle("glide", !!glide);
  stage.style.transform = "translate(" + M.x + "px," + M.y + "px) scale(" + M.k + ")"; stage.classList.toggle("far", M.k < FAR);
}
function frame(items, glide) {   // the view moved so that these items fill it; the whole map when none are named
  const view = $("mapview"), W = view.clientWidth, H = view.clientHeight; if (!W || !H || !M.data) return;
  let x0 = 0, y0 = 0, x1 = M.cols * CW, y1 = M.rows * CH, below = 44;      // room at the bottom for the note and the zoom buttons
  if (items) {
    below = 0;
    const its = items.filter(i => M.slot[i] >= 0).map(i => M.data.items[i]), pad = 36; if (!its.length) return;
    x0 = Math.min(...its.map(it => it.cx)) - CW / 2 - pad; x1 = Math.max(...its.map(it => it.cx)) + CW / 2 + pad;
    y0 = Math.min(...its.map(it => it.cy)) - CH / 2 - pad; y1 = Math.max(...its.map(it => it.cy)) + CH / 2 + pad;
  }
  const k = Math.min((W - 24) / (x1 - x0), (H - 24 - below) / (y1 - y0), items ? Math.max(M.k, 1) : 1.3);
  if (!items) M.fit = k;
  M.k = k; M.x = (W - (x0 + x1) * k) / 2; M.y = (H - below - (y0 + y1) * k) / 2; move(glide);
}
function zoom(by, px, py) {
  const k = Math.min(1.8, Math.max(M.fit * 0.8, M.k * by));
  M.x = px - (px - M.x) * k / M.k; M.y = py - (py - M.y) * k / M.k; M.k = k; move(false);
}
function seen(i) {   // whether the filters leave this item in
  const it = M.data.items[i];
  if (M.slot[i] < 0 || M.off.has(it.project)) return false;
  if (M.recent && !it.record && !(it.date && (new Date(M.data.today + "T12:00:00") - new Date(it.date + "T12:00:00")) / 864e5 <= 30)) return false;
  const q = M.query.trim().toLowerCase();
  return !q || [label(it), it.kind, it.title, it.doc].join(" ").toLowerCase().includes(q);
}
function paint() {
  const d = M.data; if (!d) return;
  const picked = d.links.find(l => l.key === M.pick), active = picked ? [picked] : M.item != null ? M.of[M.item] : null;
  const lit = active ? new Set(active.flatMap(l => l.items)) : null; if (lit && M.item != null) lit.add(M.item);
  const ok = d.items.map((_, i) => seen(i));
  M.cells.forEach((c, i) => {
    if (!c) return;
    c.classList.toggle("dim", !ok[i] || (lit ? !lit.has(i) : false));
    c.classList.toggle("sel", M.item === i); c.classList.toggle("ring", !!lit && lit.has(i) && M.item !== i);
  });
  const svg = $("lines"); svg.textContent = "";
  const mark = (tag, on, color, attrs) => { const e = document.createElementNS(NS, tag); if (on) e.setAttribute("class", "on"); e.style.setProperty("--c", color); for (const k in attrs) e.setAttribute(k, attrs[k]); svg.appendChild(e); };
  for (const link of d.links) {
    const its = link.items.filter(i => ok[i]).map(i => d.items[i]); if (!its.length) continue;
    const on = !!active && active.includes(link), color = (KIND[link.kind] || ["", "var(--dim)"])[1], a = its[0];
    for (const b of its.slice(1)) {
      const dx = b.cx - a.cx, dy = b.cy - a.cy;
      mark("path", on, color, {d: "M" + a.cx + " " + a.cy + " Q" + ((a.cx + b.cx) / 2 - dy * 0.14) + " " + ((a.cy + b.cy) / 2 + dx * 0.14) + " " + b.cx + " " + b.cy});
      mark("circle", on, color, {cx: b.cx, cy: b.cy, r: 4.5});
    }
    mark("circle", on, color, {cx: a.cx, cy: a.cy, r: its.length > 1 ? 4.5 : 6});
  }
  $("stage").classList.toggle("focus", !!active);
  const shown = ok.filter(Boolean).length;
  $("mapcount").textContent = (shown === d.items.length ? shown + (shown === 1 ? " fact" : " facts") : shown + (M.linked && M.slot.includes(-1) ? " connected" : "") + " of " + d.items.length + " facts")

    + (d.left_out ? "  \u00b7  " + d.left_out + " older ones are not on the map" : "");
  panel(ok);
}
function card(link) {
  // closed, a card is its kind and its title; the one that is chosen says what was found, what to do, and where it came from
  const d = M.data, kind = KIND[link.kind] || [link.kind, "var(--dim)"], on = M.pick === link.key || link.said != null, c = el("div", "find" + (on ? " on" : "") + (link.said != null ? " still" : "")); c.dataset.link = link.key; c.style.setProperty("--c", kind[1]);
  const tag = el("div", "tag", kind[0]); tag.appendChild(el("span", "", link.projects.length > 1 ? link.projects.length + " projects" : link.projects[0] || "")); c.appendChild(tag);
  const title = el("button", "title", link.title); title.setAttribute("aria-expanded", String(on)); c.appendChild(title);
  if (!on) return c;
  if (link.said != null) {   // one the user resolved: what they said, and the way back
    const rows = el("div", "factrows"); rows.appendChild(el("span", "", "You said")); rows.appendChild(el("div", "", link.said || "Nothing"));
    if (link.on) { rows.appendChild(el("span", "", "Resolved")); rows.appendChild(el("div", "", day(link.on))); }
    c.appendChild(rows);
    const b = el("button", "", "Reopen"); b.dataset.command = "/connections reopen " + link.key; b.dataset.stay = "1"; c.appendChild(b);
    return c;
  }
  const rows = el("div", "factrows"); rows.appendChild(el("span", "", "Found")); rows.appendChild(el("div", "", link.why));
  if (link.task) { rows.appendChild(el("span", "", "Next step")); rows.appendChild(el("div", "", link.task)); }
  c.appendChild(rows);
  const lines = el("div", "factlines");   // the facts it rests on, each with where it came from: two that read alike are told apart
  for (const i of link.items.slice(0, 8)) {
    const it = d.items[i], b = el("button"); b.dataset.item = i; b.style.setProperty("--c", hue(it.project)); b.title = "Show this fact on the map";
    b.appendChild(el("small", "", it.kind + " \u00b7 " + (it.record ? "the tracker" : it.title) + (link.projects.length > 1 ? " \u00b7 " + projectOf(it.project).name : "")));
    b.appendChild(el("span", "", label(it))); lines.appendChild(b);
  }
  if (link.items.length > 8) lines.appendChild(el("span", "more", "and " + (link.items.length - 8) + " more"));
  c.appendChild(lines);
  if (link.task) {
    const here = link.items.length && projectOf(d.items[link.items[0]].project).here;
    if (link.kind !== "unlogged") { const b = el("button", "main", "Add to tracker"); b.dataset.command = "/connections task " + link.key; b.title = "Eustace proposes the task and asks before it saves"; c.appendChild(b); }
    else if (here) { const b = el("button", "", "List them"); b.dataset.command = "/file"; c.appendChild(b); }
  }
  if (M.settle === link.key) {   // resolving: the user says what settles it, in their own words
    const f = el("div", "settle"), t = el("textarea"); t.id = "settletext"; t.rows = 3; t.maxLength = 400; t.value = M.said || "";
    t.placeholder = "What is the right answer, or what did Eustace miss? For example: these are two separate charges on the same quote.";
    t.setAttribute("aria-label", "What resolves this connection");
    f.appendChild(t);
    const save = el("button", "main", "Save and resolve"); save.id = "settlesave"; f.appendChild(save);
    const no = el("button", "", "Cancel"); no.id = "settleno"; f.appendChild(no);
    c.appendChild(f);
  } else { const b = el("button", "resolve", "Resolve"); b.dataset.settle = link.key; b.title = "Say what settles this, or what Eustace missed"; c.appendChild(b); }
  return c;
}
function panel(ok) {
  const d = M.data, root = $("mappanel"), was = root.dataset.at, at = M.item == null ? "all" : "item" + M.item, keep = was === at ? root.scrollTop : 0;
  if (document.activeElement && document.activeElement.id === "settletext") M.focus = true;   // typing goes on across a redraw
  root.textContent = ""; root.dataset.at = at;
  if (M.item == null) {
    const all = d.links.filter(l => !l.items.length || l.items.some(i => ok[i]));
    if (M.kind && M.kind !== "resolved" && !all.some(l => l.kind === M.kind)) M.kind = "";
    const done = (d.resolved || []).map(l => Object.assign({items: []}, l));
    if (M.kind === "resolved" && !done.length) M.kind = "";
    const list = M.kind === "resolved" ? done : all.filter(l => !M.kind || l.kind === M.kind);
    root.appendChild(el("h4", "", "Connections"));
    const kinds = el("div", "kinds");   // what was found, by kind: each chip is a filter
    const chip = (kind, text, n, color) => { const b = el("button", M.kind === kind ? "on" : "", text + " "); b.appendChild(el("small", "", String(n))); b.dataset.kind = kind; if (color) b.style.setProperty("--c", color); kinds.appendChild(b); };
    chip("", "All", all.length);
    for (const kind in KIND) { const n = all.filter(l => l.kind === kind).length; if (n) chip(kind, KIND[kind][0], n, KIND[kind][1]); }
    if (done.length) chip("resolved", "Resolved", done.length);
    if (all.length || done.length) root.appendChild(kinds);
    const waits = d.projects.filter(p => p.unread), unread = waits.reduce((n, p) => n + p.unread, 0);
    if (unread) {   // what is not read yet, in one place, with one button that reads it wherever it is
      const u = el("div", "unread", unread + (unread === 1 ? " document is" : " documents are") + " not read yet, so " + (unread === 1 ? "its" : "their") + " facts are not here: "
        + waits.map(p => p.name + " " + p.unread).join(", ") + ". Reading can take a few minutes.");
      const some = Math.min(unread, d.most_read), b = el("button", "", "Read " + (some === 1 ? "it" : (some < unread ? "the first " : "all ") + some) + " (one request each)");
      b.dataset.command = "/connections read all"; b.dataset.stay = "1"; u.appendChild(b); root.appendChild(u);
    }
    if (d.not_read_count) {   // what the last reading could not take in, and why: a map that stays empty says so
      const u = el("div", "unread", d.not_read_count + (d.not_read_count === 1 ? " document" : " documents") + " could not be read the last time:");
      for (const f of d.not_read) u.appendChild(el("div", "", (f.doc ? f.doc + ": " : "") + f.why));
      root.appendChild(u);
    }
    if (d.not_set_up && d.not_set_up.length) root.appendChild(el("div", "unread", (d.not_set_up.length === 1 ? "1 project folder has" : d.not_set_up.length + " project folders have")
      + " no record yet, so nothing from " + (d.not_set_up.length === 1 ? "it" : "them") + " is here: " + d.not_set_up.join(", ") + ". Set " + (d.not_set_up.length === 1 ? "it" : "them") + " up from Home."));
    if (!list.length) root.appendChild(el("div", "empty", d.links.length ? "Nothing among the facts shown." : "No connections found in the facts on record."));
    for (const link of list) root.appendChild(card(link));
    const t = $("settletext"); if (t && M.focus) { t.focus(); t.setSelectionRange(t.value.length, t.value.length); }
    M.focus = false;
  } else {
    const it = d.items[M.item], back = el("button", "", "\u2190 All connections"); back.id = "mapback"; root.appendChild(back);
    const head = el("div", "find still"); head.style.setProperty("--c", hue(it.project)); head.style.marginTop = "10px";
    const tag = el("div", "tag", it.kind); tag.appendChild(el("span", "", projectOf(it.project).name)); head.appendChild(tag);
    head.appendChild(el("button", "title", label(it)));
    const rows = el("div", "factrows"); rows.appendChild(el("span", "", "From")); rows.appendChild(el("div", "", it.record ? "the tracker" : it.title + (it.date ? ", " + day(it.date) : "")));
    if (it.doc) { rows.appendChild(el("span", "", it.loose ? "Not filed" : "File")); rows.appendChild(el("div", "", it.doc)); }
    head.appendChild(rows); root.appendChild(head);
    root.appendChild(el("h6", "", M.of[M.item].length ? "Its connections" : "No connections found"));
    for (const link of M.of[M.item]) root.appendChild(card(link));
    const others = d.items.map((_, i) => i).filter(i => i !== M.item && d.items[i].source !== it.source && near(M.item, i) > 0).sort((a, b) => near(M.item, b) - near(M.item, a)).slice(0, 4);
    const same = d.items.map((_, i) => i).filter(i => i !== M.item && d.items[i].source === it.source && d.items[i].project === it.project);
    if (same.length) {
      root.appendChild(el("h6", "", it.record ? "Also in the tracker" : "Also in this document"));
      const chips = el("div", "chips"); for (const i of same.slice(0, 12)) { const b = el("button", "", label(d.items[i])); b.dataset.item = i; b.style.setProperty("--c", hue(d.items[i].project)); chips.appendChild(b); }
      if (same.length > 12) chips.appendChild(el("span", "more", "and " + (same.length - 12) + " more"));
      root.appendChild(chips);
    }
    if (others.length) {
      root.appendChild(el("h6", "", "Related facts"));
      const chips = el("div", "chips"); for (const i of others) { const b = el("button", "", label(d.items[i])); b.dataset.item = i; b.style.setProperty("--c", hue(d.items[i].project)); chips.appendChild(b); } root.appendChild(chips);
    }
  }
  root.scrollTop = keep;
  const chosen = root.querySelector(".find.on"); if (chosen) chosen.scrollIntoView({block: "nearest"});   // the chosen card is in sight, whole
}
function drawMap(data) {
  const empty = $("mapempty");
  const waits = data && !data.error ? data.projects.filter(p => p.unread) : [], unread = waits.reduce((n, p) => n + p.unread, 0);
  // only the trackers' rows so far, and nothing joins them: the screen leads with what would fill it, not with a wall of boxes
  const unreadOnly = unread > 0 && !M.peek && data.items.length > 0 && !data.links.length && data.items.every(it => it.record);
  if (!data || data.error || !data.items.length || unreadOnly) {
    M.data = null; M.sig = ""; $("stage").textContent = ""; $("mappanel").textContent = ""; $("mapprojects").textContent = ""; $("mapcount").textContent = "";
    empty.textContent = "";
    if (data && data.error) empty.textContent = "Connections could not be read: " + data.error;
    else if (unreadOnly) {
      const some = Math.min(unread, data.most_read);
      const b = blank("No documents have been read yet", unread + (unread === 1 ? " document is" : " documents are") + " waiting to be read.",
        "Read " + (some === 1 ? "it" : (some < unread ? "the first " : "all ") + some), "/connections read all", true);
      b.appendChild(el("p", "cost", "Reading can take a few minutes, and uses one AI request for each document."));
      b.appendChild(el("button", "peek", "Show the tracker facts anyway"));
      empty.appendChild(b);
    }
    else if (data && ((data.projects || []).length || (data.not_set_up || []).length)) {   // projects, and no fact from them yet
      const unread = (data.projects || []).some(p => p.unread);
      empty.appendChild(blank("No facts on record yet", unread ? "" : "Facts show here once a project is set up.",
        unread ? "Read the documents" : "", "/connections read all", true));
      if (unread) empty.lastChild.appendChild(el("p", "cost", "Reading can take a few minutes, and uses one AI request for each document."));
    }
    else empty.appendChild(blank("Nothing to connect yet", "Each project's dates, amounts, and people show here once you choose your projects folder.",
      "Choose your projects folder", "/project folder choose", true));
    empty.classList.add("on"); $("map").classList.add("none"); return;
  }
  empty.classList.remove("on"); $("map").classList.remove("none");
  const sig = JSON.stringify([data.items.map(it => [it.project, it.doc, it.text]), data.near]), fresh = sig !== M.sig;
  M.data = data;
  tie();
  // the same facts can be joined differently (a day passes, a tracker row changes): the map is laid out again when what is on it changes
  const lay = JSON.stringify([M.linked, M.of.map(of => of.length > 0)]), again = fresh || lay !== M.lay; M.lay = lay;
  if (fresh) { M.sig = sig; M.pick = null; M.item = null; }
  if (again) place();
  if (!data.links.some(l => l.key === M.pick)) M.pick = null;
  if (M.item != null && (M.item >= data.items.length || M.slot[M.item] < 0)) M.item = null;
  build();
  if (again) frame(null, false); else move(false);
  paint();
}
function loadMap() {
  const asked = ++M.asked;
  if (!M.data) { $("mapempty").textContent = "Reading the facts on record..."; $("mapempty").classList.add("on"); }
  fetch(base + "connections").then(r => r.json()).then(data => { if (asked === M.asked && screen === "map") drawMap(data); }).catch(() => {});
}
$("mapempty").addEventListener("click", e => {
  if (e.target.closest(".peek")) { M.peek = true; return loadMap(); }
  const command = e.target.closest("[data-command]");
  if (command) { if (S.mode === "input") run(command.dataset.command, command.dataset.stay === "1"); else say(BUSY); }
});
$("mapbar").addEventListener("click", e => {
  const hint = e.target.closest(".hint > button"); if (hint) { e.stopPropagation(); hint.parentNode.classList.toggle("on"); return; }
  const b = e.target.closest("button"); if (!b || !M.data) return;
  if (b.dataset.toggle) { const n = Number(b.dataset.toggle); if (M.off.has(n)) M.off.delete(n); else M.off.add(n); b.setAttribute("aria-pressed", String(!M.off.has(n))); }
  else if (b.id === "maplinked") {   // the map is laid out again with the connected facts alone, or with all of them
    M.linked = !M.linked; M.chose = true; b.classList.toggle("on", M.linked); b.setAttribute("aria-pressed", String(M.linked));
    if (M.item != null && M.linked && !M.of[M.item].length) M.item = null;
    return relay();
  }
  else if (b.id === "maprecent") { M.recent = !M.recent; b.classList.toggle("on", M.recent); b.setAttribute("aria-pressed", String(M.recent)); }
  paint();
});
$("mapsearch").addEventListener("input", e => { M.query = e.target.value; paint(); });
$("mappanel").addEventListener("input", e => { if (e.target.id === "settletext") M.said = e.target.value; });
$("mappanel").addEventListener("click", e => {
  if (!M.data) return;
  const command = e.target.closest("[data-command]");
  if (command) { if (S.mode === "input") run(command.dataset.command, command.dataset.stay === "1"); else say(BUSY); return; }
  const settle = e.target.closest("[data-settle]");
  if (settle) { M.settle = settle.dataset.settle; M.said = ""; M.focus = true; return paint(); }
  if (e.target.closest("#settleno")) { M.settle = null; return paint(); }
  if (e.target.closest("#settlesave")) {
    const said = M.said.replace(/\s+/g, " ").trim();
    if (!said) { say("Say what settles it first.", $("settletext"), true); $("settletext").focus(); return; }
    if (S.mode !== "input") return say(BUSY);
    run("/connections resolve " + M.settle + " " + said, true); M.settle = null; M.pick = null; return;
  }
  if (e.target.closest(".settle")) return;
  const kind = e.target.closest("[data-kind]");
  if (kind) { M.kind = kind.dataset.kind; M.pick = null; return paint(); }
  if (e.target.closest("#mapback")) { M.item = null; M.pick = null; return paint(); }
  const item = e.target.closest("[data-item]");
  if (item) {
    M.item = Number(item.dataset.item); M.pick = null;
    if (M.slot[M.item] < 0) {   // a fact that is not on the map of connected facts: the map of all of them, at this one
      M.linked = false; M.chose = true; $("maplinked").classList.remove("on"); $("maplinked").setAttribute("aria-pressed", "false"); place(); build(); frame(null, false);
    }
    paint(); return frame([M.item], true);
  }
  const found = e.target.closest("[data-link]"), link = found && M.data.links.find(l => l.key === found.dataset.link);
  if (link) { M.pick = M.pick === link.key ? null : link.key; M.item = null; paint(); if (M.pick && link.items.length) frame(link.items, true); }
});
let grab = null, dragged = false;
$("mapview").addEventListener("pointerdown", e => { dragged = false; if (e.button === 0 && !e.target.closest("#mapzoom")) grab = {x: e.clientX, y: e.clientY, mx: M.x, my: M.y, moved: false}; });
$("mapview").addEventListener("pointermove", e => {
  if (!grab) return;
  if (!grab.moved && Math.hypot(e.clientX - grab.x, e.clientY - grab.y) < 5) return;
  if (!grab.moved) { grab.moved = true; $("mapview").classList.add("drag"); try { $("mapview").setPointerCapture(e.pointerId); } catch (err) {} }
  M.x = grab.mx + e.clientX - grab.x; M.y = grab.my + e.clientY - grab.y; move(false);
});
for (const end of ["pointerup", "pointercancel"]) $("mapview").addEventListener(end, () => { dragged = !!grab && grab.moved; grab = null; $("mapview").classList.remove("drag"); });
$("mapview").addEventListener("click", e => {
  if (dragged) { dragged = false; return; }
  if (!M.data || e.target.closest("#mapzoom")) return;
  const cell = e.target.closest(".cell");
  M.item = cell && M.item !== Number(cell.dataset.item) ? Number(cell.dataset.item) : null; M.pick = null; paint();
});
$("mapview").addEventListener("wheel", e => {
  e.preventDefault(); if (!M.data) return;
  const r = $("mapview").getBoundingClientRect(); zoom(Math.exp(-e.deltaY * 0.0015), e.clientX - r.left, e.clientY - r.top);
}, {passive: false});
const middle = by => { const v = $("mapview"); if (M.data) zoom(by, v.clientWidth / 2, v.clientHeight / 2); };
$("zoomin").addEventListener("click", () => middle(1.3));
$("zoomout").addEventListener("click", () => middle(1 / 1.3));
$("zoomfit").addEventListener("click", () => frame(null, true));

let told = 0;
let sideOn = true, toldAll = "";
function useKept() {   // the side column as it was left at the last start (Eustace keeps it: the page's address changes)
  const kept = S.kept || {};
  sideOn = kept.on !== false;
  document.body.classList.toggle("tech", kept.tech === true);
  for (const name of ["pane", "side"]) if (kept[name] > 0) document.documentElement.style.setProperty("--" + name + "-width", kept[name] + "px");
}
function measure() {
  // the conversation's width in characters (kept as it was while another screen is shown), the window's size, and
  // whether the side column is wanted: Eustace decides from these what goes beside the conversation
  const one = $("ruler").getBoundingClientRect().width / 10;
  if ($("talk").clientWidth) told = Math.floor(($("talk").clientWidth - 2) / (one || 8));
  const now = [told, innerWidth, innerHeight, sideOn].join();
  if (now === toldAll) return;
  toldAll = now;
  const size = {width: innerWidth, height: innerHeight, side: sideOn};
  if (told) size.columns = told;
  post("size", size);
}
addEventListener("resize", () => { redraw(); measure(); grow(); drawSide(); fitBar(); if (screen === "people") fitBoxes(); if (screen === "map" && M.data) frame(null, false); });
new ResizeObserver(() => { measure(); if (P.data && P.data.kind === "slides") fitSlide(); }).observe($("talk"));
new ResizeObserver(() => { if (P.data && P.data.kind === "slides") fitSlide(); }).observe($("panebody"));

// ---- beside the conversation: the side panel and the preview pane. What a file, a note or a list says is put in as text ----
const folded = new Set();
const P = {v: "", data: null, key: "", reading: null, jumps: 0, shown: 0};   // the pane: what was asked for, what is drawn
function entry(tag, cls, mark, text) { const e = el(tag, "entry " + cls); e.appendChild(el("i", "", mark)); e.appendChild(el("span", "", text)); return e; }
function section(name, title, extra) {
  const s = el("section", folded.has(name) ? "folded" : ""); s.dataset.name = name;
  const h = el("h5", "", title); if (extra) h.appendChild(el("b", "", extra)); s.appendChild(h);
  return s;
}
function fileRows(into, list, files, earlier) {
  for (const f of files) {
    const row = entry(f.see ? "button" : "div", "", f.see ? "\u25eb" : "\u00b7", f.name);
    if (f.see) { row.dataset.list = list; row.dataset.at = f.at; row.dataset.name = f.name; row.title = "Show it in the preview"; }
    if (f.new) row.lastElementChild.appendChild(el("small", "", "new"));
    into.appendChild(row);
  }
  if (earlier) into.appendChild(el("div", "more", "and " + earlier + " earlier"));
}
function drawSide() {
  const d = S.side, panel = $("panel"), at = panel.scrollTop;
  document.body.classList.toggle("side", !!(d || S.pane)); document.body.classList.toggle("pane", !!S.pane);
  // Side panel, above the conversation: it can be pressed only when pressing it would change something
  const narrow = innerWidth < (S.side_min || 0), has = !!S.side_has, toggle = $("sidetoggle");
  toggle.disabled = narrow || !has; toggle.setAttribute("aria-pressed", String(sideOn && !narrow && has));
  toggle.title = narrow ? "Make the window wider to see the side panel" : !has ? "Nothing to show yet"
    : "Show or hide the plan, the notes, the files, and the preview beside the conversation (Ctrl+B)";
  panel.textContent = "";
  if (d) {
    if (d.tasks.length) {
      const done = d.tasks.filter(t => t.status === "done").length, all = done === d.tasks.length;
      const s = section("progress", "PROGRESS", all ? "DONE" : done + " OF " + d.tasks.length);
      const meter = el("div", "meter" + (all ? " done" : "")), bar = el("i"); bar.style.width = (100 * done / d.tasks.length) + "%"; meter.appendChild(bar); s.appendChild(meter);
      for (const t of d.tasks) s.appendChild(t.status === "done" ? entry("div", "done", "\u2713", t.text) : t.status === "in_progress" ? entry("div", "now", "\u276f", t.text) : entry("div", "todo", "\u00b7", t.text));
      panel.appendChild(s);
    }
    if (d.notes_hidden) {
      const s = section("notes", "EUSTACE'S NOTES", "HIDDEN"); s.appendChild(el("div", "more", "/scratchpad show brings them back")); panel.appendChild(s);
    } else if (d.notes.length) {
      const s = section("notes", "EUSTACE'S NOTES");
      for (const n of d.notes) {
        const note = el("div", "note"); note.appendChild(el("b", "", n.name));
        if (n.chart) note.appendChild(drawChart(n.chart, Math.max(220, (panel.clientWidth || 300) - 30), true));
        else note.appendChild(el("div", "", n.text));
        s.appendChild(note);
      }
      panel.appendChild(s);
    }
    if (d.using.length) { const s = section("using", "USING"); fileRows(s, "using", d.using, d.using_earlier); panel.appendChild(s); }
    if (d.changed.length) { const s = section("changed", "CHANGED"); fileRows(s, "changed", d.changed, d.changed_earlier); panel.appendChild(s); }
    if (d.todos.length) {
      const left = d.todos.filter(t => !t.done).length;
      const s = section("todos", "YOUR LIST", left ? left + " TO DO" : "ALL DONE");
      for (const t of d.todos) {
        const row = entry("button", t.done ? "done" : "mine", t.done ? "\u2713" : String(t.n), t.text);
        row.dataset.todo = t.n; row.dataset.done = t.done ? "1" : ""; row.title = t.done ? "Open it again" : "Tick it off";
        s.appendChild(row);
      }
      panel.appendChild(s);
    }
  }
  panel.scrollTop = at;
  if (!S.pane) { P.v = ""; P.data = null; P.key = ""; }
  else if (S.pane.v !== P.v) {
    const asked = P.v = S.pane.v, jumps = S.pane.jumps;
    fetch(base + "preview").then(r => r.json()).then(data => { if (S.pane && S.pane.v === asked) drawPane(data, jumps); }).catch(() => {});
  }
  measure();
}
function paneSay(text, bad) { $("panebody").appendChild(el("div", "panesay" + (bad ? " bad" : ""), text)); }
function gridRows(upTo) {   // a long sheet is drawn as far as it has been scrolled to
  const g = P.grid; if (!g) return;
  for (; g.shown < Math.min(upTo, g.sheet.rows.length); g.shown += 1) {
    const [number, cells] = g.sheet.rows[g.shown], tr = el("tr");
    tr.appendChild(el("th", "", String(number)));
    if (g.shown < g.sheet.frozen) { tr.className = "frozen"; tr.style.setProperty("--top", (22 * (g.shown + 1)) + "px"); }
    let at = 0;
    for (const [place, text, what, fill, span] of cells) {
      for (; at < place; at += 1) tr.appendChild(el("td"));
      const td = el("td", [what & 1 ? "r" : "", what & 2 ? "b" : "", what & 4 ? "f" : "", what & 8 ? "chg" : ""].join(" ").trim(), text);
      if (span > 1) td.colSpan = span;
      if (fill) { td.style.background = fill[0]; td.style.color = fill[1]; }
      if (text.length > 12) td.title = text;
      tr.appendChild(td); at = place + span;
    }
    for (; at < g.sheet.cols.length; at += 1) tr.appendChild(el("td"));
    if (at === g.sheet.cols.length && g.sheet.spill) tr.appendChild(el("td", "past"));
    g.body.appendChild(tr);
  }
}
function drawSheet(d) {
  const tabs = $("panetabs"), body = $("panebody");
  d.tabs.forEach(([name, changed], n) => {
    const b = el("button", (n === d.tab ? "on " : "") + (changed ? "chg" : ""), (name.length > 28 ? name.slice(0, 27) + "\u2026" : name) + (changed ? " *" : ""));
    b.dataset.tab = n; b.title = name + (changed ? " (changed)" : ""); tabs.appendChild(b);
  });
  const sheet = d.sheet;
  if (!sheet) return paneSay("The workbook has no sheets.");
  if (!sheet.rows.length) paneSay("An empty sheet.");
  const table = el("table", "grid"), group = el("colgroup"), head = el("tr"), gutter = String(sheet.of).length + 2.5;
  let wide = gutter;
  const first = el("col"); first.style.width = gutter + "ch"; group.appendChild(first); head.appendChild(el("th"));
  for (const [letters, width] of sheet.cols) { const col = el("col"); col.style.width = (width + 2) + "ch"; wide += width + 2; group.appendChild(col); head.appendChild(el("th", "", letters)); }
  if (sheet.spill) { const col = el("col"); col.style.width = (sheet.spill + 2) + "ch"; wide += sheet.spill + 2; group.appendChild(col); head.appendChild(el("td", "past")); }
  table.style.width = wide + "ch";
  const thead = el("thead"); thead.appendChild(head); table.appendChild(group); table.appendChild(thead);
  P.grid = {sheet, body: el("tbody"), shown: 0}; table.appendChild(P.grid.body);
  gridRows(Math.max(150, (sheet.first || 0) + 80));
  if (sheet.rows.length) body.appendChild(table);
  $("panefoot").textContent = [sheet.rows.length ? sheet.rows.length.toLocaleString() + (sheet.rows.length === 1 ? " row" : " rows") + " \u00b7 " + sheet.cols.length + (sheet.cols.length === 1 ? " column" : " columns") : "",
    sheet.cut ? "more not shown" : "", d.left_out].filter(Boolean).join(" \u00b7 ");
}
function shapeText(shape, into) {
  for (const [level, text, changed] of shape.lines) {
    const p = el("p", changed && !shape.all ? "chg" : "", (shape.bullets ? "\u2022 " : "") + text);
    if (level) p.style.paddingLeft = (level * 1.2) + "em";
    into.appendChild(p);
  }
  if (shape.rows.length) {
    const table = el("table");
    for (const [changed, row] of shape.rows) { const tr = el("tr", changed && !shape.all ? "chg" : ""); for (const cell of row) tr.appendChild(el("td", "", cell)); table.appendChild(tr); }
    into.appendChild(table);
  }
}
function fitSlide() {   // the whole slide is in sight; text too long for its shape is made smaller, down to where it can still be read
  const slide = document.querySelector("#panebody .slide");
  if (slide) slide.style.maxWidth = Math.max(($("panebody").clientHeight - 26) / (P.data.ratio || 0.5625), 260) + "px";
  for (const node of document.querySelectorAll("#panebody .shape")) {
    node.style.fontSize = "";
    let size = parseFloat(getComputedStyle(node).fontSize);
    const least = Math.max(size * 0.5, 8);
    while (node.scrollHeight > node.clientHeight + 1 && size > least) { size *= 0.93; node.style.fontSize = size + "px"; }
  }
}
function drawSlide(d) {
  const tabs = $("panetabs"), body = $("panebody");
  if (!d.count) return paneSay("The deck has no slides.");
  const back = el("button", "", "\u2039"), on = el("button", "", "\u203a");
  back.dataset.tab = d.tab - 1; back.disabled = d.tab <= 0; back.title = "The slide before"; on.dataset.tab = d.tab + 1; on.disabled = d.tab >= d.count - 1; on.title = "The next slide";
  tabs.appendChild(back); tabs.appendChild(el("span", "", "Slide " + (d.tab + 1) + " of " + d.count)); tabs.appendChild(on);
  const others = d.changed.filter(n => n !== d.tab);
  if (others.length) {
    tabs.appendChild(el("small", "", "changed:"));
    for (const n of others.slice(0, 12)) { const b = el("button", "chg", String(n + 1)); b.dataset.tab = n; tabs.appendChild(b); }
  }
  const wrap = el("div", "slidewrap"), slide = el("div", "slide"), loose = el("div", "loose");
  slide.style.aspectRatio = String(1 / (d.ratio || 0.5625));
  for (const shape of d.slide.shapes) {
    const text = shape.kind === "picture" ? null : shape.kind === "chart" ? "Chart" : "";
    if (!shape.box) {
      if (shape.kind === "picture") continue;
      const part = el("div", shape.all ? "chg" : ""); shapeText(shape, part); loose.appendChild(part);
      continue;
    }
    const node = el("div", "shape " + shape.kind + (shape.centered ? " centered" : "") + (shape.all ? " all" : ""), shape.kind === "picture" ? "Picture" : text);
    const [x, y, w, h] = shape.box.map(v => Math.round(v * 10000) / 100);
    node.style.left = x + "%"; node.style.top = y + "%"; node.style.width = Math.max(w, 2) + "%"; node.style.height = Math.max(h, 2) + "%";
    shapeText(shape, node); slide.appendChild(node);
  }
  wrap.appendChild(slide);
  if (loose.childNodes.length) { loose.insertBefore(el("h6", "", "Also on this slide"), loose.firstChild); wrap.appendChild(loose); }
  if (d.slide.notes) { const notes = el("div", "slidenotes"); notes.appendChild(el("h6", "", "Notes")); notes.appendChild(document.createTextNode(d.slide.notes)); wrap.appendChild(notes); }
  body.appendChild(wrap);
  $("panefoot").textContent = [d.slide.title, d.left_out].filter(Boolean).join(" \u00b7 ");
  fitSlide();
}
function drawDoc(d) {
  if (!d.paragraphs.length) return paneSay("No text.");
  const doc = el("div", "doc");
  for (const [what, text, changed] of d.paragraphs) doc.appendChild(el("p", what + (changed ? " chg" : ""), (what === "bullet" ? "\u2022 " : "") + text));
  $("panebody").appendChild(doc);
  $("panefoot").textContent = [d.paragraphs.length.toLocaleString() + (d.paragraphs.length === 1 ? " paragraph" : " paragraphs"), d.left_out].filter(Boolean).join(" \u00b7 ");
}
function toChange() {   // the first thing the request changed, brought into sight with a little above it
  const body = $("panebody"), mark = body.querySelector(".chg, .all");
  if (!mark) return;
  const box = mark.getBoundingClientRect(), frame = body.getBoundingClientRect(), frozen = P.grid ? 22 * (P.grid.sheet.frozen + 1) : 0;
  body.scrollTop += box.top - frame.top - frozen - Math.min(66, frame.height / 4);
  if (box.left < frame.left + 60 || box.right > frame.right) body.scrollLeft += box.left - frame.left - 90;
}
function drawPane(d, jumps) {
  const body = $("panebody"), key = [d.name, d.kind, d.tab].join("\n"), at = [body.scrollLeft, body.scrollTop];
  const stay = key === P.key && d.reading === P.reading && jumps === P.jumps;   // the same thing read again: it stays where it was scrolled to
  P.data = d; P.key = key; P.reading = d.reading; P.jumps = jumps; P.grid = null;
  $("panename").textContent = d.name || ""; $("panename").title = d.name || "";
  const said = $("panesaid"); said.textContent = d.said || ""; said.hidden = !d.said; said.disabled = !d.said || d.said === "new file";
  $("panetabs").textContent = ""; body.textContent = ""; $("panefoot").textContent = "";
  if (d.kind === "sheet") drawSheet(d);
  else if (d.kind === "slides") drawSlide(d);
  else if (d.kind === "text") drawDoc(d);
  else paneSay(d.error || "There is no file in the preview.", true);
  if (stay) { if (P.grid) gridRows(Math.ceil((at[1] + body.clientHeight) / 22) + 60); body.scrollLeft = at[0]; body.scrollTop = at[1]; }
  else { body.scrollLeft = 0; body.scrollTop = 0; if (d.kind !== "slides") toChange(); }
}
$("panebody").addEventListener("scroll", () => {
  const body = $("panebody");
  if (P.grid && body.scrollHeight - body.scrollTop - body.clientHeight < 600) gridRows(P.grid.shown + 150);
});
$("panebody").addEventListener("keydown", e => {
  if (!P.data || P.data.kind !== "slides" || !["ArrowLeft", "ArrowRight", "PageUp", "PageDown"].includes(e.key)) return;
  e.preventDefault(); post("pane", {tab: P.data.tab + (e.key === "ArrowRight" || e.key === "PageDown" ? 1 : -1)});
});
$("panetabs").addEventListener("click", e => { const b = e.target.closest("[data-tab]"); if (b && !b.disabled) post("pane", {tab: Number(b.dataset.tab)}); });
$("panesaid").addEventListener("click", () => post("pane", {change: true}));
$("paneoff").addEventListener("click", () => post("pane", {off: true}));
$("paneopen").addEventListener("click", () => { if (S.mode === "input") run("/preview open", true); });
$("panel").addEventListener("click", e => {
  const head = e.target.closest("h5");
  if (head) { const name = head.parentNode.dataset.name; if (!folded.delete(name)) folded.add(name); head.parentNode.classList.toggle("folded", folded.has(name)); return; }
  const todo = e.target.closest("[data-todo]");
  if (todo) return void post("todo", {n: Number(todo.dataset.todo), done: !todo.dataset.done});
  const file = e.target.closest("[data-list]");
  if (file) post("pane", {show: {list: file.dataset.list, at: Number(file.dataset.at), name: file.dataset.name}});
});
function sideSwitch() { sideOn = !sideOn; post("keep", {on: sideOn}); drawSide(); }
$("sidetoggle").addEventListener("click", sideSwitch);
document.addEventListener("keydown", e => {
  if (!e.ctrlKey || e.altKey || e.shiftKey || e.metaKey) return;
  if (e.key.toLowerCase() === "b") { e.preventDefault(); sideSwitch(); }
  else if (e.key.toLowerCase() === "p") { e.preventDefault(); post("pane", {toggle: true}); }   // the terminal view's key for the preview; there is nothing here worth printing
});
// the side column's width is the user's to set, one width with the preview in it and one without
function sideWidth(px) {
  const name = document.body.classList.contains("pane") ? "pane" : "side", root = document.documentElement.style;
  if (px == null) root.removeProperty("--" + name + "-width"); else root.setProperty("--" + name + "-width", Math.round(px) + "px");
  return {[name]: px == null ? null : Math.round(px)};
}
$("divider").addEventListener("pointerdown", e => {
  e.preventDefault(); $("divider").setPointerCapture(e.pointerId); $("divider").classList.add("drag");
  let set = null;
  const move = m => { set = sideWidth(Math.max(240, innerWidth - m.clientX)); };
  const done = () => { $("divider").classList.remove("drag"); $("divider").removeEventListener("pointermove", move); if (set) post("keep", set); measure(); };
  $("divider").addEventListener("pointermove", move);
  $("divider").addEventListener("pointerup", done, {once: true}); $("divider").addEventListener("pointercancel", done, {once: true});
});
$("divider").addEventListener("dblclick", () => { post("keep", sideWidth(null)); measure(); });
addEventListener("pagehide", () => { navigator.sendBeacon(base + "api/bye", new Blob(["{}"], {type: "application/json"})); });

function listen() {
  const stream = new EventSource(base + "events");
  let fails = 0;
  stream.onmessage = m => { fails = 0; apply(JSON.parse(m.data)); };
  stream.onerror = () => { fails += 1; if (fails > 8 && !S.ended) { lost = true; drawState(); } };
}
drawAll(); measure(); listen(); $("box").focus();
</script></body></html>
"""
PAGE = PAGE.replace("__MAIL_EVERY__", str(ui.commands.MAIL_EVERY)).replace("__SENT_LIMIT__", str(SENT_LIMIT)).replace("__LOGO__", _page_logo()).replace("__ICON__", base64.b64encode(ui.logo.ico()).decode("ascii"))
