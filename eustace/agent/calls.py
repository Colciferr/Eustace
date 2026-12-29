"""Showing a reply, and putting streamed tool calls together."""

import json
import math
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
    if fn_name == "search_files" and fn_args.get("query"):   # what is looked for says more than where ("." for the working folder)
        detail = f"\"{fn_args['query']}\""
    elif "path" in fn_args:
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


# --- Arguments of the wrong kind. A tool's schema says what each parameter is (text, a whole number, a list of
# objects...), and nothing made a model keep to it: a line number sent as "5", a path sent as a list or true sent
# as "true" reached the tool's code and failed there, with whatever message that code happened to raise. _fit
# reads a value against its schema. What can only mean one thing is put right ("5" for a whole number, "true"
# for true or false, a list sent as JSON text, null for a parameter that may be left out); anything else is said
# to the model in words, with the parameter's name, and nothing runs. Three things are left as they are on
# purpose: fields a schema does not name, numbers and true/false inside lists and objects where text is named
# (the cells of a table hold them), and the parameters in toolset.registry.OWN_SHAPES.
_KIND_WORDS = {"string": "text", "integer": "a whole number", "number": "a number", "boolean": "true or false",
               "array": "a list", "object": "an object"}
_WHOLE_NUMBER = re.compile(r"[-+]?\d{1,18}(\.0{1,6})?", re.ASCII)
_NUMBER = re.compile(r"[-+]?(\d{1,18}(\.\d{0,18})?|\.\d{1,18})([eE][-+]?\d{1,3})?", re.ASCII)
MAX_ARG_PROBLEMS = 5   # how many are said to the model in one answer
_LEFT_OUT = object()   # a null where the parameter or field may be left out: it is left out


def _described(value) -> str:
    """A value in a few words, for telling the model what it sent."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return f"the number {value}"
    if isinstance(value, str):
        return "the text " + json.dumps(core.term.visible_controls(value[:40]) + ("..." if len(value) > 40 else ""), ensure_ascii=False)
    return "a list" if isinstance(value, list) else "an object"


def _from_json_text(value, kind: type):
    """A list or an object that was sent as JSON text (a model sometimes quotes the whole thing), else the value."""
    if isinstance(value, str) and value.lstrip()[:1] == ("[" if kind is list else "{"):
        try:
            parsed = json.loads(value)
        except (ValueError, RecursionError):   # not JSON after all, or nested too deeply to read
            return value
        return parsed if isinstance(parsed, kind) else value
    return value


def _fit(value, schema, where: str, path: str, problems: list[str], direct: bool = False):
    """The value as the tool should get it. What is wrong with it goes on `problems`, in words. `where` names it
    for the model (slides[2].title), `path` for OWN_SHAPES (write_pptx.slides.title). direct: a parameter of
    the tool itself, not something inside one."""
    kind = schema.get("type") if isinstance(schema, dict) else None
    if path in toolset.registry.OWN_SHAPES or not isinstance(kind, str) or kind not in _KIND_WORDS:
        return value

    def wrong():
        problems.append(f"{where} must be {_KIND_WORDS[kind]}, not {_described(value)}")
        return value

    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "string":
        choices = schema.get("enum")
        if isinstance(choices, list) and choices:
            if value in choices and isinstance(value, str):
                return value
            close = [c for c in choices if isinstance(value, str) and isinstance(c, str) and c.casefold() == value.strip().casefold()]
            if len(close) == 1:
                return close[0]
            problems.append(f"{where} must be one of {', '.join(map(str, choices))}, not {_described(value)}")
            return value
        if isinstance(value, str):
            return value
        if isinstance(value, (list, dict)):
            return wrong()
        if not direct:
            return value   # a number, true/false or null among texts inside a list or an object: a cell's value
        return str(value) if number and math.isfinite(value) else wrong()
    if kind == "integer":
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        if isinstance(value, float) and value.is_integer() and abs(value) < 1e18:
            return int(value)
        if isinstance(value, str) and _WHOLE_NUMBER.fullmatch(value.strip()):
            return int(value.strip().partition(".")[0])
        return wrong()
    if kind == "number":
        if number and math.isfinite(value):
            return value
        if isinstance(value, str) and _NUMBER.fullmatch(value.strip()):
            got = float(value)
            return int(got) if _WHOLE_NUMBER.fullmatch(value.strip()) else got if math.isfinite(got) else wrong()
        return wrong()
    if kind == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().casefold() in ("true", "false"):
            return value.strip().casefold() == "true"
        return wrong()
    if kind == "array":
        items = _from_json_text(value, list)
        if not isinstance(items, list):
            return wrong()
        each = schema.get("items")
        if not isinstance(each, dict):
            return items
        out = []
        for n, item in enumerate(items):
            if len(problems) > MAX_ARG_PROBLEMS:   # more than will be said; a list can hold thousands
                out.extend(items[n:])
                break
            out.append(_fit(item, each, f"{where}[{n}]", path, problems))
        return out
    fields = _from_json_text(value, dict)
    if not isinstance(fields, dict):
        return wrong()
    return _fit_fields(fields, schema, where + ".", path + ".", problems)


def _fit_fields(fields: dict, schema: dict, where: str, path: str, problems: list[str], direct: bool = False) -> dict:
    """An object's fields against the ones its schema names; the others pass as they are."""
    named = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    required = schema.get("required") if isinstance(schema.get("required"), list) else []
    out = {}
    for name, value in fields.items():
        if name not in named:
            out[name] = value
        elif value is None and name not in required and path + name not in toolset.registry.OWN_SHAPES:
            continue   # null for something that may be left out
        else:
            out[name] = _fit(value, named[name], where + name, path + name, problems, direct)
    if not direct:   # the tool's own parameters were looked for by _parse_tool_args, which has its own words for it
        problems.extend(f"{where[:-1]} is missing {name}" for name in required if name not in fields)
    return out


def _parse_tool_args(fn_name: str, raw_args: str | None) -> tuple[dict | None, str | None]:
    """(arguments, None) when the call is well formed for a known tool, else (None, error for the model).
    Rejects unknown tools, invalid JSON (typically output cut off mid-call), non-object arguments, parameters
    the tool's schema does not declare, missing required parameters, and values of the wrong kind (see _fit).
    The arguments returned are the ones to run and to show: a value _fit put right is the right one."""
    schema = toolset.registry._TOOL_SCHEMAS.get(fn_name)
    if schema is None:
        return None, f"Error: Unknown tool '{core.term.visible_controls(fn_name)[:80]}'"
    try:
        args = json.loads(raw_args or "{}")
    except json.JSONDecodeError as je:
        return None, f"Error: the arguments for '{fn_name}' were not valid JSON ({je}). Nothing was run; send the call again."
    except RecursionError:
        return None, f"Error: the arguments for '{fn_name}' are nested too deeply to read. Nothing was run."
    if not isinstance(args, dict):
        return None, f"Error: the arguments for '{fn_name}' must be a JSON object. Nothing was run."
    unknown = sorted(set(args) - set(schema.get("properties", {})))
    if unknown:
        return None, f"Error: '{fn_name}' does not accept the parameter(s): {', '.join(unknown)}. Nothing was run."
    missing = [k for k in schema.get("required", []) if k not in args]
    if missing:
        return None, f"Error: '{fn_name}' is missing required parameter(s): {', '.join(missing)}. Nothing was run."
    problems: list[str] = []
    args = _fit_fields(args, schema, "", fn_name + ".", problems, direct=True)
    if problems:
        more = "; and more" if len(problems) > MAX_ARG_PROBLEMS else ""
        return None, (f"Error: '{fn_name}' was sent arguments of the wrong kind: {'; '.join(problems[:MAX_ARG_PROBLEMS])}{more}. "
                      "Nothing was run; send the call again with these put right.")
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
