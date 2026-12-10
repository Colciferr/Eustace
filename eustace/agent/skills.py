"""Agent skills (SKILL.md): finding, reading and trusting them."""

import hashlib
import os
import re
from rich.markup import escape
from rich.panel import Panel

import eustace.agent.trim  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, install, security, toolset, ui

# ---------------------------------------------------------------------
# AGENT SKILLS (the open SKILL.md format): <skills dir>/<name>/SKILL.md, whose frontmatter has a name and a
# description. Only the name and description go in the system prompt; load_skill returns the rest on demand.
# Skills in ~/.eustace/skills load silently (that folder is protected, like ~/.eustace/AGENT.md). Skills in
# ~/.agents/skills and in a project's .agents/skills load only after a trust decision pinned to a hash of the
# whole skill folder, so a changed SKILL.md, reference file or script prompts again.
# ---------------------------------------------------------------------

SKILL_NAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_SKILL_NAME = 64
MAX_SKILL_DESCRIPTION = 1024
MAX_SKILL_MD_BYTES = 32 * 1024
MAX_SKILL_FILE_CHARS = 30000
MAX_SKILL_FOLDER_BYTES = 4 * 1024 * 1024
MAX_SKILL_FILES = 200
MAX_SKILLS = 50
AGENTS_SKILLS_HOME = os.path.join(os.path.expanduser("~"), ".agents", "skills")
SKILLS: dict[str, dict] = {}  # name -> {name, description, dir, folder, source, digest}; rebuilt with the system prompt
# Skill folders that were found and not loaded: the name someone would ask for (the folder's) ->
# {folder, why (follows "its folder <path> "), fix (a sentence for the user)}. Rebuilt with SKILLS.
SKILL_PROBLEMS: dict[str, dict] = {}
FIX_SKILL_FILE = "It loads once its SKILL.md is corrected; no restart is needed."
FIX_SKILL_TRUST = "It is asked about when Eustace starts and after /new, or when you type /skills."
_SKILL_SESSION_DENIED: dict[str, str] = {}  # normcased skill folder -> digest declined for this process


def _parse_frontmatter(text: str) -> tuple[dict, str] | None:
    """The top-level `key: value` pairs between the opening and closing --- lines, and the body after them.
    Handles quoted values and | or > block values; nested keys (such as under metadata:) are ignored."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return None
    meta: dict[str, str] = {}
    key, block, sep = None, None, " "
    for line in lines[1:end] + ["end:"]:
        if block is not None:
            if line[:1] in (" ", "\t") or not line.strip():
                block.append(line.strip())
                continue
            meta[key] = sep.join(block).strip()
            key, block = None, None
        m = re.match(r"([A-Za-z0-9_-]+):(?:\s+(.*))?$", line)
        if not m:
            continue
        k, v = m.group(1).lower(), (m.group(2) or "").strip()
        if v in ("", "|", "|-", "|+", ">", ">-", ">+"):
            # the lines under "parameters:" are a list, read by _skill_parameters: they stay one to a line
            key, block, sep = k, [], "\n" if v.startswith("|") or k == "parameters" else " "
            continue
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        meta[k] = v
    return meta, "\n".join(lines[end + 1:]).strip()


MAX_SKILL_PARAMETERS = 8


def _skill_parameters(block: str) -> list[dict]:
    """The details a skill asks for when its shortcut is typed with nothing after it, from the "parameters:"
    list in its frontmatter. Each entry starts with "- name: ..." and may give:
      ask       the question put to the user (default: the name, as words)
      options   likely answers to choose from, as [a, b, c] or a, b, c (the user can still type another)
      default   the answer when the user gives none
      required  true when the skill cannot start without it (default: false; Enter skips an optional one)
    "key", "description" and "requirement: required", the words Goose recipes use, are read as name, ask and
    required. An entry with no usable name is left out."""
    entries: list[dict] = []
    for line in block.splitlines():
        line = line.strip()
        if line.startswith("-"):
            entries.append({})
            line = line[1:].strip()
        m = re.match(r"([A-Za-z_]+):\s*(.*)$", line)
        if not m or not entries:
            continue
        key, value = m.group(1).lower(), m.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        entries[-1][{"key": "name", "description": "ask", "prompt": "ask", "choices": "options"}.get(key, key)] = value
    found = []
    for entry in entries:
        name = re.sub(r"[^a-z0-9]+", "_", entry.get("name", "").lower()).strip("_")
        if not name or any(p["name"] == name for p in found):
            continue
        # separated by commas; one that has a comma of its own is in quotes
        options = [a or b or c.strip() for a, b, c in re.findall(r'\s*(?:"([^"]*)"|\'([^\']*)\'|([^,]+)),?', entry.get("options", "").strip("[]"))]
        required = entry.get("required", "").lower() in ("true", "yes") or entry.get("requirement", "").lower() == "required"
        label = name.replace("_", " ").capitalize()
        found.append({"name": name, "label": label, "ask": toolset.plan._clean_line(entry.get("ask") or label, 200),
                      "options": [toolset.plan._clean_line(o, 100) for o in options if o][:toolset.web.MAX_QUESTION_OPTIONS],
                      "default": toolset.plan._clean_line(entry.get("default", ""), 200), "required": required})
    return found[:MAX_SKILL_PARAMETERS]


def _skill_digest(folder: str) -> tuple[str | None, str | None]:
    """(sha256 over every file's relative path and bytes, None), or (None, why the folder can't be used).
    A link or junction anywhere inside makes the whole skill unusable rather than being followed."""
    h = hashlib.sha256()
    count = total = 0
    for root, dirs, files in os.walk(folder):
        dirs.sort()
        for d in dirs:
            if security.paths._is_link_or_junction(os.path.join(root, d)):
                return None, f"contains a link or junction ({d})"
        for name in sorted(files):
            path = os.path.join(root, name)
            if security.paths._is_link_or_junction(path):
                return None, f"contains a link ({name})"
            count += 1
            if count > MAX_SKILL_FILES:
                return None, f"has more than {MAX_SKILL_FILES} files"
            try:
                with open(path, "rb") as f:
                    data = f.read(MAX_SKILL_FOLDER_BYTES + 1)
            except OSError as e:
                return None, f"can't read {name} ({e.strerror or e})"
            total += len(data)
            if total > MAX_SKILL_FOLDER_BYTES:
                return None, f"is larger than {MAX_SKILL_FOLDER_BYTES // (1024 * 1024)} MiB"
            rel = os.path.relpath(path, folder).replace(os.sep, "/")
            h.update(rel.encode("utf-8") + b"\0" + str(len(data)).encode() + b"\0" + data)
    return h.hexdigest(), None


def _read_skill(folder: str, source: str) -> tuple[dict | None, str | None]:
    """The skill in `folder` as a dict, or (None, why it was skipped)."""
    dirname = os.path.basename(os.path.normpath(folder))
    md = os.path.join(folder, "SKILL.md")
    if not os.path.isfile(md):
        return None, None  # not a skill folder; skipped without a warning
    if security.paths._is_link_or_junction(folder) or security.paths._is_link_or_junction(md):
        return None, "is a link or junction"
    try:
        with open(md, "rb") as f:
            raw = f.read(MAX_SKILL_MD_BYTES + 1)
    except OSError as e:
        return None, f"can't be read ({e.strerror or e})"
    if len(raw) > MAX_SKILL_MD_BYTES:
        return None, f"SKILL.md is larger than {MAX_SKILL_MD_BYTES // 1024} KiB"
    parsed = _parse_frontmatter(raw.decode("utf-8-sig", errors="replace"))
    if parsed is None:
        return None, "SKILL.md has no --- frontmatter"
    meta, body = parsed
    name, description = meta.get("name", "").strip(), " ".join(meta.get("description", "").split())
    if not (SKILL_NAME_RE.fullmatch(name) and len(name) <= MAX_SKILL_NAME):
        return None, "name must be lowercase letters, digits and single hyphens (at most 64)"
    if not description:
        return None, "has no description"
    if not body:
        return None, "SKILL.md has no instructions after the frontmatter"
    digest, err = _skill_digest(folder)
    if err:
        return None, err
    return {"name": name, "description": security.paths._visible_controls(description[:MAX_SKILL_DESCRIPTION]),
            "dir": os.path.realpath(folder), "folder": dirname, "source": source, "digest": digest,
            "parameters": _skill_parameters(meta.get("parameters", ""))}, None


# Starter skills that ship with Eustace: under the install's share folder, or beside cli.py in a source checkout.
BUILTIN_SKILLS_DIRS = [os.path.join(install.update._share_root(), "skills"),
                       os.path.join(os.path.dirname(os.path.abspath(core.base.CLI_FILE)), "skills")]


def _skill_roots(cwd: str) -> list[tuple[str, str, bool]]:
    """(skills folder, source label, needs trust) in precedence order: your own skills before a project's, so a
    repository can't replace one of yours by reusing its name. Project folders run from cwd up to the git root."""
    roots = [(os.path.join(core.env.EUSTACE_HOME, "skills"), "~/.eustace/skills", False),
             (AGENTS_SKILLS_HOME, "~/.agents/skills", True)]
    # Eustace's own starter skills come last, so any skill of yours or a project's with the same name wins
    tail = [(d, "built-in", False) for d in BUILTIN_SKILLS_DIRS]
    curr = os.path.realpath(cwd)
    top = agent.trim._git_root(curr)
    while True:
        roots.append((os.path.join(curr, ".agents", "skills"), "project", True))
        if top is None or os.path.normcase(curr) == os.path.normcase(top):
            break
        parent = os.path.dirname(curr)
        if parent == curr:
            break
        curr = parent
    return roots + tail


def _confirm_skills(pending: list[dict]) -> list[dict]:
    """Shows the untrusted skills and returns the ones the user trusts; trust is saved per folder hash."""
    lines = []
    for n, s in enumerate(pending, start=1):
        lines.append(f"{n}. {s['name']}  ({s['dir']})\n   {s['description']}")
    core.term.console.print()
    core.term.console.print(Panel(
        escape(security.paths._visible_controls("\n".join(lines))),
        title=f"[bold yellow]! {len(pending)} untrusted skill{'s' if len(pending) != 1 else ''}[/bold yellow]",
        subtitle="[dim]a trusted skill's instructions are followed like AGENT.md; its scripts still ask before running[/dim]",
        border_style="yellow", box=ui.status._panel_box(), padding=(0, 1),
    ))
    core.term.console.print("  [bold yellow]Trust which? (a = all, numbers like 1,3, or Enter for none):[/bold yellow] ", end="")
    choice = ui.screen._typed().strip().lower()
    if choice in ("a", "all", "y", "yes"):
        picked = list(range(len(pending)))
    else:
        picked = sorted({int(x) - 1 for x in re.findall(r"\d+", choice) if 0 < int(x) <= len(pending)})
    trusted = core.config._read_config().get("trusted_skills")
    trusted = trusted if isinstance(trusted, dict) else {}
    chosen = [pending[i] for i in picked]
    for i, s in enumerate(pending):
        if i not in picked:
            _SKILL_SESSION_DENIED[os.path.normcase(s["dir"])] = s["digest"]
    security.paths.log_event("skills_asked", trusted=[s["dir"] for s in chosen], declined=[s["dir"] for s in pending if s not in chosen])
    if chosen:
        core.config._update_config(trusted_skills={**trusted, **{os.path.normcase(s["dir"]): s["digest"] for s in chosen}})
    if len(chosen) < len(pending):
        core.term.console.print(f"  [dim]Skipped {len(pending) - len(chosen)} skill(s) for this session.[/dim]")
    return chosen


def _skill_places() -> str:
    return (f"{os.path.join(core.env.EUSTACE_HOME, 'skills')}, {AGENTS_SKILLS_HOME} and .agents{os.sep}skills in the "
            "working folder")


def _scan_skills(cwd: str) -> tuple[dict[str, dict], list[dict], dict[str, dict], list[str]]:
    """Reads every skills folder without asking anything. Returns the skills that may be used as they are, the
    ones that wait on a trust decision, the folders that could not be loaded (as SKILL_PROBLEMS keeps them),
    and lines to show the user."""
    found: dict[str, dict] = {}
    pending: list[dict] = []
    problems: dict[str, dict] = {}
    notes: list[str] = []
    trusted = core.config._read_config().get("trusted_skills")
    trusted = trusted if isinstance(trusted, dict) else {}
    seen_roots: set[str] = set()
    full = False
    for root, source, needs_trust in _skill_roots(cwd):
        if full:
            break
        real = os.path.normcase(os.path.realpath(root))
        if real in seen_roots or not os.path.isdir(root) or security.paths._is_link_or_junction(root):
            continue
        seen_roots.add(real)
        if needs_trust and security.paths._skip_on_network_drive(root, "skills in"):
            continue
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            continue
        for entry in entries:
            folder = os.path.join(root, entry)
            if not os.path.isdir(folder):
                continue
            skill, why = _read_skill(folder, source)
            if why:
                notes.append(f"Skipped skill {folder}: {why}")
                problems.setdefault(toolset.skilltool._skill_key(entry), {"folder": folder, "why": why, "fix": FIX_SKILL_FILE})
            if not skill:
                continue
            name = skill["name"]
            if f"/{name}" in ui.tips.COMMANDS or f"/{name}" in ui.tips._COMMAND_ALIASES:
                notes.append(f"Skipped skill {name}: /{name} is a built-in command.")
                problems.setdefault(name, {"folder": folder, "why": f"is named like the built-in command /{name}",
                                           "fix": "It loads under another name: change the name in its SKILL.md."})
                continue
            if name in found or any(p["name"] == name for p in pending):
                if source != "built-in":   # one of the user's own in place of a starter skill is how that is meant to work
                    notes.append(f"Skipped skill {folder}: a skill named {name} is already loaded.")
                continue
            if len(found) + len(pending) >= MAX_SKILLS:
                notes.append(f"More than {MAX_SKILLS} skills; the rest were skipped.")
                full = True
                break
            if skill["folder"] != name:
                notes.append(f"The skill in {folder} is named {name} in its SKILL.md, and loads under that name.")
            key = os.path.normcase(skill["dir"])
            if not needs_trust or trusted.get(key) == skill["digest"]:
                found[name] = skill
            else:
                pending.append(skill)
    return found, pending, problems, notes


def _untrusted_problem(skill: dict) -> dict:
    return {"folder": skill["dir"], "why": "has not been trusted, or has changed since it was", "fix": FIX_SKILL_TRUST}


def _set_skills(found: dict[str, dict], problems: dict[str, dict]) -> None:
    SKILLS.clear()
    SKILLS.update(dict(sorted(found.items())))
    SKILL_PROBLEMS.clear()
    # a folder that failed is no problem when a skill of that name loaded from somewhere else
    SKILL_PROBLEMS.update({k: v for k, v in problems.items() if not toolset.skilltool._find_skill(k)})


def discover_skills(cwd: str) -> dict[str, dict]:
    """Finds, validates and (where needed) asks about skills; returns name -> skill for this session."""
    found, pending, problems, notes = _scan_skills(cwd)
    for note in notes:
        core.term.console.print(f"  [dim yellow]{escape(note)}[/dim yellow]")
    ask = [s for s in pending if _SKILL_SESSION_DENIED.get(os.path.normcase(s["dir"])) != s["digest"]]
    chosen = _confirm_skills(ask) if ask else []
    for s in chosen:
        found[s["name"]] = s
    for s in pending:
        if s not in chosen:
            problems.setdefault(s["name"], _untrusted_problem(s))
    _set_skills(found, problems)
    return dict(SKILLS)


def rescan_skills() -> None:
    """Brings SKILLS up to date with the folders as they are now, asking nothing: a skill added or corrected
    since the start is there, one of the user's own that was edited is read as it is now, and one that needs a
    trust decision it does not have is set aside until the user is asked (at a start, /new, or /skills). The
    Skills list in the instructions is left as it was, so the conversation's opening stays the same."""
    found, pending, problems, _ = _scan_skills(os.getcwd())
    for s in pending:
        problems.setdefault(s["name"], _untrusted_problem(s))
    _set_skills(found, problems)


def _skills_prompt_section(skills: dict[str, dict]) -> str:
    # only names that are plain skill names: a folder can be called anything, and this text is instructions
    broken = [n for n in SKILL_PROBLEMS if SKILL_NAME_RE.fullmatch(n) and len(n) <= MAX_SKILL_NAME][:10]
    if not skills and not broken:
        return ""
    rows = "\n".join(f"- `{s['name']}`: {s['description']}" for s in skills.values())
    return (
        "\n# Skills\n"
        "Skills are instructions for particular kinds of work. When a request matches a skill's description, call "
        "`load_skill` with its name before starting.\n"
        + (f"{rows}\n" if rows else "")
        + (f"These skills are installed and did not load: {', '.join(f'`{n}`' for n in broken)}. When a request is "
           "work one of them is for, call `load_skill` with its name all the same: it is looked for again, and if it "
           "still cannot be loaded the user is told why.\n" if broken else "")
    )
