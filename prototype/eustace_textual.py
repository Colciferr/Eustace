"""A look-and-feel trial of Eustace's window, rebuilt on Textual.

Nothing here talks to the model or touches a file: the conversation is a recorded one about a made-up project,
played back so the window can be judged in motion. cli.py is not imported and not changed.

    pip install textual
    python prototype/eustace_textual.py            the trial; type anything, or press Enter on a suggestion
    python prototype/eustace_textual.py --auto     plays by itself, answering its own questions
    python prototype/eustace_textual.py --plain    the stand-in characters for a console font without the fine ones
    python prototype/eustace_textual.py --star     the real star (needs the Eustace Mono font in the console)
    python prototype/eustace_textual.py --light    starts in the light theme

Keys: Enter sends, Ctrl+J adds a line, Ctrl+B folds the side panel, Ctrl+T changes the theme, Ctrl+P opens the
command palette, PgUp/PgDn scroll, Esc stops a reply, Ctrl+Q quits.

Mouse: the wheel scrolls, a click folds a side panel heading, ticks an item of the list, opens a tool line, or
presses a button; drag the line beside the side panel to resize it (double click puts it back); drag across text
to select it and press Ctrl+C to copy; drag a scrollbar.
"""
from __future__ import annotations

import asyncio
import sys
import time

from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.reactive import reactive
from textual.theme import Theme
from textual.widgets import Button, Markdown, OptionList, Static, TextArea
from textual.widgets.option_list import Option

ARGS = set(sys.argv[1:])
PLAIN, STAR_FONT, AUTO = "--plain" in ARGS, "--star" in ARGS, "--auto" in ARGS
VERSION = "2.21.1"
SIDE_WIDTH = 34

# cli.py's THEME, and a light counterpart (new here: the present window has no light theme)
DARK = {"ground": "#161618", "panel": "#1f1f23", "line": "#3a3a41", "text": "#d2d2d6", "strong": "#ebebee",
        "dim": "#93939b", "blue": "#74b4e4", "cyan": "#6fc2cf", "green": "#84c98e", "yellow": "#dcc472",
        "red": "#e88484", "magenta": "#c9a0dc"}
LIGHT = {"ground": "#f7f6f3", "panel": "#eceae4", "line": "#cdcac2", "text": "#33333a", "strong": "#111114",
         "dim": "#6b6b74", "blue": "#1d6fb3", "cyan": "#0f7684", "green": "#2f7d3b", "yellow": "#8a6a00",
         "red": "#c0392b", "magenta": "#7d4e9e"}


def _theme(name: str, p: dict[str, str], dark: bool) -> Theme:
    return Theme(name=name, dark=dark, primary=p["blue"], secondary=p["cyan"], accent=p["magenta"],
                 foreground=p["text"], background=p["ground"], surface=p["panel"], panel=p["panel"],
                 success=p["green"], warning=p["yellow"], error=p["red"],
                 variables={"eu-dim": p["dim"], "eu-strong": p["strong"], "eu-line": p["line"],
                            "block-cursor-background": p["blue"], "block-cursor-foreground": p["ground"],
                            "block-cursor-text-style": "none",
                            "scrollbar": p["line"], "scrollbar-hover": p["dim"], "scrollbar-active": p["blue"],
                            "scrollbar-background": p["ground"], "scrollbar-background-hover": p["ground"],
                            "scrollbar-background-active": p["ground"], "scrollbar-corner-color": p["ground"],
                            "input-cursor-background": p["blue"], "input-cursor-foreground": p["ground"],
                            "input-selection-background": p["blue"] + "55",
                            "footer-key-foreground": p["blue"]})


_PLAIN = str.maketrans({"╭": "┌", "╮": "┐", "╰": "└", "╯": "┘", "━": "─", "❯": ">", "✓": "√", "▸": ">", "▾": "v",
                        "✦": "*", "·": "·", "…": "...", "▏": "█", "▎": "█", "▍": "█", "▌": "█", "▋": "█", "▊": "█",
                        "▉": "█", "□": "o", "■": "x", "→": "->", "↑": "^", "↓": "v"})


def sym(text: str) -> str:
    """text as shown: unchanged, or with stand-ins a classic console's font is sure to have."""
    return text.translate(_PLAIN) if PLAIN else text


# The star's frames in Eustace Mono (cli.py star_frame); elsewhere a four-pointed star that breathes.
_SPIN, _BOUNCE = (0, 1, 2, 3, 2, 1), (0, 1, 2, 3, 3, 2, 1, 0)


def star(frame: int | None = None) -> str:
    if STAR_FONT:
        return chr(0xE900) if frame is None else chr(0xE900 + _SPIN[frame % 6] * 4 + _BOUNCE[frame % 8])
    return sym("✦")


def esc(text: str) -> str:
    return text.replace("[", r"\[")


# ---------------------------------------------------------------------------------------------- the window's parts

class Bar(Static):
    """A thin progress bar whose fill glides to its new place."""
    fraction = reactive(0.0)

    def render(self) -> str:
        room = max(self.size.width, 1)
        filled = round(room * self.fraction)
        color = "$success" if self.fraction >= 0.999 else "$primary"
        return f"[{color}]{sym('━') * filled}[/][$eu-line]{sym('━') * (room - filled)}[/]"

    def glide(self, fraction: float) -> None:
        self.animate("fraction", fraction, duration=0.5, easing="out_cubic")


class Chart(Static):
    """Horizontal bars that grow in. rows: (label, value); the unit goes after each number. one_color: True for
    one measure over several things, False for parts of a whole, None for a small chart under a note's name."""
    grow = reactive(0.0)
    FILLS = ("$primary", "$secondary", "$success", "$warning", "$accent", "$error")
    EIGHTHS = " ▏▎▍▌▋▊▉"

    def __init__(self, title: str, rows: list[tuple[str, float]], unit: str = "", one_color: bool = False, **kw) -> None:
        super().__init__(**kw)
        self.title, self.rows, self.unit, self.one_color = title, rows, unit, one_color

    def on_mount(self) -> None:
        self.animate("grow", 1.0, duration=0.9, easing="out_cubic")

    def render(self) -> str:
        label_w = max(len(label) for label, _ in self.rows)
        numbers = [f"{value:g}{self.unit}" for _, value in self.rows]
        room = max(self.size.width - label_w - max(map(len, numbers)) - 3, 4)
        top = max(value for _, value in self.rows) or 1
        out = [f"[$eu-dim]{esc(self.title)}[/]" if self.one_color is None else f"[b $eu-strong]{esc(self.title)}[/]"]
        for n, ((label, value), number) in enumerate(zip(self.rows, numbers)):
            cells = room * value / top * self.grow
            whole, part = int(cells), int((cells - int(cells)) * 8)
            color = self.FILLS[0 if self.one_color else n % len(self.FILLS)]
            # whole cells are painted, not typed, so they need no character from the font
            bar = (f"[on {color}]{' ' * whole}[/]" if whole else "") + (f"[{color}]{self.EIGHTHS[part]}[/]" if part and not PLAIN else "")
            out.append(f"[$eu-dim]{label:<{label_w}}[/] {bar} {number}")
        return "\n".join(out)


class Section(Vertical):
    """A part of the side panel under a heading; a click on the heading folds it."""

    def __init__(self, title: str, *children, **kw) -> None:
        super().__init__(**kw)
        self.title, self.note, self.kids, self.folded = title, "", children, False

    def compose(self) -> ComposeResult:
        yield Static(id="head", classes="head")
        yield Vertical(*self.kids, classes="body")

    def on_mount(self) -> None:
        self.set_note(self.note)

    def set_note(self, note: str) -> None:
        self.note = note
        arrow = sym("▸" if self.folded else "▾")
        self.query_one("#head", Static).update(f"{arrow} {self.title}" + (f" [$eu-line]·[/] {note}" if note else ""))

    @on(events.Click, "#head")
    def fold(self) -> None:
        self.folded = not self.folded
        self.query_one(".body").display = not self.folded
        self.set_note(self.note)


class Row(Horizontal):
    """A mark and the text it belongs to; text that wraps stays clear of the mark."""

    def __init__(self, mark: str = "", text: str = "", **kw) -> None:
        super().__init__(**kw)
        self.add_class("row")
        self.mark, self.text = mark, text

    def compose(self) -> ComposeResult:
        yield Static(self.mark, classes="mark")
        yield Static(self.text, classes="text")

    def set(self, mark: str, text: str) -> None:
        self.mark, self.text = mark, text
        if self.is_mounted:
            self.query_one(".mark", Static).update(mark)
            self.query_one(".text", Static).update(text)


class TodoItem(Row):
    """One item of the user's own list; a click ticks it."""

    class Changed(Message):
        pass

    def __init__(self, number: int, text: str, done: bool = False) -> None:
        super().__init__(classes="todo")
        self.number, self.words, self.done = number, text, done
        self.draw()

    def draw(self) -> None:
        if self.done:
            self.set(f"[$success]{sym('✓')}[/]", f"[$eu-dim strike]{esc(self.words)}[/]")
        else:
            self.set(f"[b $primary]{self.number}[/]", esc(self.words))

    def on_click(self) -> None:
        self.done = not self.done
        self.draw()
        self.post_message(self.Changed())


class Divider(Static):
    """The line between the conversation and the side panel. Drag it to make the panel wider or narrower;
    a double click puts it back."""

    def on_mouse_down(self, event: events.MouseDown) -> None:
        self.capture_mouse()
        self.add_class("held")

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if self.has_class("held"):
            self.app.set_side_width(self.app.size.width - event.screen_x - 1)

    def on_mouse_up(self, event: events.MouseUp) -> None:
        self.release_mouse()
        self.remove_class("held")

    def on_click(self, event: events.Click) -> None:
        if event.chain == 2:
            self.app.set_side_width(SIDE_WIDTH)


class ToolRow(Vertical):
    """One tool call in the conversation: a line while it runs, a tick when it is done, its result on a click."""

    def __init__(self, name: str, what: str, result: str) -> None:
        super().__init__(classes="tool")
        self.tool, self.what, self.result, self.seconds, self.frame = name, what, result, None, 0

    def compose(self) -> ComposeResult:
        yield Static(id="line")
        yield Static(self.result, id="result")

    def on_mount(self) -> None:
        self.query_one("#result").display = False
        self.timer = self.set_interval(0.1, self.tick)
        self.draw()

    def tick(self) -> None:
        self.frame += 1
        self.draw()

    def draw(self) -> None:
        if self.seconds is None:
            mark = f"[$secondary]{star(self.frame) if STAR_FONT else '·:'[self.frame // 3 % 2]}[/]"
            tail = ""
        else:
            mark = f"[$success]{sym('✓')}[/]"
            tail = f" [$eu-line]·[/] [$eu-dim]{self.seconds:.1f}s[/]"
        self.query_one("#line", Static).update(f"{mark} [$eu-dim]{self.tool}[/] {esc(self.what)}{tail}")

    def finish(self, seconds: float) -> None:
        self.seconds = seconds
        self.timer.stop()
        self.draw()

    def on_click(self) -> None:
        if self.seconds is not None:
            result = self.query_one("#result")
            result.display = not result.display


class Card(Vertical):
    """A question from Eustace with its answers as buttons: Left/Right or Tab to move, Enter or a click to
    choose, or the answer's number. Once answered it shrinks to one line."""
    BINDINGS = [Binding("left,up", "app.focus_previous", show=False), Binding("right,down", "app.focus_next", show=False)]

    def __init__(self, title: str, body: str, answers: list[tuple[str, str]], kind: str = "ask") -> None:
        super().__init__(classes=f"card {kind}")
        self.border_title = title
        self.body, self.answers = body, answers
        self.chosen: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    def compose(self) -> ComposeResult:
        yield Static(self.body, classes="card-body")
        with Horizontal(classes="answers"):
            for n, (key, label) in enumerate(self.answers, 1):
                yield Button(f"{n} {label}", id=key, compact=True, variant="primary" if n == 1 else "default")
        yield Static(f"[$eu-dim]Enter to choose {sym('·')} Left/Right to move {sym('·')} or press its number[/]", classes="card-hint")

    def on_mount(self) -> None:
        self.query(Button).first().focus()

    def on_key(self, event: events.Key) -> None:
        if event.character and event.character.isdigit() and 1 <= int(event.character) <= len(self.answers):
            event.stop()
            self.choose(self.answers[int(event.character) - 1][0])

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.choose(event.button.id or "")

    def choose(self, key: str) -> None:
        if not self.chosen.done():
            self.chosen.set_result(key)

    async def settle(self, line: str) -> None:
        await self.query(".answers, .card-hint").remove()
        await self.mount(Static(line, classes="card-settled"))
        self.add_class("settled")


class Composer(TextArea):
    """Where the user types. Enter sends; Ctrl+J adds a line (a console cannot tell Shift+Enter from Enter)."""

    class Sent(Message):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    async def _on_key(self, event: events.Key) -> None:
        menu = self.app.base.query_one(SlashMenu)
        if menu.display and event.key in ("up", "down", "tab", "enter", "escape"):
            event.stop()
            event.prevent_default()
            menu.key(event.key)
        elif event.key == "enter":
            event.stop()
            event.prevent_default()
            text, self.text = self.text.strip(), ""
            self.post_message(self.Sent(text))
        elif event.key == "ctrl+j":
            event.stop()
            event.prevent_default()
            self.insert("\n")
        elif event.key in ("pageup", "pagedown"):
            event.stop()
            event.prevent_default()
            getattr(self.app.base.query_one("#transcript"), "action_page_up" if event.key == "pageup" else "action_page_down")()
        else:
            await super()._on_key(event)


COMMANDS = [("/side", "fold or unfold the side panel"), ("/theme", "dark or light"), ("/replay", "play the conversation again"),
            ("/scratchpad", "show, hide or clear Eustace's notes"), ("/todo", "add to your list: /todo call Greer"),
            ("/undo", "take back the last change"), ("/clear", "start a new conversation"), ("/quit", "leave")]


class SlashMenu(OptionList):
    """The commands that match what is typed after a slash, above the input."""

    def show_for(self, typed: str) -> None:
        matches = [(name, about) for name, about in COMMANDS if name.startswith(typed.split()[0])] if typed.startswith("/") and " " not in typed else []
        self.display = bool(matches)
        if matches:
            self.clear_options()
            self.add_options([Option(f"[b]{name:<12}[/] [$eu-dim]{about}[/]", id=name) for name, about in matches])
            self.highlighted = 0

    def key(self, key: str) -> None:
        composer = self.app.base.query_one(Composer)
        if key == "up":
            self.action_cursor_up()
        elif key == "down":
            self.action_cursor_down()
        elif key == "escape":
            self.display = False
        elif self.highlighted is not None:
            name = self.get_option_at_index(self.highlighted).id or ""
            self.display = False
            if key == "enter":
                composer.text = ""
                composer.post_message(Composer.Sent(name))
            else:
                composer.text = name + " "
                composer.move_cursor(composer.document.end)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:   # a click
        event.stop()
        self.display = False
        composer = self.app.base.query_one(Composer)
        composer.text = ""
        composer.focus()
        composer.post_message(Composer.Sent(event.option.id or ""))


class Suggestion(Static):
    def on_click(self) -> None:
        self.app.base.query_one(Composer).post_message(Composer.Sent(str(self.content).split(" ", 1)[1]))


# ------------------------------------------------------------------------------------------- the recorded conversation

ASK = "Where does the Bldg 1220 cabling upgrade stand, and what is holding it up?"

PLAN = [("Read the project record and the tracker", "Reading the project record"),
        ("Read the emails since the funding request", "Reading four emails"),
        ("Work out what blocks the award", "Comparing dates"),
        ("Update the tracker's status column", "Updating the tracker"),
        ("Sum it up", "Writing it up")]

ANSWER_1 = """\
I have the record, the tracker and the mail. Here is what I would do next:
"""

ANSWER_2 = """\
## Where it stands

The upgrade is **funded on paper but not awarded**. Three things sit between today and a start date, and one of
them has a deadline.

| Item | Owner | Due | State |
|---|---|---|---|
| Funding request, $48,750 | Resource advisor | 12 Dec | Approved 17 Nov, not yet loaded |
| Quote PRC-2026-0417 | Prairie Ridge Cabling | **18 Dec** | Expires; vendor asked about the start date |
| Dedicated 20A circuit, closet 2B | Civil engineering | 9 Jan | Work request accepted, not scheduled |
| Outage windows | Building manager | 15 Jan | Two of three windows agreed |

### What is holding it up

1. **The quote expires on 18 December.** If the funds are not loaded by then, Prairie Ridge has to quote again,
   and their last note says prices went up in November.
2. **The circuit is on the critical path.** The new rack cannot be powered until closet 2B has its own 20A
   circuit, and that work has no date.
3. The third outage window is still open, but nothing waits on it yet.

The longest slips are below. I marked the tracker to match and noted the quote's deadline in the first row.
"""

ANSWER_3 = """\
The tracker is updated: four rows changed, and the old file is kept, so `/undo` takes it back.

**One thing for you:** the vendor's question about the start date has had no answer since 19 October. A short
reply that names the funding date would likely get the quote extended. Say the word and I will draft it.
"""

OFFLINE = """\
That is where the recording ends. This window is a trial of the look and feel, so nothing I say past this point
comes from the model. `/replay` plays it again, `/theme` changes the colors, and `/side` folds the panel.
"""


class Eustace(App):
    TITLE = "Eustace"
    ENABLE_COMMAND_PALETTE = True
    BINDINGS = [Binding("ctrl+b", "side", "Side panel"), Binding("ctrl+t", "theme", "Theme"),
                Binding("escape", "stop", "Stop", show=False), Binding("ctrl+d", "quit", "Quit", show=False)]
    CSS = """
    Screen { background: $background; color: $foreground; layout: vertical; }
    #top { height: 1; background: $surface; padding: 0 1; }
    #top-left { width: 1fr; }
    #top-right { width: auto; color: $eu-dim; }
    #body { height: 1fr; }
    #main { width: 1fr; }

    #transcript { height: 1fr; padding: 1 2 0 2; scrollbar-size-vertical: 1; }
    #welcome { margin: 1 0 1 0; height: auto; }
    #welcome .hello { color: $eu-strong; text-style: bold; }
    #welcome .small { color: $eu-dim; margin: 0 0 1 0; }
    Suggestion { height: 1; padding: 0 1; margin: 0 0 0 2; color: $foreground; width: auto; }
    Suggestion:hover { background: $primary 25%; color: $eu-strong; }

    .user { background: $surface; border-left: outer $primary; padding: 0 1; margin: 1 0 1 0; height: auto; color: $eu-strong; }
    Markdown { background: transparent; margin: 1 0 0 0; padding: 0; }
    MarkdownTableContent { keyline: thin $eu-line; }
    MarkdownH2 { color: $eu-strong; text-style: bold; background: transparent; margin: 1 0 1 0; padding: 0; border: none; content-align: left middle; }
    MarkdownH3 { color: $primary; text-style: bold; background: transparent; margin: 1 0 0 0; padding: 0; }
    MarkdownTable { margin: 0 0 1 0; }
    .tool { height: auto; padding: 0 1; }
    .tool:hover { background: $surface; }
    .tool #result { color: $eu-dim; padding: 0 0 0 2; border-left: solid $eu-line; margin: 0 0 0 0; }
    .big-chart { margin: 0 0 1 0; padding: 1 2; background: $surface; height: auto; width: 64; max-width: 100%; }
    .diff { margin: 1 0 1 0; height: auto; border: round $eu-line; border-title-color: $eu-dim; padding: 0 1; }
    .diff .del { background: $error 18%; color: $error; }
    .diff .add { background: $success 18%; color: $success; }
    .diff .ctx { color: $eu-dim; }
    .tip { color: $eu-dim; margin: 0 0 1 0; }

    .card { border: round $primary; border-title-color: $primary; border-title-style: bold; padding: 0 1; margin: 1 0; height: auto; }
    .card.warn { border: round $warning; border-title-color: $warning; }
    .card.settled { border: round $eu-line; border-title-color: $eu-dim; }
    .card-body { height: auto; margin: 0 0 1 0; }
    .answers { height: 1; }
    .answers Button { margin: 0 2 0 0; background: $surface; color: $foreground; text-style: none; min-width: 4; padding: 0 1; }
    .answers Button:hover { background: $primary 30%; }
    .answers Button:focus { background: $primary; color: $background; text-style: bold; }
    .card-hint { margin: 1 0 0 0; }
    .card-settled { color: $eu-dim; }

    #working { height: 1; padding: 0 2; color: $secondary; }
    SlashMenu { height: auto; max-height: 9; margin: 0 2; background: $surface; border: none; padding: 0 1; display: none; }
    SlashMenu > .option-list--option-highlighted { background: $primary 30%; color: $eu-strong; text-style: none; }
    #compose { height: auto; margin: 0 1; background: $surface; border: round $eu-line; padding: 0 1; }
    #compose:focus-within { border: round $primary; }
    #prompt { width: 2; color: $primary; text-style: bold; }
    Composer { height: auto; max-height: 8; border: none; padding: 0; background: $surface; }
    Composer:focus { border: none; }
    Composer .text-area--cursor-line { background: $surface; }
    #hints { height: 1; padding: 0 2; color: $eu-dim; }

    #side { width: 34; background: $surface; padding: 0 2 1 1; scrollbar-size-vertical: 0; }
    #side.gone { display: none; }
    #divider { width: 1; height: 1fr; background: $surface; color: $eu-line; }
    #divider:hover, #divider.held { background: $primary; }
    #divider.gone { display: none; }
    Section { height: auto; margin: 1 0 0 0; }
    Section .head { color: $eu-dim; text-style: bold; }
    Section .head:hover { color: $eu-strong; }
    Section .body { height: auto; }
    #progress Bar { height: 1; margin: 0 0 0 0; }
    .note-name { color: $primary; text-style: bold; margin: 1 0 0 0; }
    .note-name.first { margin: 0; }
    .note-text { height: auto; }
    #side Chart { height: auto; }
    .row { height: auto; }
    .row .mark { width: 2; }
    .row .text { width: 1fr; height: auto; }
    #tasks, #notes-body { height: auto; }
    .todo:hover { background: $primary 20%; }
    .empty { color: $eu-dim; }
    """

    def __init__(self) -> None:
        super().__init__()
        self.register_theme(_theme("eustace", DARK, True))
        self.register_theme(_theme("eustace-light", LIGHT, False))
        self.theme = "eustace-light" if "--light" in ARGS else "eustace"
        self.tasks: list[list[str]] = []     # [text, "todo" | "doing" | "done"]
        self.using: list[str] = []
        self.changed: list[tuple[str, bool]] = []
        self.status, self.since, self.frame = "", 0.0, 0
        self.turn = None
        self.played = False
        self.tokens = 0
        self.side_width = SIDE_WIDTH

    @property
    def base(self):
        """The window itself, also while the command palette lies over it."""
        return self.screen_stack[0]

    def on_key(self, event: events.Key) -> None:
        """Typing goes to the input wherever the last click landed, unless a question's buttons have the keys."""
        if event.is_printable and len(self.screen_stack) == 1 and not isinstance(self.focused, (Composer, Button)):
            composer = self.base.query_one(Composer)
            composer.focus()
            composer.insert(event.character or "")

    def set_side_width(self, width: int) -> None:
        self.side_width = max(24, min(width, self.size.width - 40, 70))
        self.base.query_one("#side").styles.width = self.side_width

    def copy_to_clipboard(self, text: str) -> None:
        """Textual copies through the terminal (OSC 52), which Windows Terminal honors and the classic console
        does not. On Windows the text also goes to clip.exe, so Ctrl+C copies in both."""
        super().copy_to_clipboard(text)
        if sys.platform == "win32":
            try:
                import subprocess
                subprocess.run(["clip.exe"], input=text.encode("utf-16-le"), timeout=5, creationflags=0x08000000)
            except Exception:
                pass

    def get_theme_variable_defaults(self) -> dict[str, str]:   # so a built-in theme from the palette also works
        return {"eu-dim": "#93939b", "eu-strong": "#ebebee", "eu-line": "#3a3a41"}

    def compose(self) -> ComposeResult:
        with Horizontal(id="top"):
            yield Static(id="top-left")
            yield Static(id="top-right")
        with Horizontal(id="body"):
            with Vertical(id="main"):
                yield VerticalScroll(id="transcript", can_focus=False)
                yield Static(id="working")
                yield SlashMenu()
                with Horizontal(id="compose"):
                    yield Static(sym("❯"), id="prompt")
                    yield Composer(show_line_numbers=False, soft_wrap=True, highlight_cursor_line=False,
                                   placeholder="Ask Eustace, or type / for commands")
                yield Static(id="hints")
            yield Divider(id="divider")
            with VerticalScroll(id="side", can_focus=False):
                yield Section("PROGRESS", Bar(), Vertical(id="tasks"), id="progress")
                yield Section("EUSTACE'S NOTES", Vertical(id="notes-body"), id="notes")
                yield Section("FILES", Static(id="files-body"), id="files")
                yield Section("YOUR LIST", TodoItem(1, "Call Greer back about the outage window"),
                              TodoItem(2, "Send SOW v1.2 to contracting"), TodoItem(3, "Book the conference room", True), id="todos")

    async def on_mount(self) -> None:
        self.base.query_one(Composer).focus()
        self.set_interval(0.1, self.tick)
        await self.welcome()
        self.draw_side()
        self.draw_bars()
        if AUTO:
            self.set_timer(0.8, lambda: self.send(ASK))

    def on_resize(self, event: events.Resize) -> None:
        """Like the present window: under 100 columns the conversation gets them all."""
        narrow = event.size.width < 100
        for part in self.base.query("#side, #divider"):
            part.set_class(narrow, "gone")
        if not narrow:
            self.set_side_width(self.side_width)

    # --- the bars

    def draw_bars(self) -> None:
        dot = f" [$eu-line]{sym('·')}[/] "
        left = f"[b $primary]{star()}[/] [b $eu-strong]Eustace[/]" + (f"{dot}Bldg 1220 cabling upgrade" if self.played else "")
        open_items = sum(not item.done for item in self.base.query(TodoItem))
        credits = f"[$success]{sym('━━━━━')}[/][$eu-line]{sym('━━━')}[/] 62%"
        right = dot.join(part for part in ("Test Project", "Gemini 3.1 Pro", f"{self.tokens / 1000:.1f}k tokens" if self.tokens else "",
                                           f"{open_items} to do" if open_items else "", credits) if part)
        self.base.query_one("#top-left", Static).update(left)
        self.base.query_one("#top-right", Static).update(right)
        keys = [("Enter", "send"), ("/", "commands"), ("Ctrl+B", "side panel"), ("Ctrl+T", "theme"), ("PgUp", "scroll"), ("Ctrl+Q", "quit")]
        if self.turn is not None:
            keys[0] = ("Esc", "stop")
        self.base.query_one("#hints", Static).update("   ".join(f"[$foreground]{key}[/] {what}" for key, what in keys))

    def tick(self) -> None:
        self.frame += 1
        if not self.screen_stack or not self.base.query("#working"):
            return   # the window is closing
        working = self.base.query_one("#working", Static)
        if not self.status:
            working.update("")
            return
        glyph = star(self.frame) if STAR_FONT else star()
        shade = "$primary" if STAR_FONT or self.frame // 4 % 2 == 0 else "$eu-dim"
        working.update(f"[b {shade}]{glyph}[/] {esc(self.status)}{sym('…')} [$eu-dim]{int(time.monotonic() - self.since)}s[/]")

    def working(self, status: str) -> None:
        if status and not self.status:
            self.since = time.monotonic()
        self.status = status

    # --- the side panel

    def draw_side(self) -> None:
        done = sum(state == "done" for _, state in self.tasks)
        progress = self.base.query_one("#progress", Section)
        progress.display = bool(self.tasks)
        if self.tasks:
            progress.set_note("DONE" if done == len(self.tasks) else f"{done} OF {len(self.tasks)}")
            progress.query_one(Bar).glide(done / len(self.tasks))
            marks = {"done": f"[$success]{sym('✓')}[/]", "doing": f"[b $primary]{sym('❯')}[/]", "todo": f"[$eu-dim]{sym('·')}[/]"}
            rows = list(self.base.query("#tasks > Row").results(Row))
            if len(rows) != len(self.tasks):
                self.base.query_one("#tasks").remove_children()
                rows = [Row() for _ in self.tasks]
                self.base.query_one("#tasks").mount(*rows)
            for row, (text, state) in zip(rows, self.tasks):
                row.set(marks[state], esc(text) if state == "doing" else f"[$eu-dim]{esc(text)}[/]")
        self.base.query_one("#notes").display = bool(self.base.query("#notes-body > *"))
        files = self.base.query_one("#files", Section)
        files.display = bool(self.using or self.changed)
        rows = [f"[$eu-dim]using[/]   {esc(name)}" for name in self.using[-5:]]
        rows += [f"[$warning]changed[/] {esc(name)}" + ("" if existed else " [$eu-dim]new[/]") for name, existed in self.changed]
        self.base.query_one("#files-body", Static).update("\n".join(rows))
        todo = self.base.query_one("#todos", Section)
        left = sum(not item.done for item in self.base.query(TodoItem))
        todo.set_note(f"{left} TO DO" if left else "ALL DONE")

    @on(TodoItem.Changed)
    def todo_changed(self) -> None:
        self.draw_side()
        self.draw_bars()

    async def note(self, name: str, text: str = "", chart: Chart | None = None) -> None:
        body = self.base.query_one("#notes-body")
        await body.mount(Static(name, classes="note-name" + ("" if body.children else " first")))
        await body.mount(chart or Static(text, classes="note-text"))
        self.draw_side()

    def action_side(self) -> None:
        side, divider = self.base.query_one("#side"), self.base.query_one("#divider")
        if side.has_class("gone"):
            side.remove_class("gone")
            divider.remove_class("gone")
            side.styles.width = 0
            side.styles.animate("width", self.side_width, duration=0.25, easing="out_cubic")
        else:
            side.styles.animate("width", 0, duration=0.2, easing="in_cubic",
                                on_complete=lambda: (side.add_class("gone"), divider.add_class("gone")))

    def action_theme(self) -> None:
        self.theme = "eustace" if self.theme != "eustace" else "eustace-light"

    # --- the conversation

    async def say(self, widget) -> None:
        await self.base.query_one("#transcript").mount(widget)

    async def welcome(self) -> None:
        lines = [Static(f"[b $primary]{star()}[/] Eustace {VERSION}", classes="hello"),
                 Static("A trial of the window on Textual. The conversation is a recording about a made-up project:\n"
                        "nothing is sent to the model and no file is touched.", classes="small"),
                 Static("Try one of these, or type anything:", classes="small"),
                 Suggestion(f"{sym('▸')} {ASK}"),
                 Suggestion(f"{sym('▸')} /theme"), Suggestion(f"{sym('▸')} /side")]
        await self.say(Vertical(*lines, id="welcome"))

    async def stream(self, text: str, pace: float = 0.012) -> None:
        markdown = Markdown("")
        await self.say(markdown)
        stream = Markdown.get_stream(markdown)
        try:
            for start in range(0, len(text), 6):
                await stream.write(text[start:start + 6])
                self.tokens += 3
                await asyncio.sleep(pace)
        finally:
            await stream.stop()
        self.draw_bars()

    async def tool(self, name: str, what: str, result: str, seconds: float) -> None:
        row = ToolRow(name, what, result)
        await self.say(row)
        await asyncio.sleep(seconds)
        row.finish(seconds)

    async def ask(self, card: Card, default: str) -> str:
        await self.say(card)
        self.working("")
        if AUTO:
            self.set_timer(1.6, lambda: card.choose(default))
        answer = await card.chosen
        self.base.query_one(Composer).focus()
        return answer

    def step(self, index: int) -> None:
        """Step `index` of the plan is the one being worked on (len(tasks): all are done)."""
        for n, task in enumerate(self.tasks):
            task[1] = "done" if n < index else "doing" if n == index else "todo"
        self.draw_side()
        self.working(PLAN[index][1] if index < len(PLAN) else "")

    async def play(self) -> None:
        self.played = True
        self.draw_bars()
        self.working("Thinking")
        await asyncio.sleep(0.9)
        self.working("Reading the project record")
        await self.tool("read_file", "_project.md", "Bldg 1220 Comm Closet Cabling Upgrade\nStatus: awaiting award · 14 entries in the record", 0.6)
        self.using.append("_project.md")
        self.draw_side()
        await self.tool("read_excel", "Bldg1220_Cabling_Upgrade_Project_Tracker.xlsx", "Sheet Tracker · 12 rows, 7 columns · 4 rows open", 0.8)
        self.using.append("Bldg1220…Tracker.xlsx")
        self.tokens = 9400
        self.draw_side()
        self.draw_bars()
        self.working("Writing")
        await self.stream(ANSWER_1)
        steps = "\n".join(f"[$eu-dim]{n}.[/] {esc(text)}" for n, (text, _) in enumerate(PLAN, 1))
        card = Card("Plan", steps, [("yes", "Approve"), ("auto", "Approve, and stop asking"), ("no", "Change it")], "plan")
        answer = await self.ask(card, "yes")
        if answer == "no":
            await card.settle(f"[$warning]{sym('·')}[/] Not approved. Tell me what to change.")
            return
        await card.settle(f"[$success]{sym('✓')}[/] Approved" + (" · auto mode until this request ends" if answer == "auto" else ""))
        self.tasks = [[text, "todo"] for text, _ in PLAN]
        self.step(1)
        await self.tool("read_emails", "03_Originals_and_Archive · 4 messages since 21 Oct",
                        "RE Funding Request (17 Nov) · Award Timeline and SOW (3 Nov)\nWork Request, 20A Circuit (5 Nov) · Outage Windows (24 Nov)", 1.1)
        self.using += ["RE Funding Request….msg", "Award Timeline….msg", "Outage Windows….msg"]
        self.tokens += 5200
        self.draw_bars()
        await self.note("Funding", f"$48,750 asked 21 Oct, approved 17 Nov. Not loaded yet.")
        self.step(2)
        await asyncio.sleep(0.9)
        await self.note("Deadlines", f"[$warning]18 Dec[/]  quote expires\n 9 Jan  20A circuit\n15 Jan  third outage window")
        await asyncio.sleep(0.5)
        await self.note("Cost by line item", chart=Chart("$K, quote PRC-2026-0417", [("Cable", 21.4), ("Labor", 14.9), ("Racks", 7.6), ("Testing", 3.1), ("Other", 1.75)], one_color=None))
        self.step(3)
        await asyncio.sleep(0.6)
        diff = Vertical(Static("  Milestone          Status", classes="ctx"),
                        Static("- Funding            Requested", classes="del"), Static("+ Funding            Approved 17 Nov, not loaded", classes="add"),
                        Static("- Vendor quote       Received", classes="del"), Static("+ Vendor quote       Expires 18 Dec", classes="add"),
                        Static(f"  {sym('…')} and 2 more rows", classes="ctx"), classes="diff")
        diff.border_title = "Bldg1220_Cabling_Upgrade_Project_Tracker.xlsx"
        await self.say(diff)
        allow = Card("Eustace wants to change a file", "Bldg1220_Cabling_Upgrade_Project_Tracker.xlsx\n[$eu-dim]Four cells in the Status column. The file as it is now is kept for /undo.[/]",
                     [("yes", "Allow"), ("always", "Always allow in this folder"), ("no", "Don't")], "warn")
        answer = await self.ask(allow, "yes")
        if answer == "no":
            await allow.settle(f"[$warning]{sym('·')}[/] Not changed")
        else:
            await allow.settle(f"[$success]{sym('✓')}[/] Allowed" + (" · always, in this folder" if answer == "always" else ""))
            self.working("Updating the tracker")
            await self.tool("update_excel", "Tracker!F3:F9 · 4 cells", "4 cells written · the previous file is kept", 0.9)
            self.changed.append(("Bldg1220…Tracker.xlsx", True))
        self.step(4)
        await self.stream(ANSWER_2, 0.006)
        await self.say(Chart("Days each milestone has slipped", [("Funding loaded", 27), ("Award", 21), ("20A circuit", 12), ("Outage windows", 5), ("Install start", 21)],
                             unit=" d", one_color=True, classes="big-chart"))
        if answer != "no":
            await self.stream(ANSWER_3)
        self.step(5)
        await self.say(Static(f"Tip {sym('·')} click a tool line above to see what it returned", classes="tip"))

    async def run_turn(self, coroutine) -> None:
        try:
            await coroutine
        except asyncio.CancelledError:
            for card in self.base.query(Card):
                if not card.has_class("settled"):
                    await card.settle(f"[$eu-dim]{sym('·')} Left unanswered[/]")
            await self.say(Static(f"[$warning]Stopped.[/]", classes="tip"))
            self.base.query_one(Composer).focus()
        finally:
            self.turn = None
            self.working("")
            self.draw_bars()

    def action_stop(self) -> None:
        if self.turn is not None:
            self.turn.cancel()

    @on(TextArea.Changed)
    def typed(self, event: TextArea.Changed) -> None:
        self.base.query_one(SlashMenu).show_for(event.text_area.text)

    @on(Composer.Sent)
    def sent(self, event: Composer.Sent) -> None:
        self.send(event.text)

    def send(self, text: str) -> None:
        if self.turn is not None:
            if text:
                self.notify("Eustace is still answering. Esc stops it.", timeout=3)
            return
        text = text or ("" if self.played else ASK)
        if not text:
            return
        if text.startswith("/"):
            self.command(text)
            return
        self.turn = self.run_worker(self.run_turn(self.reply(text)), exclusive=True)
        self.draw_bars()

    async def reply(self, text: str) -> None:
        for welcome in self.base.query("#welcome"):
            await welcome.remove()
        self.base.query_one("#transcript").anchor()
        await self.say(Static(esc(text), classes="user"))
        if not self.played:
            await self.play()
        else:
            self.working("Thinking")
            await asyncio.sleep(0.7)
            await self.stream(OFFLINE)

    def command(self, text: str) -> None:
        name, _, rest = text.partition(" ")
        if name == "/side":
            self.action_side()
        elif name == "/theme":
            self.action_theme()
        elif name == "/quit":
            self.exit()
        elif name in ("/clear", "/replay"):
            self.run_worker(self.reset(replay=name == "/replay"))
        elif name == "/todo" and rest.strip():
            count = len(self.base.query(TodoItem))
            self.base.query_one("#todos .body").mount(TodoItem(count + 1, rest.strip()))
            self.call_after_refresh(self.todo_changed)
        elif name == "/scratchpad":
            self.base.query_one("#notes", Section).fold()
        else:
            self.notify(f"{name} is not part of the trial.", timeout=3)

    async def reset(self, replay: bool) -> None:
        await self.base.query_one("#transcript").remove_children()
        await self.base.query_one("#notes-body").remove_children()
        self.tasks, self.using, self.changed, self.played, self.tokens = [], [], [], False, 0
        self.draw_side()
        self.draw_bars()
        if replay:
            self.send(ASK)
        else:
            await self.welcome()


def main() -> None:
    Eustace().run()


if __name__ == "__main__":
    main()
