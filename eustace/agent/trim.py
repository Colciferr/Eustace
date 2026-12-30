"""Clearing old tool results from the conversation."""

import hashlib
import json
import os
from rich.markup import escape
from rich.panel import Panel

import eustace.agent.cost  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, security, toolset, ui

# ---------------------------------------------------------------------
# Clearing old results. A tool result stays in the conversation and is sent again with every later request, so
# three PDFs read in the morning are paid for all day. When a request is finished, large results are taken out
# of the conversation and a one-line note is left in their place. What a tool can simply fetch again (a file, a
# search, the calendar) goes entirely; what it cannot (a command's output, the clipboard, a web search) keeps
# its start and end. The full text is kept beside the session in <session>.results.jsonl.
# ---------------------------------------------------------------------

CLEAR_RESULT_CHARS = 2000        # what a tool can fetch again: anything larger is cleared
CLEAR_ONCE_CHARS = 8000          # what it cannot fetch again (a pasted email, a command's output): only past this size,
CLEAR_KEEP_HEAD, CLEAR_KEEP_TAIL = 3000, 1000   # ... and then this much of its start and end stays
REFETCHABLE_TOOLS = {"read_file", "search_files", "list_directory", "list_inbox", "list_calendars", "get_calendar", "project_status"}
NEVER_CLEARED_TOOLS = {"load_skill"}   # a skill's instructions are followed for the rest of the conversation
# Tools whose call carries text that is afterwards in a file the model can read. A drafted email is not one of
# them: Eustace cannot read a draft back, so its text has to stay in the conversation to be revised.
WRITES_A_FILE_TOOLS = {"write_file", "edit_file", "write_docx", "edit_docx", "fill_docx_template", "update_excel", "insert_tracker_row",
                       "update_tracker_row", "update_project", "write_pptx", "edit_pptx"}
CLEARED_MARK = "cleared after request"


def _results_path() -> str:
    return os.path.join(agent.sessions.SESSIONS_DIR, f"{agent.sessions.AUTOSAVE_NAME}.results.jsonl")


def _call_label(name: str, raw_args: str) -> str:
    """A tool call in a few words, for the note left where its result was: read_file(regs\\a.pdf, pages=1-4)."""
    try:
        args = json.loads(raw_args or "{}")
    except ValueError:
        args = {}
    parts = []
    for key, value in (args.items() if isinstance(args, dict) else ()):
        if isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value).strip():
            shown = toolset.plan._clean_line(str(value), 80)
            parts.append(shown if key in ("path", "query", "command") else f"{key}={shown}")
    return f"{name}({', '.join(parts)})"[:240]


def _clear_long_strings(value, turn: int):
    """value with every string over CLEAR_RESULT_CHARS replaced by a note; (new value, whether anything changed)."""
    if isinstance(value, str):
        if len(value) > CLEAR_RESULT_CHARS and CLEARED_MARK not in value[:200]:
            return f"[{len(value):,} characters, {CLEARED_MARK} {turn} to save space]", True
        return value, False
    if isinstance(value, list):
        done = [_clear_long_strings(v, turn) for v in value]
        return [v for v, _ in done], any(c for _, c in done)
    if isinstance(value, dict):
        done = {k: _clear_long_strings(v, turn) for k, v in value.items()}
        return {k: v for k, (v, _) in done.items()}, any(c for _, c in done.values())
    return value, False


def clear_old_results(messages: list[dict], turn: int) -> int:
    """Shrinks every large tool result (and the text of a call that wrote a file) in the conversation, in place. Returns the characters taken out. Safe to run again: what it leaves
    behind is under the size it looks for."""
    if core.config._read_config().get("keep_tool_results") is True:
        return 0
    calls: dict[str, tuple[str, str]] = {}
    saved, kept = 0, []
    for m in messages:
        if m.get("role") == "assistant":
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                calls[tc.get("id", "")] = (fn.get("name", ""), fn.get("arguments", ""))
                # The text a call wrote is on disk now. A call that carries a provider's signature is left as it
                # is: the signature may be checked against the arguments.
                if (tc.get("extra_content") or fn.get("name") not in WRITES_A_FILE_TOOLS
                        or len(fn.get("arguments") or "") <= CLEAR_RESULT_CHARS):
                    continue
                try:
                    args, changed = _clear_long_strings(json.loads(fn["arguments"]), turn)
                except ValueError:
                    continue
                if changed:
                    shorter = json.dumps(args, ensure_ascii=False)
                    saved += len(fn["arguments"]) - len(shorter)
                    fn["arguments"] = shorter
        elif m.get("role") == "tool":
            content = m.get("content")
            name, raw_args = calls.get(m.get("tool_call_id", ""), ("", ""))
            limit = CLEAR_RESULT_CHARS if name in REFETCHABLE_TOOLS else CLEAR_ONCE_CHARS
            if not isinstance(content, str) or len(content) <= limit or name in NEVER_CLEARED_TOOLS:
                continue
            label = _call_label(name or "tool", raw_args)
            if name in REFETCHABLE_TOOLS:
                m["content"] = (f"[{label}: {len(content):,} characters, {CLEARED_MARK} {turn} to save space. "
                                "Call it again if you need what it said.]")
            else:
                gone = len(content) - CLEAR_KEEP_HEAD - CLEAR_KEEP_TAIL
                m["content"] = (content[:CLEAR_KEEP_HEAD] + f"\n... [{gone:,} characters here, {CLEARED_MARK} {turn} to save space] ...\n"
                                + content[-CLEAR_KEEP_TAIL:])
            saved += len(content) - len(m["content"])
            kept.append({"request": turn, "tool": name, "arguments": raw_args[:2000], "result": content})
    if kept:
        try:
            os.makedirs(agent.sessions.SESSIONS_DIR, exist_ok=True)
            with open(_results_path(), "a", encoding="utf-8") as f:
                for entry in kept:
                    f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass   # the conversation is still made smaller; the full text can be fetched again
    return saved


DEFAULT_COMPACT_TOKENS = 100_000


def get_compact_threshold(model: str | None = None) -> int:
    """Conversation size (tokens) past which it is summarized before the next request. config.json
    "auto_compact_tokens": a number for every model, or {"<model id>": n, "default": n}. 0 turns it off."""
    value = core.config._read_config().get("auto_compact_tokens", DEFAULT_COMPACT_TOKENS)
    if isinstance(value, dict):
        value = value.get(model or core.models.MODEL, value.get("default", DEFAULT_COMPACT_TOKENS))
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return DEFAULT_COMPACT_TOKENS
    return int(value)


def build_system_prompt() -> str:
    """Loads global system_prompt.md from ~/.eustace/ and optional local AGENT.md."""
    cwd = os.getcwd()
    base_prompt = agent.prompt._load_persona()

    if core.env.DEV_MODE:
        data_policy = (
            "- Data Handling Policy (DEV MODE): This session uses the PUBLIC Google Gemini API, not GenAI.mil. It exists "
            "only for functional testing of the tool. Never read, process, or generate CUI, PII, PHI, or any real "
            "operational data; work only with synthetic test files and text.\n"
        )
        heading = "Runtime Environment & Security Boundary (DEV MODE - public Gemini API)"
    else:
        data_policy = (
            "- Data Handling Policy (IL5): GenAI.mil is authorized to process Controlled Unclassified Information (CUI) "
            "and Personally Identifiable Information (PII) consistent with DoW IL5 security protocols. Do not add "
            "`(CUI)` or any other handling mark to what you write unless the user asks for one. You are strictly PROHIBITED from processing, "
            "extracting, or generating Protected Health Information (PHI / medical records) or local credential/secret files.\n"
        )
        heading = "Runtime Environment & Security Boundary (IL5 / DoW)"
    env_context = (
        f"\n\n# {heading}\n"
        f"- Current Working Directory: `{cwd}`. Only the user changes it, by typing /cd <folder>; a cd or "
        "Set-Location in a command lasts for that command only.\n"
        f"{data_policy}"
        f"{toolset.plan.TOOL_USE_GUIDANCE}"
        f"{toolset.plan.PLAN_GUIDANCE}"
        f"{toolset.todo.TODO_GUIDANCE}"
        f"{toolset.plan.ECONOMY_GUIDANCE}"
    )
    env_context += agent.projects.start_section()       # a greeting is answered by asking what to work on; a first project is offered when there is none
    env_context += agent.projects.prompt_section(cwd)   # the project this folder is in, where it stands, and what is remembered of it
    env_context += agent.memory.personal_section()      # the user's own notes

    # Instruction files (AGENTS.md and AGENT.md): the ones in ~/.eustace load silently (it is the protected
    # home). A project's, from cwd up to the enclosing git root, load only after an explicit, displayed trust
    # decision that is pinned to the file's hash, so a swapped or appended file prompts again.
    own = [os.path.join(core.env.EUSTACE_HOME, name) for name in security.permissions.AGENT_MD_NAMES]
    for p, trusted in [(p, True) for p in own if os.path.isfile(p)] + [(p, False) for p in _agent_md_candidates(cwd)]:
        text = _load_agent_md(p, trusted)
        if text:
            env_context += f"\n# Office / Project Instructions ({p})\n{text}\n"
            core.term.console.print(f"  [dim]Loaded instructions: {escape(p)}[/dim]")

    agent.skills.discover_skills(cwd)
    if agent.skills.SKILLS:
        loaded = f"  [dim]Loaded {len(agent.skills.SKILLS)} skill{'s' if len(agent.skills.SKILLS) != 1 else ''}: {escape(', '.join(agent.skills.SKILLS))}[/dim]"
        ui.view._detail(loaded) if ui.view.SCREEN is not None else core.term.console.print(loaded)  # the start screen lists them itself
    env_context += agent.skills._skills_prompt_section(agent.skills.SKILLS)

    return base_prompt + env_context


MAX_AGENT_MD_BYTES = 16 * 1024
_AGENT_MD_SESSION_DENIED: dict[str, str] = {}  # realpath -> sha256 declined for this process


def _git_root(start: str) -> str | None:
    probe = start
    while True:
        if os.path.isdir(os.path.join(probe, ".git")) or os.path.isfile(os.path.join(probe, ".git")):
            return probe
        parent = os.path.dirname(probe)
        if parent == probe:
            return None
        probe = parent


def _agent_md_candidates(cwd: str) -> list[str]:
    """The instruction files (AGENT_MD_NAMES) in cwd and its ancestors up to the enclosing git root, broadest
    folder first; never up to a drive or share root."""
    curr = os.path.realpath(cwd)
    root = _git_root(curr)
    chain = []
    while True:
        for name in reversed(security.permissions.AGENT_MD_NAMES):   # the chain is turned around at the end
            candidate = os.path.join(curr, name)
            if os.path.isfile(candidate) and not security.paths._is_link_or_junction(candidate):
                chain.append(candidate)
        if root is None or os.path.normcase(curr) == os.path.normcase(root):
            break
        parent = os.path.dirname(curr)
        if parent == curr:
            break
        curr = parent
    return list(reversed(chain))


def _load_agent_md(path: str, trusted: bool) -> str | None:
    """Reads an instruction file once (bounded) and returns its text. One that is not trusted for where it is
    (trusted: it is in Eustace's own folder) is returned only if the user trusts these exact bytes."""
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_AGENT_MD_BYTES + 1)
    except OSError:
        return None
    if len(raw) > MAX_AGENT_MD_BYTES:
        core.term.console.print(f"[bold yellow]Skipped oversized instruction file (> {MAX_AGENT_MD_BYTES // 1024} KiB): {escape(path)}[/bold yellow]")
        return None
    digest = hashlib.sha256(raw).hexdigest()
    text = raw.decode("utf-8", errors="replace").strip()
    if not text or trusted:
        return text or None
    if security.paths._skip_on_network_drive(path, "instruction file"):
        return None
    key = os.path.normcase(os.path.realpath(path))

    pinned = core.config._read_config().get("trusted_agent_md")
    if not isinstance(pinned, dict):
        pinned = {}
    if pinned.get(key) == digest:
        return text
    if _AGENT_MD_SESSION_DENIED.get(key) == digest:
        return None

    preview_lines = text.splitlines()[:40]
    preview = security.paths._visible_controls("\n".join(preview_lines))
    if len(text.splitlines()) > 40:
        preview += f"\n... ({len(text.splitlines()) - 40} more lines)"
    core.term.console.print()
    core.term.console.print(
        Panel(
            escape(preview),
            title=f"[bold yellow]! Untrusted instruction file: {escape(path)}[/bold yellow]",
            subtitle=f"[dim]{len(raw)} bytes | sha256 {digest[:16]}... | will be loaded as system instructions[/dim]",
            border_style="yellow",
            box=ui.status._panel_box(),
            padding=(0, 1),
        )
    )
    core.term.console.print("  [bold yellow]Trust this file and load it as instructions? (y/N):[/bold yellow] ", end="")
    choice = ui.view._typed().strip().lower()
    if choice in ("y", "yes"):
        core.config._update_config(trusted_agent_md={**pinned, key: digest})
        security.paths.log_event("instructions_trusted", path=path, sha256=digest)
        return text
    _AGENT_MD_SESSION_DENIED[key] = digest
    security.paths.log_event("instructions_declined", path=path, sha256=digest)
    core.term.console.print(f"  [dim]Skipped {escape(path)} for this session.[/dim]")
    return None
