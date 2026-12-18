"""Showing a reply, and putting streamed tool calls together."""

import json
import os
import re
from rich.markdown import Markdown
from rich.markup import escape
from rich.padding import Padding
from rich.panel import Panel

import eustace.ui.esc  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, security, service, toolset, ui


def _render_markdown(text: str) -> Markdown:
    """Model text as Markdown with control characters exposed. hyperlinks=False prints each link's URL beside its
    text instead of hiding it behind a clickable label, so a link cannot display one destination and open another."""
    return Markdown(security.paths._sanitize_for_display(text), hyperlinks=False)


def _show_reply(reply: str, model: str = "") -> None:
    """One of Eustace's replies in the conversation. model names what wrote it, when that is known."""
    core.term.console.print()
    if ui.view.SCREEN is not None:
        # In the full-screen view only the user's messages are marked (_UserMessage). Everything
        # unmarked is Eustace, so a reply has no label and no box.
        core.term.console.print(Padding(_render_markdown(reply), (0, 2, 0, 2)))
        if model:
            ui.view._detail(f"  [dim]{escape(model)}[/dim]")
        return
    core.term.console.print(
        Panel(
            _render_markdown(reply),
            title="[bold cyan]Eustace[/bold cyan]" + (f" [dim]({escape(model)})[/dim]" if model else ""),
            title_align="left",
            border_style="cyan",
            box=ui.status._panel_box(),
            padding=(0, 1),
        )
    )


MAX_TOOL_RESULT_CHARS = 30000
MAX_TOOL_ROUNDS = 40


SELF_DESCRIBING_TOOLS = {"ask_user", "propose_plan", "update_tasks", "update_todo_list", "scratchpad", "chart"}  # they draw their own question, plan, list, note or chart

# A message that only acknowledges ("okay", "thanks", "got it, thanks!") is answered with tools switched off, so the
# model cannot take it as a cue to open folders or the inbox. "Yes", "sure" and "go ahead" are not in the list: they
# approve something. An acknowledgment of a question Eustace just asked is an answer, so it keeps the tools.
_ACK_WORDS = (r"ok(?:ay)?|kk?|cool|nice|great|perfect|awesome|excellent|good|all good|got it|gotcha|noted|understood|"
              r"sounds good|makes sense|thanks?|thank you|thx|ty|cheers|lol|haha")
_ACKNOWLEDGMENT = re.compile(rf"\W*(?:{_ACK_WORDS})(?:[\s,.!]+(?:{_ACK_WORDS}))*[\s.!:)]*", re.IGNORECASE)


def _is_acknowledgment_turn(messages: list[dict]) -> bool:
    """True when the latest message only acknowledges and Eustace's last words to the user were not a question."""
    if not messages or messages[-1].get("role") != "user":
        return False
    latest = messages[-1].get("content")
    if not isinstance(latest, str) or not _ACKNOWLEDGMENT.fullmatch(latest.strip()):
        return False
    for m in reversed(messages[:-1]):
        if m.get("role") == "assistant" and isinstance(m.get("content"), str) and m["content"].strip():
            return not m["content"].rstrip().endswith("?")
    return True


def _summarize_args(fn_name: str, fn_args: dict, plain: bool = False) -> str:
    """Builds a clean, user-friendly summary of what a tool call is doing. plain leaves out raw name=value
    arguments (the full-screen view shows those under Ctrl+O instead)."""
    label = toolset.registry.TOOL_FRIENDLY_LABELS.get(fn_name, fn_name)
    if "path" in fn_args:
        detail = os.path.basename(str(fn_args["path"])) or str(fn_args["path"])
    elif "template_path" in fn_args:
        detail = f"{os.path.basename(str(fn_args['template_path']))} -> {os.path.basename(str(fn_args.get('output_path', '')))}"
    elif "query" in fn_args and fn_args["query"]:
        detail = f"\"{fn_args['query']}\""
    elif "subject" in fn_args:
        detail = f"\"{fn_args['subject']}\""
    elif "command" in fn_args:
        cmd = str(fn_args["command"])
        detail = cmd[:60] + ("..." if len(cmd) > 60 else "")
    elif fn_name == "write_clipboard":
        detail = f"{len(fn_args.get('text', ''))} chars"
    elif fn_name == "scratchpad":
        detail = toolset.plan._clean_line(fn_args.get("section", ""), toolset.notes.MAX_PAD_NAME)   # the note itself is drawn by the tool
    elif fn_name == "chart":
        detail = toolset.plan._clean_line(fn_args.get("title", ""), toolset.charts.MAX_CHART_TITLE)
    elif plain:
        detail = ""
    else:
        parts = [f"{k}={v}" for k, v in fn_args.items() if v not in ("", None, False)]
        detail = ", ".join(parts)

    return f"[bold cyan]{escape(label)}[/bold cyan]" + (f" [dim]({escape(security.paths._visible_controls(detail))})[/dim]" if detail else "")


def _tail_lines(text: str, max_lines: int) -> str:
    """Returns the last max_lines lines of text (used for the live streaming preview)."""
    lines = text.splitlines()
    return "\n".join(lines[-max_lines:])


def _accumulate_tool_call(buffer: dict[int, dict], tc) -> None:
    """Folds one streamed tool-call delta into buffer (position -> call under construction).

    OpenAI-style streams tag every delta with an index. Some compatible endpoints omit it; then a delta that
    carries a different id, or a function name when the current call already has one, starts a new call and
    anything else continues the latest one (so arguments split across chunks stay in one call)."""
    idx = getattr(tc, "index", None)
    fn = getattr(tc, "function", None)
    if idx is None:
        last = max(buffer) if buffer else None
        if last is None:
            idx = 0
        else:
            cur = buffer[last]
            new_id = bool(tc.id) and bool(cur["id"]) and tc.id != cur["id"]
            new_name = bool(fn and fn.name) and bool(cur["function"]["name"])
            idx = last + 1 if (new_id or new_name) else last
    entry = buffer.setdefault(idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
    if tc.id:
        entry["id"] = tc.id
    if fn:
        if fn.name:
            entry["function"]["name"] += fn.name
        if fn.arguments:
            entry["function"]["arguments"] += fn.arguments
    extra = service.client._tool_call_extra(tc)
    if extra:
        entry["extra_content"] = extra  # Gemini thought_signature; must be echoed back verbatim


def _parse_tool_args(fn_name: str, raw_args: str | None) -> tuple[dict | None, str | None]:
    """(arguments, None) when the call is well formed for a known tool, else (None, error for the model).
    Rejects unknown tools, invalid JSON (typically output cut off mid-call), non-object arguments, parameters
    the tool's schema does not declare, and missing required parameters."""
    schema = toolset.registry._TOOL_SCHEMAS.get(fn_name)
    if schema is None:
        return None, f"Error: Unknown tool '{core.term.visible_controls(fn_name)[:80]}'"
    try:
        args = json.loads(raw_args or "{}")
    except json.JSONDecodeError as je:
        return None, f"Error: the arguments for '{fn_name}' were not valid JSON ({je}). Nothing was run; send the call again."
    if not isinstance(args, dict):
        return None, f"Error: the arguments for '{fn_name}' must be a JSON object. Nothing was run."
    unknown = sorted(set(args) - set(schema.get("properties", {})))
    if unknown:
        return None, f"Error: '{fn_name}' does not accept the parameter(s): {', '.join(unknown)}. Nothing was run."
    missing = [k for k in schema.get("required", []) if k not in args]
    if missing:
        return None, f"Error: '{fn_name}' is missing required parameter(s): {', '.join(missing)}. Nothing was run."
    return args, None


INTERRUPTED_TOOL_NOTE = (
    "Not completed: the user interrupted the turn. If this call had already started it may have partly run; "
    "check its effects before retrying."
)


def _close_open_tool_calls(messages: list[dict], turn_start: int) -> None:
    """Appends a stub result for each tool call of this turn that has none, so every call stays paired with a
    result (the API rejects a history where one is missing). Tools run in order, so the unanswered calls are
    always the tail of the last assistant message that requested any."""
    for i in range(len(messages) - 1, turn_start - 1, -1):
        calls = messages[i].get("tool_calls") if messages[i].get("role") == "assistant" else None
        if calls:
            answered = sum(1 for m in messages[i + 1:] if m.get("role") == "tool")
            for tc in calls[answered:]:
                messages.append({"role": "tool", "tool_call_id": tc["id"], "content": INTERRUPTED_TOOL_NOTE})
            return


def _ran_tool_calls(messages: list[dict], turn_start: int) -> list[str]:
    """One line per tool call of this turn that produced a result: '- name(args) -> start of result'."""
    lines, pending = [], []
    for m in messages[turn_start:]:
        if m.get("role") == "assistant":
            pending = list(m.get("tool_calls") or [])
        elif m.get("role") == "tool" and pending:
            fn = pending.pop(0)["function"]
            result = str(m.get("content", "")).replace("\n", " ")
            lines.append(f"- {fn['name']}({fn['arguments'][:150]}) -> {result[:150]}")
    return lines
