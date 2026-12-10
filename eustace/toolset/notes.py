"""Eustace's notes: the scratchpad in the side panel."""

import json
import re
from rich.cells import cell_len
from rich.markup import escape
from rich.panel import Panel
from rich.text import Text

import eustace.toolset.plan  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, security, toolset, ui

# =====================================================================
# EUSTACE'S NOTES: a scratchpad in the side panel, written by the model for the user to read along: what it is
# assuming, what it has found, what it still has to ask. A wrong assumption is then caught before work is built
# on it, and what was found does not have to be read again after a summary. Like the checklist and the tool
# groups it is worked out from the conversation (pad_from_messages), so /resume, /undo and /fork come out right
# with nothing kept on the side: the tool's own calls write it, and a message's "pad" mark replaces it (the
# summary of a compacted conversation carries the notes that way, and /scratchpad clear leaves an empty one).
# =====================================================================

MAX_PAD_SECTIONS = 6
MAX_PAD_LINES = 10
MAX_PAD_CHARS = 400                # one section's text
MAX_PAD_NAME = 24
PAD_UPDATED = "Scratchpad updated"
_PAD: dict[str, str] = {}          # the notes on screen: {section name: its text}, in the order they were first written
_PAD_VIEW = {"hidden": False, "config": None}   # /scratchpad hide, as config.json last said it ("config": which file)


def _pad_apply(pad: dict[str, str], section, content) -> tuple[str, str]:
    """Writes one section into pad, or takes it out when content is empty. Returns what the tool answers and the
    section's name; only an answer that starts with PAD_UPDATED changed anything. Used for a call as it is made
    and again when a saved conversation is read, so both end with the same notes."""
    name = toolset.plan._clean_line(section if isinstance(section, str) else "", MAX_PAD_NAME)
    if not name:
        return "Error: the section needs a name, such as Assumptions or Findings.", ""
    rows = [security.paths._visible_controls(row.expandtabs(4)).rstrip()
            for row in str(content if content is not None else "").replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    rows = [row for n, row in enumerate(rows) if row or (n and rows[n - 1])]   # one blank row at most between two others
    while rows and not rows[-1]:
        rows.pop()
    held = next((key for key in pad if key.lower() == name.lower()), None)
    if not rows:
        if held is None:
            return f"Nothing was changed: the scratchpad has no section named {name}.", name
        del pad[held]
        return f"{PAD_UPDATED}: {held} removed.", held
    if held is None and len(pad) >= MAX_PAD_SECTIONS:
        return (f"Error: the scratchpad holds {MAX_PAD_SECTIONS} sections ({', '.join(pad)}). Write into one of them, "
                "or remove one by sending it empty content."), name
    text = "\n".join(rows[:MAX_PAD_LINES])
    cut = len(rows) > MAX_PAD_LINES or len(text) > MAX_PAD_CHARS
    if len(text) > MAX_PAD_CHARS:
        text = text[:MAX_PAD_CHARS - 1].rstrip() + "…"
    if held is not None and held != name:   # the same section under a new spelling keeps its place
        items = [(name if key == held else key, value) for key, value in pad.items()]
        pad.clear()
        pad.update(items)
    pad[name] = text
    return f"{PAD_UPDATED}: {name}." + (
        f" It was cut to fit: a section holds {MAX_PAD_LINES} lines and {MAX_PAD_CHARS} characters." if cut else ""), name


def _clean_pad(raw, charts=None) -> dict[str, str]:
    """Notes read from a saved conversation, held to what the tools themselves would have let in. charts: what
    the sections that are charts are of ({section: the chart tool's arguments})."""
    pad: dict[str, str] = {}
    for name, text in raw.items() if isinstance(raw, dict) else []:
        spec = toolset.charts.chart_spec(**charts[name])[0] if isinstance(charts, dict) and toolset.charts._chart_arguments(charts.get(name)) else None
        if spec is not None and spec["title"] and len(pad) < MAX_PAD_SECTIONS:
            toolset.charts._chart_into_pad(pad, spec)
        elif isinstance(text, str):
            _pad_apply(pad, name, text)
    return pad


def pad_marks(pad: dict[str, str]) -> dict:
    """The notes as a message's mark holds them: every section's text, and for a chart what it is of."""
    charts = {name: toolset.charts._chart_call(text.spec) for name, text in pad.items() if isinstance(text, toolset.charts.ChartNote)}
    return {"pad": {name: str(text) for name, text in pad.items()}, **({"charts": charts} if charts else {})}


def pad_from_messages(messages: list[dict]) -> dict[str, str]:
    """The notes a conversation ends with: each scratchpad call that was carried out, in order, and each message's
    "pad" mark, which replaces what was written before it."""
    answered = {m.get("tool_call_id", ""): ui.commands._message_text(m) for m in messages if m.get("role") == "tool"}
    pad: dict[str, str] = {}
    for m in messages:
        for tc in (m.get("tool_calls") or []) if m.get("role") == "assistant" else []:
            fn = (tc.get("function") if isinstance(tc, dict) else None) or {}
            wrote = answered.get(tc.get("id", ""), "").startswith({"scratchpad": PAD_UPDATED, "chart": toolset.charts.CHART_IN_PANEL}.get(fn.get("name"), "\0"))
            if not wrote:
                continue
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except (TypeError, ValueError):
                continue
            if fn["name"] == "chart":
                spec = toolset.charts.chart_spec(**args)[0] if toolset.charts._chart_arguments(args) else None
                if spec is not None:
                    toolset.charts._chart_into_pad(pad, spec)
            elif isinstance(args, dict):
                _pad_apply(pad, args.get("section"), args.get("content"))
        mark = m.get(agent.cost.MARK)
        if isinstance(mark, dict) and isinstance(mark.get("pad"), dict):
            pad = _clean_pad(mark["pad"], mark.get("charts"))
    return pad


def set_pad(pad: dict[str, str]) -> None:
    _PAD.clear()
    _PAD.update(pad)


def pad_text(pad: dict[str, str]) -> str:
    """The notes as plain text, for the summary of a compacted conversation."""
    return "\n".join(f"[{name}]\n{text}" for name, text in pad.items())


def pad_hidden() -> bool:
    """Whether the user has the notes folded away (/scratchpad hide). The panel asks on every repaint, so the
    settings file is read once, and again only when another one is in use."""
    if _PAD_VIEW["config"] != core.env.CONFIG_PATH:
        _PAD_VIEW.update(hidden=core.config._read_config().get("scratchpad_hidden") is True, config=core.env.CONFIG_PATH)
    return _PAD_VIEW["hidden"]


_PAD_LEAD = re.compile(r" *(?:(?:[-*•·]|\d{1,2}[.)]) +)?")   # a row's indent, with the bullet or number that opens it


def _pad_rows(text: str, width: int) -> list[str]:
    """A section's text in rows no wider than width cells. A row that fits is left as it was written, so a small
    table or chart keeps its columns; a longer one wraps at its spaces, the rows after the first under its own
    indent (and past its bullet or number), and a word longer than a row is cut across rows."""
    out: list[str] = []
    for row in text.split("\n"):
        if cell_len(row) <= width:
            out.append(row)
            continue
        lead = _PAD_LEAD.match(row).group()
        if len(lead) > width // 2:   # an indent too deep to wrap under
            lead = ""
        indent, start = lead, len(out)
        room, current = width - len(lead), ""
        for word in row[len(lead):].split():
            if current and cell_len(current) + 1 + cell_len(word) <= room:
                current += " " + word
                continue
            if current:
                out.append(indent + current)
                indent = " " * len(lead)
            while cell_len(word) > room:
                head = ""
                for ch in word:
                    if cell_len(head + ch) > room:
                        break
                    head += ch
                head = head or word[0]   # a character wider than the row still moves on
                out.append(indent + head)
                indent = " " * len(lead)
                word = word[len(head):]
            current = word
        if current or len(out) == start:
            out.append(indent + current)
    return out


def _pad_panel(pad: dict[str, str], title: str) -> Panel:
    body = Text()
    for n, (name, text) in enumerate(pad.items()):
        chart = isinstance(text, toolset.charts.ChartNote)
        body.append(("\n\n" if n else "") + (text.spec["title"] if chart else name) + "\n", style="cyan")
        body.append_text(toolset.charts._chart_styled(toolset.charts.chart_rows(text.spec, toolset.charts.CHART_PANEL_WIDTH, toolset.charts._chart_fine(), False)[0]) if chart else Text(text))
    return Panel(body, title=f"[cyan]{escape(title)}[/cyan]", title_align="left", border_style="dim cyan",
                 box=ui.status._panel_box(), padding=(0, 1))


@toolset.registry.tool(
    "Writing notes",
    section="The section's name, a word or two: Assumptions, Findings, Open questions, Key facts.",
    content="The section's whole text: short lines, or a small table or text chart. Empty removes the section.",
)
def scratchpad(section: str, content: str = "") -> str:
    """Write a section of your notes in the side panel, where the user reads along while you work: what you are
    assuming, what you have found so far, questions to ask at the end, the numbers, dates and names you are relying
    on. A wrong assumption gets caught there before you build on it. Writing a section again replaces it. The notes
    stay when the conversation is summarized, so put there what you would otherwise have to read again. Update them
    at a milestone (a document read, a decision made), in the same reply as your other tool calls: not after every
    step, and not as a step of its own. At most 6 sections of 10 lines; the panel is 30 characters wide, so keep
    the rows of a table or chart within that. Needs no approval."""
    said, name = _pad_apply(_PAD, section, content)
    if not said.startswith(PAD_UPDATED):
        return said
    if name not in _PAD:
        core.term.console.print(f"  [dim green]✓ Notes: {escape(name)} removed[/dim green]")
    elif pad_hidden() or (ui.screen.SCREEN is not None and ui.screen.SCREEN.side_shown()):
        core.term.console.print(f"  [dim green]✓ Noted: {escape(name)}[/dim green]")   # the side panel has the text, or the user folded it away
    else:
        core.term.console.print(_pad_panel({name: _PAD[name]}, "Eustace's notes"))
    return said
