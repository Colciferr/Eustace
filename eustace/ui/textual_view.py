"""The full-screen view, built with Textual. This is the only module that uses that library, and it is loaded only
when the view is about to be shown (eustace/ui/view.py, _view_class): a run with -p, a piped run and the plain
prompt never import it. The rest of Eustace reaches the view through eustace/ui/view.py.

The view runs on the main thread, inside Textual's event loop. The session runs on one worker thread. The worker
never touches a widget: it changes plain state under a lock (the conversation's items, the status, what is asked)
and posts one message that wakes the view, which then draws what changed. A question blocks the worker on an
event until the view sets its answer.

What the bars, the key row and the side panel say is put together as (style, text) parts, in the styles of
eustace/ui/theme.py, and drawn by _styled below."""

import collections
import datetime
import io
import os
import re
import threading
import time
from rich.cells import cell_len, set_cell_size
from rich.color import ColorType
from rich.console import ConsoleDimensions
from rich.markdown import Heading, Markdown
from rich.markup import escape
from rich.padding import Padding
from rich.style import Style
from rich.text import Text

from textual import events
from textual.app import App
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.theme import Theme
from textual.widget import Widget
from textual.widgets import Input, Static, TextArea

from eustace import core, security, service, toolset, ui

# The light theme. The dark one is ui.theme.THEME; every color the view draws is one of that table's or is looked
# up in it, so a color printed for the dark ground becomes its light counterpart. Each text color keeps a contrast
# of at least 4.5:1 on both of its grounds (tests check this).
LIGHT = {
    "ground": "#f7f6f3", "panel": "#eceae4", "line": "#cdcac2",
    "text": "#33333a", "strong": "#111114", "dim": "#5f5f68",
    "blue": "#1a639f", "cyan": "#0c6672", "green": "#2a6f35", "yellow": "#735800", "red": "#b03226", "magenta": "#74468f",
    "dim_cyan": "#356a72", "dim_green": "#45704c", "dim_yellow": "#6e5d1d", "dim_red": "#9a4a41",
}
# Colors outside the table that are written for the dark ground, and what they become on the light one
_LIGHT_ALSO = {"#27414f": "#c9dff0", "#ffc1c5": "#8a1c24", "#4a1519": "#fbdcde", "#b9f0c0": "#14561f", "#12361a": "#d9f2dc"}
_ANSI_NAMES = ("panel", "red", "green", "yellow", "blue", "magenta", "cyan", "text",
               "dim", "red", "green", "yellow", "blue", "magenta", "cyan", "strong")
_DIMMED = {"cyan": "dim_cyan", "green": "dim_green", "yellow": "dim_yellow", "red": "dim_red"}

LIVE_ITEMS = 160        # prints kept as widgets of their own; older ones are folded into pages of PAGE_ITEMS
PAGE_ITEMS = 80
MAX_PAGES = 40          # the oldest page is forgotten past this (about 3,000 prints back)
RESIZE_SETTLE_SECONDS = 0.2
PREVIEW_SECONDS = 0.1   # a reply being streamed is drawn again at most this often
CLICK_GRACE_SECONDS = 0.4   # a click on a choice in the first moments of a question only highlights it
PASTE_GAP_SECONDS = 0.012   # an Enter this soon after the key before it was pasted, not pressed
MAX_TRANSCRIPT_LINES = 5000
SIDE_PANEL_WIDTH = 32       # the side column's width now: the view sets it as the user drags the edge, and the panel's text is cut to it
SIDE_PANEL_MIN_COLUMNS = 100
SIDE_NOTES_MIN_ROWS = 3     # blank row, heading, and one row: how many rows of notes there are and where to read them
SIDE_TODO_MIN_ROWS = 6      # blank row, heading, and four rows of the user's list, however long the plan above it is
SIDE_WIDTH_RANGE = (SIDE_PANEL_WIDTH, 70)
DROP_SETTLE_SECONDS = 0.15  # a run of keys that stopped this long ago is over: was it a file dropped on the window?
DROP_RUN_KEYS = 3           # a run shorter than this is typing, whatever its speed
MENU_MIN_SIZE = (40, 16)    # a window narrower or shorter than this has no room to give the menu row
PREVIEW_SHARE = 0.45        # of the window's width the side column takes while the preview pane is in it
PREVIEW_MAIN_COLUMNS = 58   # what the conversation keeps beside it, however wide the pane is dragged
PREVIEW_POLL_SECONDS = 1.0  # how often the file in the pane is looked at for a change
TOOL_MARK = "●"        # a detail line that starts with this names an action (eustace/agent/loop.py prints it)


class _Palette:
    """The colors in use: the dark table or the light one, and the lookup from one to the other."""

    def __init__(self, light: bool):
        self.light = light
        self.colors = LIGHT if light else ui.theme.THEME
        self._swap = {**{ui.theme.THEME[k]: LIGHT[k] for k in LIGHT}, **_LIGHT_ALSO} if light else {}
        self._styles: dict = {}

    def tone(self, value: str) -> str:
        return self._swap.get(value.lower(), value)

    def color(self, color, dim: bool = False) -> str | None:
        """A Rich color as the exact color to draw: the console's sixteen named ones become the theme's."""
        if color is None or color.type == ColorType.DEFAULT:
            return None
        if color.type in (ColorType.STANDARD, ColorType.EIGHT_BIT) and color.number is not None and color.number < 16:
            name = _ANSI_NAMES[color.number]
            return self.colors[_DIMMED.get(name, name) if dim else name]
        triplet = color.get_truecolor()
        value = self.tone(f"#{triplet.red:02x}{triplet.green:02x}{triplet.blue:02x}")
        if dim:
            name = next((k for k, v in self.colors.items() if v == value), "")
            return self.colors.get(_DIMMED.get(name, ""), value)
        return value

    def soft(self, style: Style) -> Style:
        """A style Rich produced, in the theme's exact colors ("dim" is a color here: the console ignores it)."""
        key = style
        found = self._styles.get(key)
        if found is None:
            fg = self.color(style.color, bool(style.dim))
            if fg is None and style.dim:
                fg = self.colors["dim"]
            elif fg is None and style.bold:
                fg = self.colors["strong"]   # emphasis is a step brighter than body text, not pure white
            found = self._styles[key] = Style(color=fg, bgcolor=self.color(style.bgcolor), bold=style.bold, italic=style.italic,
                                              underline=style.underline, strike=style.strike, reverse=style.reverse)
        return found

    def named(self, spec: str) -> Style:
        """A style written the way ui.theme._FS_STYLE writes them ("class:bar", "bg:#1f1f23 bold", "fg:#74b4e4")."""
        found = self._styles.get(spec)
        if found is None:
            words = []
            for word in spec.split():
                words += ui.theme._FS_STYLE.get(word[6:], "").split() if word.startswith("class:") else [word]
            fg = bg = None
            flags = {}
            for word in ui.theme._soften_style(" ".join(words)).split():
                if word.startswith("bg:"):
                    bg = self.tone(word[3:])
                elif word.startswith("fg:"):
                    fg = self.tone(word[3:])
                elif word.startswith("#"):
                    fg = self.tone(word)
                elif word in ("bold", "italic", "underline"):
                    flags[word] = True
            found = self._styles[spec] = Style(color=fg, bgcolor=bg, **flags)
        return found


_BLOCKS = re.compile("(█+)")


def _append(out: Text, text: str, style: Style) -> None:
    """Adds text to out. A run of full blocks (a chart's bar) is painted as background cells, so it needs no
    character from the console's font and has no gaps between rows."""
    if "█" not in text or style.color is None:
        out.append(text, style)
        return
    for piece in _BLOCKS.split(text):
        if piece.startswith("█"):
            out.append(" " * len(piece), Style(bgcolor=style.color))
        elif piece:
            out.append(piece, style)


def _fragments_text(fragments, palette: _Palette) -> Text:
    """(style, text) parts, as the view's _bar_text, _hint_text and _side_* methods give them, as text to draw."""
    out = Text(no_wrap=True, overflow="crop", end="")
    for style, text, *_ in fragments:
        _append(out, ui.status._sym(text), palette.named(style))
    return out


class _LeftHeading(Heading):
    """A Markdown heading at the left edge, the first level included (Rich centers them, the first in a box). The
    first two levels are bold in the brightest text color and the rest bold in the accent color; none is
    underlined, which reads as a link."""

    def __rich_console__(self, console, options):
        text = Text(self.text.plain, style="bold" if self.tag in ("h1", "h2") else "bold blue", justify="left")
        if self.tag in ("h1", "h2"):
            yield Text("")
        yield text


def _reply_markdown(renderable):
    """renderable, with any Markdown in it given left-aligned headings."""
    inner = renderable.renderable if isinstance(renderable, Padding) else renderable
    if isinstance(inner, Markdown) and inner.elements.get("heading_open") is not _LeftHeading:
        inner.elements = {**inner.elements, "heading_open": _LeftHeading}
    return renderable


def _draw(parts, width: int, palette: _Palette) -> Text:
    """What Rich prints for parts, each (objects, kwargs), at width, as text in the theme's colors."""
    sink = core.term.Console(file=io.StringIO(), width=max(width, 10), **ui.theme.SCREEN_CONSOLE)
    with sink.capture() as capture:
        for objects, kwargs in parts:
            sink.print(*objects, **kwargs)
    printed = ui.status._sym(capture.get().replace("\r", ""))
    raw = Text.from_ansi(printed[:-1] if printed.endswith("\n") else printed)
    out, at, plain = Text(no_wrap=True, overflow="crop", end=""), 0, raw.plain
    plain_style = Style()
    for span in raw.spans:
        if span.start > at:
            out.append(plain[at:span.start], plain_style)
        _append(out, plain[span.start:span.end], palette.soft(span.style if isinstance(span.style, Style) else Style.parse(str(span.style))))
        at = max(at, span.end)
    out.append(plain[at:], plain_style)
    return out


def _names_action(objects) -> bool:
    """Whether a detail print is the line that names an action (it starts with TOOL_MARK)."""
    if not objects or not isinstance(objects[0], str):
        return False
    try:
        return Text.from_markup(objects[0]).plain.lstrip().startswith(TOOL_MARK)
    except Exception:
        return False


class _Item:
    """One thing in the conversation: usually one print. kind is "plain", "detail" (shows only with the details
    on), "tool" (an action's line, with its detail lines under it once it is clicked), "page" (many older
    prints as one), or "starter" (a request to start from: a click puts fill in the box) under its "lead" line.
    Each part is (objects, kwargs, whether it is a detail)."""

    def __init__(self, kind: str, parts: list, fill: str = ""):
        self.kind, self.parts, self.fill = kind, parts, fill
        self.unfinished = False    # the last print ended in the middle of a line: the next one carries it on
        self.open = False          # a tool line that was clicked
        self.version = 0
        self.widget = None
        self._drawn: tuple | None = None

    def shown(self, details: bool) -> list:
        return [(objects, kwargs) for objects, kwargs, detail in self.parts if details or self.open or not detail]

    def text(self, width: int, details: bool, palette: _Palette, hold: bool = False) -> Text:
        key = (width, details or self.open, self.version, palette)
        if self._drawn is None or (self._drawn[0] != key and not (hold and self._drawn[0][1:] == key[1:])):
            try:
                self._drawn = (key, _draw(self.shown(details), width, palette))
            except Exception as e:   # one print that fails to draw must not take the conversation with it
                self._drawn = (key, Text(f" (this part could not be drawn: {type(e).__name__}) ", style=palette.named("class:bad")))
        return self._drawn[1]


class _Wake(Message):
    """Posted by the worker thread: something waits in the view's queue."""


class _Entry(Widget):
    """An item of the conversation on the screen. Its text is drawn by Rich at exactly the width it has."""

    DEFAULT_CSS = "_Entry { height: auto; }"

    def __init__(self, view, item: _Item):
        super().__init__(classes=item.kind)
        self.view, self.item = view, item

    def _text(self, width: int) -> Text:
        return self.item.text(max(width - 1, 10), self.view.details, self.view.palette, self.view._holding)

    def get_content_height(self, container, viewport, width: int) -> int:
        return max(self._text(width).plain.count("\n") + 1, 1)

    def render(self) -> Text:
        return self._text(self.size.width or self.view.body_size()[0] + 1)

    def on_click(self, event: events.Click) -> None:
        if self.item.kind == "starter":
            self.view._ui_fill(self.item.fill)
        elif self.item.kind == "tool" and len(self.item.parts) > 1 and not self.screen.get_selected_text():
            self.item.open = not self.item.open
            self.refresh(layout=True)


class _Preview(Widget):
    """The reply as far as it has arrived, drawn as it will be printed."""

    DEFAULT_CSS = "_Preview { height: auto; display: none; }"

    def __init__(self, view):
        super().__init__(id="preview")
        self.view, self.source = view, ""
        self._drawn: tuple | None = None

    def _text(self, width: int) -> Text:
        key = (width, self.source, self.view.palette)
        if self._drawn is None or self._drawn[0] != key:
            body = Padding(_reply_markdown(Markdown(self.source, hyperlinks=False)), (0, 2, 0, 2))
            try:
                self._drawn = (key, _draw([((), {}), ((body,), {})], max(width - 1, 10), self.view.palette))
            except Exception:
                self._drawn = (key, Text("\n  " + self.source))
        return self._drawn[1]

    def get_content_height(self, container, viewport, width: int) -> int:
        return self._text(width).plain.count("\n") + 1

    def render(self) -> Text:
        return self._text(self.size.width or 80)


class _Section(Static):
    """A part of the side panel under its heading. A click on the heading folds it."""

    def __init__(self, view, name: str):
        super().__init__(id=f"side-{name}", classes="section")
        self.view, self.part, self.folded, self.heading_row = view, name, False, 1

    def on_click(self, event: events.Click) -> None:
        event.stop()
        if event.y == self.heading_row:
            self.folded = not self.folded
            self.view._ui_refresh()
        elif self.part == "todos" and not self.folded:
            self.view._ui_todo_click(event.y - self.heading_row - 1)


class _PreviewPane(Widget):
    """The preview pane, at the top of the side column: the workbook, deck or document Eustace is working on. What
    it shows, and what a click on it does, is decided in eustace/ui/preview.py; this widget puts those rows on the
    screen in the theme's colors. The wheel scrolls a sheet (with Shift, sideways) and turns a deck's slides."""

    DEFAULT_CSS = "_PreviewPane { height: 12; display: none; background: $background; }"

    def __init__(self, view):
        super().__init__(id="pane")
        self.view = view

    def render(self) -> Text:
        out, soft = Text(no_wrap=True, overflow="crop", end=""), self.view.palette.soft
        try:
            rows = ui.preview.PANE.draw(self.size.width, self.size.height)
        except Exception as e:   # a file that cannot be drawn must not take the view with it
            rows = [Text(f" (the preview could not be drawn: {type(e).__name__}) ", style=self.view.palette.named("class:bad"))]
        for n, row in enumerate(rows):
            if n:
                out.append("\n")
            for segment in row.render(self.app.console):
                if segment.text and segment.text != "\n":
                    out.append(ui.status._sym(segment.text), soft(segment.style or Style()))
        return out

    def _moved(self, event) -> None:
        event.stop()
        self.view._ui_refresh()

    def on_click(self, event: events.Click) -> None:
        ui.preview.PANE.click(event.x, event.y)
        self._moved(event)

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        ui.preview.PANE.scroll(right=3) if event.shift else ui.preview.PANE.scroll(down=3)
        self._moved(event)

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        ui.preview.PANE.scroll(right=-3) if event.shift else ui.preview.PANE.scroll(down=-3)
        self._moved(event)


class _Divider(Static):
    """The line between the conversation and the side panel. Dragging it makes the panel wider or narrower; a
    double click puts it back. While it is dragged only the line moves: the conversation is drawn again once, when
    it is let go, because drawing it again at every step is slow in the classic console."""

    def __init__(self, view):
        super().__init__("", id="divider")
        self.view, self._from = view, None

    def on_mouse_down(self, event: events.MouseDown) -> None:
        self.capture_mouse()
        self._from = event.screen_x
        self.add_class("held")
        event.stop()

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if self._from is not None:
            low, high = self.view._side_width_limits()
            now = self.view.side_width
            wanted = max(low, min(now - (event.screen_x - self._from), high))
            self.styles.offset = (now - wanted, 0)

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if self._from is None:
            return
        moved = event.screen_x - self._from
        self._from = None
        self.release_mouse()
        self.remove_class("held")
        self.styles.offset = (0, 0)
        if moved:
            self.view._ui_set_side_width(self.view.side_width - moved, keep=True)
        event.stop()

    def on_click(self, event: events.Click) -> None:
        if event.chain == 2:
            self.view._ui_reset_side_width()


class _MenuItem(Static):
    """One word of the menu row under the top row. A click runs its command, as if it had been typed and sent."""

    def __init__(self, view, long: str, short: str, command: str):
        super().__init__(long, classes="menu-item")
        self.view, self.names, self.command = view, (long, short), command

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.view._ui_menu(self.command)


class _Attached(Static):
    """The files dragged in for the next message, by name, above the box. A click on a name takes it out."""

    def __init__(self, view):
        super().__init__(id="attached")
        self.view, self._spans, self._drawn = view, [], None

    def draw(self) -> None:
        paths, palette = self.view.attached, self.view.palette
        if self._drawn == (tuple(paths), palette):
            return
        self._drawn, self._spans = (tuple(paths), palette), []
        out = Text(no_wrap=True, overflow="ellipsis", end="")
        out.append(" With ", palette.named("class:hint"))
        for path in paths:
            start = out.cell_len
            out.append(_dropped_name(path), palette.named("class:key"))
            out.append(ui.status._sym(" ×"), palette.named("class:hint"))
            self._spans.append((start, out.cell_len))
            out.append("   ")
        out.append("click a name to take it out", palette.named("class:hint"))
        self.update(out)

    def on_click(self, event: events.Click) -> None:
        event.stop()
        for index, (start, end) in enumerate(self._spans):
            if start <= event.x < end and index < len(self.view.attached):
                del self.view.attached[index]
                break
        self.view._ui_refresh()


def _dropped_name(path: str) -> str:
    """A dropped file's name as the row above the box shows it (a folder's ends in a slash)."""
    name = os.path.basename(path.rstrip("\\/")) or path
    return security.paths._visible_controls(name) + (os.sep if os.path.isdir(path) else "")


class _Choice(Static):
    """One answer of a question."""

    def __init__(self, card, index: int, label: str):
        number = f"{index + 1} " if index < 9 else ""
        super().__init__(Text(f"{number}{label}", end=""), classes="choice")
        self.card, self.index = card, index

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.card.clicked(self.index)


class _Card(Vertical):
    """A question from Eustace and its answers. Up/Down (or Left/Right) or an answer's number highlights one and
    Enter takes it; a click takes one at once. Nothing is highlighted at first, so a stray Enter chooses nothing,
    and a click in the first moments only highlights: the question may have appeared under the pointer."""

    def __init__(self, view):
        super().__init__(id="card")
        self.view, self.request, self.since = view, {}, 0.0

    def compose(self):
        yield Static(id="card-question")
        yield VerticalScroll(id="card-choices", can_focus=False)
        yield Static(id="card-notes")

    async def ask(self, request: dict) -> None:
        self.request, self.since = request, time.monotonic()
        options, room = request["options"], self.view.body_size()[0] - 6
        self.query_one("#card-question", Static).update(Text(request.get("question", ""), end=""))
        choices = self.query_one("#card-choices")
        await choices.remove_children()
        across = sum(cell_len(label) + (2 if i < 9 else 0) + 4 for i, (_, label) in enumerate(options))
        choices.set_class(len(options) <= 4 and across <= room and not request.get("notes"), "across")
        await choices.mount_all([_Choice(self, i, label) for i, (_, label) in enumerate(options)])
        self.draw()

    def draw(self) -> None:
        index, options = self.request.get("index"), self.request.get("options", [])
        for choice in self.query(_Choice):
            choice.set_class(choice.index == index, "current")
            if choice.index == index:
                choice.scroll_visible(animate=False)
        notes = self.query_one("#card-notes", Static)
        rows = ui.widgets._menu_note_rows(self.request.get("notes"), options, index, self.view.body_size()[0] - 8)
        notes.display = bool(rows)
        notes.update(Text("\n".join(rows), end=""))

    def move(self, step: int) -> None:
        count, index = len(self.request["options"]), self.request["index"]
        self.request["index"] = (count - 1 if step < 0 else 0) if index is None else (index + step) % count
        self.draw()

    def clicked(self, index: int) -> None:
        if self.view.mode != "menu":
            return
        if time.monotonic() - self.since < CLICK_GRACE_SECONDS and self.request.get("index") != index:
            self.request["index"] = index
            self.draw()
        else:
            self.view._ui_finish(self.request["options"][index][0])

    def key(self, event: events.Key) -> bool:
        request, key = self.request, event.key
        if key in ("up", "left"):
            self.move(-1)
        elif key in ("down", "right", "tab"):
            self.move(1)
        elif event.character and event.character.isdigit() and 1 <= int(event.character) <= min(len(request["options"]), 9):
            request["index"] = int(event.character) - 1
            self.draw()
        elif key == "enter":
            if request["index"] is not None:   # nothing is highlighted at first: a stray Enter cannot choose
                self.view._ui_finish(request["options"][request["index"]][0])
        elif key == "escape":
            self.view._ui_finish(None)
        elif key == "v" and request.get("allow_view"):
            self.view._ui_finish("view")
        else:
            return False
        return True


class _Suggest(Static):
    """What the typed text can be completed to (commands after a slash, files after an @), above the box."""

    ROWS = 8

    def __init__(self, view):
        super().__init__(id="suggest")
        self.view, self.items, self.index = view, [], None
        self._first = 0

    def offer(self, items: list) -> None:
        self.items, self.index = items, None
        self.display = bool(items)
        self.draw()

    def draw(self) -> None:
        current = -1 if self.index is None else self.index
        self._first = first = max(0, min(current - self.ROWS + 1, len(self.items) - self.ROWS))
        width = max((cell_len(value) for value, _, _ in self.items), default=0)
        palette, out = self.view.palette, Text(no_wrap=True, overflow="ellipsis", end="")
        for i, (value, _, about) in enumerate(self.items[first:first + self.ROWS], start=first):
            chosen = i == current
            out.append(f" {value}{' ' * (width - cell_len(value))}  ", palette.named("class:pick.current" if chosen else ""))
            out.append(f"{about} \n", palette.named("class:pick.current" if chosen else "class:pick.meta"))
        out.append(" Up/Down to move · Tab to complete · Enter to choose", palette.named("class:status"))
        self.update(out)

    def move(self, step: int) -> None:
        if self.items:
            self.index = (0 if step > 0 else len(self.items) - 1) if self.index is None else (self.index + step) % len(self.items)
            self.draw()

    def on_click(self, event: events.Click) -> None:
        event.stop()
        row = self._first + event.y
        if 0 <= event.y < self.ROWS and row < len(self.items):
            self.view.composer.complete(self.items[row])


class _History:
    """What was sent before, for Up and Down in the box. The file is ~/.eustace/history, in the format it has
    had since Eustace's first full-screen view: a blank line, a line with the time after a #, then the message with a +
    before each of its lines."""

    def __init__(self, path: str):
        self.path, self.entries = path, []
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                entry: list[str] = []
                for line in f:
                    if line.startswith("+"):
                        entry.append(line[1:].rstrip("\n"))
                    elif entry:
                        self.entries.append("\n".join(entry))
                        entry = []
                if entry:
                    self.entries.append("\n".join(entry))
        except OSError:
            pass
        self.entries = self.entries[-1000:]

    def add(self, text: str) -> None:
        if self.entries and self.entries[-1] == text:
            return
        self.entries.append(text)
        try:
            with open(self.path, "a", encoding="utf-8", newline="\n") as f:
                f.write(f"\n# {datetime.datetime.now()}\n" + "".join(f"+{line}\n" for line in text.split("\n")))
        except OSError:
            pass   # the message is still sent; it just cannot be brought back with Up next time


class _Box:
    """The typing box as _paste_clipboard and the key row know one: its text, and a way to put text in at the cursor."""

    def __init__(self, read, insert):
        self._read, self.insert_text = read, insert

    @property
    def text(self) -> str:
        return self._read()


class _Composer(TextArea):
    """Where the user types. Enter sends; Ctrl+J, or a backslash before Enter, starts a new line (a console cannot
    tell Shift+Enter from Enter)."""

    def __init__(self, view):
        super().__init__(id="composer", show_line_numbers=False, soft_wrap=True, highlight_cursor_line=False,
                         placeholder="Ask Eustace, or type / for commands")
        self.view = view
        self.sent = _History(os.path.join(core.env.EUSTACE_HOME, "history"))
        self._at: int | None = None     # which earlier message is in the box (None: what is being typed)
        self._draft = ""
        self._last_key = (0.0, False)   # when the key before this one came, and whether it typed something
        self._run: list | None = None   # [where a run of quick keys began, how many it has]: a dropped file is typed that way
        self._run_timer = None

    def before_cursor(self) -> str:
        return self.get_text_range((0, 0), self.cursor_location)

    def put(self, text: str) -> None:
        self.text = text
        self.move_cursor(self.document.end)

    def complete(self, item) -> None:
        value, start, _ = item
        row, column = self.cursor_location
        self.replace(value, (row, max(column + start, 0)), (row, column))
        self.focus()

    def suggest(self) -> None:
        typed = self.before_cursor()
        try:
            items = ui.widgets._completions_for(typed) if self.view.mode in ("input", "busy") else []
        except Exception:
            items = []
        if len(items) == 1 and typed.endswith(items[0][0]):
            items = []   # already typed in full
        self.view.suggest.offer(items)

    def _recall(self, step: int) -> bool:
        entries = self.sent.entries
        at = len(entries) if self._at is None else self._at
        to = at + step
        if not 0 <= to <= len(entries) or (self._at is None and step > 0):
            return False
        if self._at is None:
            self._draft = self.text
        self._at = None if to == len(entries) else to
        self.put(self._draft if self._at is None else entries[to])
        return True

    def paste(self, text: str) -> None:
        """Puts pasted text in the box, unless it is nothing but the path of a file: that is a file handed over."""
        if not self._take_dropped(text):
            self.insert(text)

    def _take_dropped(self, text: str, start=None, end=None, whole: bool = True) -> bool:
        """Whether text is a dropped file (or several). It then goes above the box by name, and what the console
        typed of it into the box, from start to end, is taken out again. whole: text is known to be complete.
        Text still being typed may be the start of a longer path, and the start of a path is a folder that exists
        (C:\\Users\\), so there a folder counts only once the quote that closes its path has come."""
        try:
            paths = ui.widgets.dropped_paths(text)
        except Exception:
            paths = []
        if not paths or (not whole and not text.rstrip().endswith('"') and any(os.path.isdir(path) for path in paths)):
            return False
        if start is not None:
            self.replace("", start, end)
        self.view._ui_attach(paths)
        return True

    def _note_key(self, event: events.Key, quick: bool) -> None:
        """Follows runs of keys that come faster than anyone types. When one stops, what it typed is looked at."""
        if not event.is_printable:
            self._run = None
            return
        if self._run is None or not quick:
            self._run = [self.cursor_location, 0]
        self._run[1] += 1
        if self._run[1] >= DROP_RUN_KEYS:
            if self._run_timer is not None:
                self._run_timer.stop()
            self._run_timer = self.set_timer(DROP_SETTLE_SECONDS, self._run_over)

    def _run_over(self) -> None:
        """A run of quick keys has paused. If what it typed is a file's path, the file is taken. If not, the run
        stays open: on a slow PC the pause can fall in the middle of a path, and the keys still to come join it.
        (A folder dropped by itself, with no space in its path, therefore stays in the box as its path.)"""
        self._run_timer = None
        run, end = self._run, self.cursor_location
        if run is None or not run[0] < end or run[0][0] != end[0]:
            return
        typed = self.get_text_range(run[0], end)
        start = (run[0][0], run[0][1] + len(typed) - len(typed.lstrip()))   # a space typed just before is not part of it
        if self._take_dropped(typed, start, end, whole=False):
            self._run = None

    def _send(self) -> None:
        view, text = self.view, self.text
        if text.endswith("\\") and self.cursor_location == self.document.end:
            self.put(text[:-1] + "\n")
            return
        if not text.strip():
            if view.attached:
                view._flash = f"Say what to do with {_dropped_name(view.attached[-1])}, then press Enter."
            return
        if view.attached:
            # after a command the paths are its own words (/summarize "C:\a.pdf"); a request carries them in a line of their own
            command = text.lstrip().startswith("/") and "\n" not in text.strip()
            text = (text.rstrip() + "".join(f' "{path}"' for path in view.attached) if command
                    else ui.widgets.with_dropped(text.rstrip(), view.attached))
            security.paths.note_dropped(view.attached)
            view.attached = []
        self.sent.add(text)
        self._at, self._draft = None, ""
        self.text = ""
        view._ui_scroll_end()
        if view.mode == "busy":
            view.queued.append(text)
            view._ui_refresh()
            return
        view.started = view.started or not text.lstrip().startswith("/")
        if view.started:
            view._ui_started()
        view._ui_finish(text)

    async def _on_key(self, event: events.Key) -> None:
        view, key, suggest = self.view, event.key, self.view.suggest
        pasted = event.time - self._last_key[0] < PASTE_GAP_SECONDS and self._last_key[1]
        self._note_key(event, event.time - self._last_key[0] < PASTE_GAP_SECONDS)
        self._last_key = (event.time, bool(event.is_printable or key == "enter"))
        handled = True
        if view.mode not in ("input", "busy"):   # a question is open and the focus was left here: its keys are the question's
            event.stop()
            event.prevent_default()
            self.app.on_key(event)
            return
        view._flash = ""
        if key == "escape" and view.mode == "busy":
            view._abort = True   # stopping never waits on the list of suggestions
        elif suggest.display and key in ("up", "down"):
            suggest.move(-1 if key == "up" else 1)
        elif suggest.display and key == "tab":
            self.complete(suggest.items[suggest.index or 0])
        elif suggest.display and key == "shift+tab":
            suggest.move(-1)
        elif suggest.display and key == "enter" and suggest.index is not None and not pasted:
            self.complete(suggest.items[suggest.index])
        elif suggest.display and key == "escape":
            suggest.offer([])
        elif key == "enter" and not pasted:
            self._send()
        elif key in ("enter", "ctrl+j", "alt+enter", "shift+enter"):
            self.insert("\n")
        elif key == "tab":
            self.suggest()
            if suggest.items:
                suggest.move(1)
        elif key == "shift+tab":
            if view.mode == "input" and not security.permissions.set_permission_mode(
                    "default" if security.permissions.PERMISSION_MODE == "auto" else "auto"):
                view._flash = security.permissions.ELEVATED_AUTO_REFUSAL
        elif key == "ctrl+d":
            if self.text:
                self.action_delete_right()
            elif view.mode == "input":
                view._ui_finish(EOFError())
        elif key == "ctrl+v":
            view._flash = _paste_clipboard(view.input_buf)
        elif key == "backspace" and not self.text and view.attached:
            view.attached.pop()
        elif key in ("up", "down") and view.mode == "busy" and not self.text:
            view.scroll_by(1 if key == "up" else -1)
        elif key in ("home", "end") and view.mode == "busy" and not self.text:
            view.scroll_by(MAX_TRANSCRIPT_LINES * 4) if key == "home" else view._ui_scroll_end()
        elif key == "up" and self.cursor_location[0] == 0 and self._recall(-1):
            pass
        elif key == "down" and self.cursor_location[0] == self.document.line_count - 1 and self._recall(1):
            pass
        else:
            handled = False
        if handled:
            event.stop()
            event.prevent_default()
            view._ui_refresh()
        else:
            await super()._on_key(event)

    async def _on_paste(self, event: events.Paste) -> None:
        """Text the terminal pastes itself (Windows Terminal, Ctrl+Shift+V): only ever text in the box."""
        event.stop()
        event.prevent_default()
        pasted = "".join(c for c in event.text.replace("\r\n", "\n").replace("\r", "\n") if c in "\n\t" or (ord(c) >= 32 and ord(c) != 127))
        if len(pasted) > MAX_PASTE_CHARS:
            pasted = pasted[:MAX_PASTE_CHARS]
            self.view._flash = f"Pasted the first {MAX_PASTE_CHARS:,} characters. For anything longer, save it as a file and name the file."
        self.paste(pasted)
        self.view._ui_refresh()


def _textual_theme(name: str, colors: dict, dark: bool) -> Theme:
    return Theme(name=name, dark=dark, primary=colors["blue"], secondary=colors["cyan"], accent=colors["magenta"],
                 foreground=colors["text"], background=colors["ground"], surface=colors["panel"], panel=colors["panel"],
                 success=colors["green"], warning=colors["yellow"], error=colors["red"],
                 variables={"eu-dim": colors["dim"], "eu-strong": colors["strong"], "eu-line": colors["line"],
                            "block-cursor-background": colors["blue"], "block-cursor-foreground": colors["ground"],
                            "block-cursor-text-style": "none",
                            "scrollbar": colors["line"], "scrollbar-hover": colors["dim"], "scrollbar-active": colors["blue"],
                            "scrollbar-background": colors["ground"], "scrollbar-background-hover": colors["ground"],
                            "scrollbar-background-active": colors["ground"], "scrollbar-corner-color": colors["ground"],
                            "input-cursor-background": colors["blue"], "input-cursor-foreground": colors["ground"],
                            "input-selection-background": colors["blue"] + "55"})


class _ViewApp(App):
    """The Textual application: the window's parts and the keys. What they show and what the keys do is decided
    in _TextualView."""

    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("ctrl+c", "interrupt", priority=True, show=False),
        Binding("ctrl+q", "nothing", priority=True, show=False),   # Textual's own "quit": leaving is /exit or Ctrl+D
        Binding("ctrl+o", "details", priority=True, show=False),
        Binding("ctrl+b", "side", priority=True, show=False),
        Binding("ctrl+t", "theme", priority=True, show=False),
        Binding("ctrl+p", "preview", priority=True, show=False),
        Binding("alt+left", "pane(-1, 0)", priority=True, show=False),
        Binding("alt+right", "pane(1, 0)", priority=True, show=False),
        Binding("alt+up", "pane(0, -1)", priority=True, show=False),
        Binding("alt+down", "pane(0, 1)", priority=True, show=False),
        Binding("pageup", "scroll(1, True)", priority=True, show=False),
        Binding("pagedown", "scroll(-1, True)", priority=True, show=False),
        Binding("ctrl+up", "scroll(1, False)", priority=True, show=False),
        Binding("ctrl+down", "scroll(-1, False)", priority=True, show=False),
        Binding("ctrl+home", "scroll_to(True)", priority=True, show=False),
        Binding("ctrl+end", "scroll_to(False)", priority=True, show=False),
    ]
    CSS = """
    Screen { background: $background; color: $foreground; layout: vertical; }
    #il5, #bar, #status, #hints, #suggest, .section { text-wrap: nowrap; text-overflow: clip; }
    #il5 { height: 1; display: none; }
    #bar { height: 1; background: $surface; }
    #menu { height: 1; display: none; }
    .menu-item { width: auto; padding: 0 1; margin: 0 1 0 0; color: $primary; text-wrap: nowrap; }
    .menu-item:hover { background: $primary; color: $background; text-style: bold; }
    #body { height: 1fr; }
    #main { width: 1fr; }
    #transcript { height: 1fr; padding: 0 0 0 0; scrollbar-size-vertical: 1; }
    _Entry.tool:hover { background: $surface; }
    _Entry.starter:hover { background: $surface; text-style: bold; }
    #status { height: 1; display: none; }
    #queued { height: auto; display: none; }
    #suggest { height: auto; margin: 0 1; background: $surface; display: none; }
    #attached { height: 1; margin: 0 1; display: none; text-wrap: nowrap; text-overflow: ellipsis; }
    #compose { height: auto; margin: 0 0; background: $surface; border: round $eu-line; padding: 0 1; }
    #compose:focus-within { border: round $primary; }
    #prompt, #line-prompt { width: auto; color: $primary; text-style: bold; }
    _Composer { height: auto; max-height: 8; border: none; padding: 0; background: $surface; }
    _Composer:focus { border: none; }
    _Composer .text-area--cursor-line { background: $surface; }
    #line-ask { height: auto; background: $surface; border: round $primary; padding: 0 1; display: none; }
    #line { border: none; height: 1; padding: 0; background: $surface; }
    #line:focus { border: none; }
    #card { height: auto; border: round $primary; padding: 0 1; display: none; }
    #card-question { color: $eu-strong; text-style: bold; height: auto; margin: 0 0 1 0; }
    #card-choices { height: auto; max-height: 10; scrollbar-size-vertical: 1; }
    #card-choices.across { layout: horizontal; height: 1; }
    .choice { height: auto; padding: 0 1; }
    .across .choice { width: auto; margin: 0 2 0 0; background: $surface; }
    .choice:hover { background: $primary 25%; }
    .choice.current { background: $primary; color: $background; text-style: bold; }
    #card-notes { color: $eu-dim; height: auto; margin: 1 0 0 2; display: none; }
    #divider { width: 1; height: 1fr; background: $surface; }
    #divider:hover, #divider.held { background: $primary; }
    #side { width: 32; background: $surface; scrollbar-size-vertical: 0; }
    .section { height: auto; }
    #hints { height: 1; }
    """

    def __init__(self, view):
        super().__init__()
        self.view = view
        self.register_theme(_textual_theme("eustace", ui.theme.THEME, True))
        self.register_theme(_textual_theme("eustace-light", LIGHT, False))
        self.theme = "eustace-light" if view.palette.light else "eustace"

    def get_theme_variable_defaults(self) -> dict[str, str]:
        return {"eu-dim": ui.theme.THEME["dim"], "eu-strong": ui.theme.THEME["strong"], "eu-line": ui.theme.THEME["line"]}

    def compose(self):
        view = self.view
        yield Static(id="il5")
        yield Static(id="bar")
        with Horizontal(id="menu"):
            for long, short, command in ui.tips.MENU:
                yield _MenuItem(view, long, short, command)
        with Horizontal(id="body"):
            with Vertical(id="main"):
                with VerticalScroll(id="transcript", can_focus=False):
                    yield _Preview(view)
                yield Static(id="status")
                yield Static(id="queued")
                yield _Card(view)
                yield _Suggest(view)
                yield _Attached(view)
                with Horizontal(id="compose"):
                    yield Static(ui.status._sym("❯ "), id="prompt")
                    yield _Composer(view)
                with Horizontal(id="line-ask"):
                    yield Static("> ", id="line-prompt")
                    yield Input(id="line")
            yield _Divider(view)
            with VerticalScroll(id="side", can_focus=False):
                yield _PreviewPane(view)
                for name in ("progress", "notes", "files", "todos"):
                    yield _Section(view, name)
        yield Static(id="hints")

    def on_mount(self) -> None:
        self.view._ui_mounted()

    def on__wake(self, message: _Wake) -> None:
        self.view._ui_drain()

    def on_resize(self, event: events.Resize) -> None:
        self.view._ui_resized()

    def on_print(self, event: events.Print) -> None:
        self.view._stray.write(event.text)   # what a library writes to stderr goes to the log, never over the view

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        self.view.composer.suggest()
        self.view._ui_refresh()

    def on_text_area_selection_changed(self, event: TextArea.SelectionChanged) -> None:
        if self.view.suggest.display:
            self.view.composer.suggest()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if self.view.mode == "line":
            text, event.input.value = event.value.strip(), ""
            self.view._ui_finish(text)

    def on_key(self, event: events.Key) -> None:
        """Keys nothing in focus took: a question's keys, and typing after a click somewhere moved the focus."""
        view = self.view
        if view.mode == "menu":
            if view.card.key(event):
                event.stop()
                view._ui_refresh()
        elif view.mode == "line":
            if event.key == "escape":
                view.line.value = ""
                view._ui_finish("")
            elif event.key == "ctrl+v":
                view._flash = _paste_clipboard(view.line_buf, one_line=True)
                view._ui_refresh()
            elif self.focused is not view.line:
                view.line.focus()
        elif self.focused is not view.composer:
            view.composer.focus()
            if event.key == "escape" and view.mode == "busy":
                view._abort = True
            elif event.is_printable and event.character:
                view.composer.insert(event.character)

    def on_click(self, event: events.Click) -> None:
        view = self.view
        if view.mode in ("input", "busy") and self.focused is not view.composer:
            view.composer.focus()

    def on_mouse_down(self, event: events.MouseDown) -> None:
        """The right button does what it does in the classic console: copies what is selected, or else pastes."""
        if event.button == 3:
            if not self.view._ui_copy_selection() and self.view.mode in ("input", "busy"):
                self.view._flash = _paste_clipboard(self.view.input_buf)
            self.view._ui_refresh()

    def copy_to_clipboard(self, text: str) -> None:
        """Textual copies through the terminal (OSC 52), which Windows Terminal honors and the classic console
        does not, so the text also goes to the clipboard directly."""
        super().copy_to_clipboard(text)
        try:
            toolset.desktop._set_clipboard_text(text)
        except Exception:
            pass

    def action_nothing(self) -> None:
        pass

    def action_interrupt(self) -> None:
        if not self.view._ui_copy_selection():
            self.view._ui_ctrl_c()
        self.view._ui_refresh()

    def action_details(self) -> None:
        self.view._ui_set_details(not self.view.details)

    def action_side(self) -> None:
        self.view.side = not self.view.side
        self.view._ui_refresh()

    def action_preview(self) -> None:
        self.view._ui_toggle_preview()

    def action_pane(self, tab: int, rows: int) -> None:
        """Alt+Left/Right: the sheet or slide before or after. Alt+Up/Down: half a pane up or down."""
        if self.view._preview_up():
            pane = ui.preview.PANE
            pane.step(tab) if tab else pane.scroll(down=rows * max(self.view._part("#pane").size.height // 2, 3))
            self.view._ui_refresh()

    def action_theme(self) -> None:
        self.view._ui_set_light(not self.view.palette.light, keep=True)

    def action_scroll(self, direction: int, page: bool) -> None:
        self.view.scroll_by(direction * (max(self.view.transcript.size.height - 2, 1) if page else 1))

    def action_scroll_to(self, oldest: bool) -> None:
        self.view.scroll_by(MAX_TRANSCRIPT_LINES * 4) if oldest else self.view._ui_scroll_end()


class _NoRoom(Exception):
    """The preview pane has the whole side column: the panel's parts are not drawn."""


_Size = collections.namedtuple("_Size", "columns rows")


WHEEL_LINES = 3   # lines one notch of the mouse wheel moves the conversation


def mouse_wanted() -> bool:
    """config.json "mouse": false turns the mouse off in the full-screen view. With it on, the wheel scrolls and a
    click picks a choice, but the classic console no longer selects text by dragging (Windows Terminal still does
    with Shift held); /copy puts the last reply on the clipboard either way."""
    value = core.config._read_config().get("mouse", True)
    return not (value is False or value == 0 or str(value).strip().lower() in ("false", "off", "no"))


MAX_PASTE_CHARS = 100_000


def _paste_clipboard(buf, one_line: bool = False) -> str:
    """Ctrl+V: puts the clipboard's text into buf at the cursor. The old console window hands Ctrl+V to the
    program instead of pasting, so Eustace reads the clipboard itself. Returns a note for the key row ("" if
    there is nothing to say). Pasted text is only ever text in the box: nothing is sent until Enter."""
    try:
        raw = toolset.desktop._clipboard_text_raw()
    except Exception:
        raw = None
    if raw is None:
        return "Could not read the clipboard. Try again, or right-click to paste."
    pasted = raw.replace("\r\n", "\n").replace("\r", "\n")
    pasted = "".join(c for c in pasted if c in "\n\t" or (ord(c) >= 32 and ord(c) != 127))
    if one_line:
        pasted = " ".join(pasted.split())
    if not pasted.strip():
        return "There is no text on the clipboard to paste."
    note = ""
    if len(pasted) > MAX_PASTE_CHARS:
        pasted = pasted[:MAX_PASTE_CHARS]
        note = f"Pasted the first {MAX_PASTE_CHARS:,} characters. For anything longer, save it as a file and name the file."
    buf.insert_text(pasted)
    return note


def view_theme() -> str:
    """config.json "theme": "light" for the light theme; anything else is the dark one."""
    value = core.config._read_config().get("theme", "soft")
    return "light" if isinstance(value, str) and value.strip().lower() == "light" else "dark"


def menu_wanted() -> bool:
    """config.json "menu": false takes away the row of words under the top row (New conversation, Undo, ...)."""
    return core.config._read_config().get("menu", True) is not False


class _TextualView(ui.view.View):
    """The full-screen view. Methods named ask_*/read_input/check_abort and the other methods of View are called
    from the worker thread; everything prefixed _ui_ runs on the view's own (main) thread."""

    preview = True

    help_keys = (("Ctrl+J, or \\ at the end", "Add a line"),
                 ("Drag across text, then Ctrl+C", "Copy it (the right button copies too, and pastes when nothing is selected)"),
                 ("Click", "An action's line shows its details, a side panel heading folds it, an item of your list ticks it"),
                 ("Click a word under the top row", "New conversation, Earlier conversations, Undo and the rest, without typing"),
                 ("Drag a file onto the window", "Its name goes above the box: say what to do with it (a click on the name takes it out)"),
                 ("Drag the side panel's edge", "Make it wider or narrower (a double click puts it back)"),
                 ("Ctrl+T", "Light or dark colors"),
                 ("Ctrl+P", "Show or hide the preview of the file Eustace is working on"),
                 ("Wheel over the preview", "Scroll the sheet (with Shift, sideways) or turn the slides; Alt+arrows do the same"))

    @classmethod
    def available(cls) -> bool:
        return True   # this module loaded, so Textual did

    def __init__(self):
        view = self

        class ViewConsole(core.term.Console):
            """Prints into the conversation. It is always as wide as the conversation area is right now, so what
            measures itself against the console (a diff, a chart) fits the place it will be shown in."""
            @property
            def size(self):
                return ConsoleDimensions(*view.body_size())

            @size.setter
            def size(self, value):
                pass

            def print(self, *objects, **kwargs):
                view._printed(objects, kwargs, False)

        self.console = ViewConsole(file=io.StringIO(), **ui.theme.SCREEN_CONSOLE)
        self.palette = _Palette(view_theme() == "light")
        self.mouse = mouse_wanted()
        self.mode = "busy"          # busy | input | menu | line
        self.details = False
        self.side = True            # Ctrl+B hides or shows the side panel
        self.panel_width = self._saved_side_width()    # the side column's width without the preview pane in it
        self.preview_width = self._saved_preview_width()   # and with it (None: a share of the window)
        self._applied_width = None
        self._fed = self._watched = self._pane_drawn = None
        self.started = False        # set by the first message sent
        self.menu = self.mouse and menu_wanted()   # the row of words to click, under the top row
        self.attached: list[str] = []   # files dragged in for the next message (the view's thread only)
        self._offered: list[str] = []   # the requests to start from that are on the screen
        self.scroll = 0             # rows scrolled back from the newest, as far as the key row needs to know
        self.status: str | None = None
        self.frame = 0
        self.preview = ""
        self.closed = False
        self.error: BaseException | None = None
        self.queued: collections.deque[str] = collections.deque()   # sent while Eustace worked, not yet taken
        self.items: list[_Item] = []
        self._lock = threading.RLock()
        self._todo: collections.deque = collections.deque()   # what the worker asked the view to do, in order
        self._woken = False
        self._dirty = False
        self._abort = False
        self._flash = ""
        self._request: dict = {}
        self._result = None
        self._answered = threading.Event()
        self._back = False          # scrolled back with the keys: new lines do not pull the view down
        self._holding = False       # the window is being resized: the conversation is drawn again once it stops
        self._resize_timer = None
        self._previewed = 0.0
        self._shown: dict = {}
        self._work = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._stray = core.log._LogStream()
        self.app = _ViewApp(self)
        self.input_buf = _Box(lambda: self.composer.text if self._running else "", lambda text: self.composer.paste(text))
        self.line_buf = _Box(lambda: self.line.value if self._running else "", lambda text: self.line.insert_text_at_cursor(text))

    # ---- the window's parts ---------------------------------------------------------------------------

    def _part(self, selector: str, kind=Widget):
        return self.app.screen_stack[0].query_one(selector, kind)

    composer = property(lambda self: self._part("#composer", _Composer))
    line = property(lambda self: self._part("#line", Input))
    card = property(lambda self: self._part("#card", _Card))
    suggest = property(lambda self: self._part("#suggest", _Suggest))
    transcript = property(lambda self: self._part("#transcript", VerticalScroll))

    def _menu_shown(self, columns: int, rows: int) -> bool:
        return self.menu and columns >= MENU_MIN_SIZE[0] and rows >= MENU_MIN_SIZE[1]

    def _size(self):
        """The window, less the menu row when it is there: everything that shares out the rows starts from this."""
        try:
            size = self.app.size
            if size.width and size.height:
                return _Size(size.width, size.height - self._menu_shown(size.width, size.height))
        except Exception:
            pass
        return _Size(120, 30)

    def body_size(self) -> tuple[int, int]:
        """(columns, rows) Rich may draw on: the conversation area, less its scrollbar and one spare column."""
        size = self._size()
        columns = size.columns - (self.side_width + 1 if self.side_shown() else 0)
        return max(columns, 22) - 2, max(size.rows - 6 - self._il5_rows(), 5)

    def _saved_side_width(self) -> int:
        try:
            wanted = int(core.config._read_config().get("side_width", SIDE_PANEL_WIDTH))
        except (TypeError, ValueError):
            wanted = SIDE_PANEL_WIDTH
        return max(SIDE_WIDTH_RANGE[0], min(wanted, SIDE_WIDTH_RANGE[1]))

    def _saved_preview_width(self) -> int | None:
        try:
            return max(int(core.config._read_config().get("preview_width")), ui.preview.MIN_PANE_WIDTH)
        except (TypeError, ValueError):
            return None

    def _side_width_limits(self) -> tuple[int, int]:
        if self._preview_up():
            return ui.preview.MIN_PANE_WIDTH, max(self._size().columns - PREVIEW_MAIN_COLUMNS, ui.preview.MIN_PANE_WIDTH)
        return SIDE_WIDTH_RANGE[0], max(min(SIDE_WIDTH_RANGE[1], self._size().columns - 60), SIDE_WIDTH_RANGE[0])

    @property
    def side_width(self) -> int:
        """How wide the side column is: the user's width for the panel, or the wider one while the preview pane
        is in it (a share of the window until its edge is dragged)."""
        if not self._preview_up():
            return self.panel_width
        low, high = self._side_width_limits()
        return max(low, min(self.preview_width or round(self._size().columns * PREVIEW_SHARE), high))

    # ---- what the bars, the key row and the side panel say ------------------------------------------------

    def _il5_rows(self) -> int:
        """1 while the authorization bar is on the screen (the endpoint is GenAI.mil's), else 0."""
        return 1 if core.backend.il5_banner(self._size().columns) else 0

    def _il5_text(self):
        return [("class:il5", core.backend.il5_banner(self._size().columns))]

    def _bar_text(self):
        """The row under the authorization bar (the top row when that is not shown): the name at the left; at the right the folder Eustace works in, the model, the size of
        the conversation, the auto-mode badge and the state of the API key. It says where Eustace is and what
        it is set to, never what was last asked: that is in the conversation."""
        columns = self._size().columns
        star = (ui.star.STAR_IDLE + " ") if ui.star._STAR["on"] else ""
        state = service.keystatus.API_STATUS["state"]
        api_style = {"ok": "class:warn" if service.limits.key_expiry() else "class:ok", "locked": "class:bad",
                     "unreachable": "class:warn"}.get(state, "class:bar")
        api = ("○ " if state in ("checking", "unknown") else "● ") + service.limits.api_label()
        percent, low, lower = (service.limits.credits_left() or (None,) * 3)[2], max(service.limits.CREDIT_WARNING_LEVELS), min(service.limits.CREDIT_WARNING_LEVELS)
        credits_style = "class:bar" if percent is None or percent > low else "class:warn" if percent > lower else "class:bad"
        dot = ("class:bar", " · ")
        # Each part with the order it is given up in when the window is narrow (lowest first); the key's state
        # and the badges that warn (ADMIN, DEV, AUTO) stay the longest.
        todo = toolset.todo.todo_open() if not self.side_shown() else 0   # the side panel has the list; without it, its count
        parts = [(7, [("class:warn", "DEV")] if core.env.DEV_MODE else []),
                 (8, [("class:admin", ui.widgets.ADMIN_BADGE)] if security.permissions.ELEVATED else []),
                 (3, [("class:bar", ui.commands._short_folder())]),
                 (2, [("class:bar", core.models.short_model_label(core.models.MODEL))]),
                 (1, [("class:bar", ui.commands._tokens_label(security.checkpoints._TURN['tokens']))] if security.checkpoints._TURN["tokens"] else []),
                 (4, [("class:bar", f"{todo} to do")] if todo else []),
                 (5, [(credits_style, service.limits.credits_label(short=True))] if service.limits.credits_label() else []),
                 (6, [("class:auto", ui.widgets.AUTO_BADGE.strip())] if security.permissions.PERMISSION_MODE == "auto" else []),
                 (9, [(api_style, api)])]
        parts = [(rank, part) for rank, part in parts if part]
        left = [("class:prompt", f" {star}"), ("class:bar.name", "Eustace")]

        def joined():
            out = []
            for _, part in parts:
                out += ([dot] if out else []) + part
            return out

        width = lambda fragments: sum(cell_len(t) for _, t in fragments)
        while len(parts) > 1 and width(left) + 2 + width(joined()) + 1 > columns:
            parts.remove(min(parts, key=lambda item: item[0]))
        right = joined()
        gap = columns - width(left) - width(right) - 1
        if gap < 1:   # too narrow even for the key's state beside the name
            return left
        return left + [("", " " * gap)] + right + [("", " ")]

    def _status_text(self):
        if ui.star._STAR["on"]:
            return [("class:prompt", f"  {ui.star.star_frame(self.frame)} "), ("class:working", self.status or "")]
        # Without the star font: one dot that brightens and fades in place. (It used to swap between a dot and
        # a colon, which looked like a drawing fault.)
        return [("class:prompt" if self.frame // 5 % 2 == 0 else "class:hint", "  · "), ("class:working", self.status or "")]

    def _queued_text(self):
        """What was sent while Eustace worked and has not been taken yet, a row each above the box."""
        room = self.body_size()[0] - 28
        clip = lambda value: value if cell_len(value) <= room else set_cell_size(value, max(room - 1, 1)).rstrip() + "…"
        out: list[tuple[str, str]] = []
        for text in list(self.queued)[:3]:
            out += [("class:hint", "  Sending at the next step: "), ("", clip(toolset.plan._clean_line(text, 400)) + "\n")]
        return out[:-1] + [("", out[-1][1].rstrip("\n"))] if out else []

    def _hint_text(self):
        """The bottom row: the keys that matter right now on the left, the running version at the far right."""
        columns = self._size().columns
        version = f"v{core.base.VERSION} "
        left = self._hint_keys(columns - 1 - cell_len(version) - 1)
        gap = columns - sum(cell_len(t) for _, t in left) - cell_len(version)
        if gap < 1:   # a very narrow window keeps the keys and drops the version
            return left
        return left + [("", " " * gap), ("class:hint", version)]

    def _hint_keys(self, room: int):

        def keys(*pairs, lead=None):
            style, text = lead or ("", " ")
            out = [(style, text if cell_len(text) <= room else set_cell_size(text, max(room, 0)))]
            used = cell_len(out[0][1])
            for key, what in pairs:   # in order of importance: a narrow window loses the last ones
                used += cell_len(key) + cell_len(what) + 4
                if used > room:
                    break
                out += [("class:key", key), ("class:hint", f" {what}   ")]
            return out
        if self._flash:
            return [("class:flash", " " + self._flash)]
        details = ("Ctrl+O", "hide details" if self.details else "details")
        scroll_key = "Wheel/PgUp" if self.mouse else "PgUp"
        if self.mode == "input":
            # Shift+Tab (auto mode) is not listed: the top row shows the AUTO badge, and /help names the key
            parts = keys(("Enter", "send"), ("/", "shortcuts"), ("Ctrl+V", "paste"), details,
                         (scroll_key, "scroll back"), ("Ctrl+B", "side panel"), ("@", "name a file"))
        elif self.mode == "menu":
            parts = keys(("Up/Down", "choose"), ("Enter", "confirm"), ("Esc", "cancel"),
                         *([("V", "see every change")] if self._request.get("allow_view") else []), details)
        elif self.mode == "line":
            parts = keys(("Enter", "confirm"), ("Esc", "cancel"), ("Ctrl+V", "paste"))
        elif self.input_buf.text:
            parts = keys(("Enter", "send to Eustace now"), ("Esc", "stop"), details)
        else:   # the one place that says the box works while Eustace does
            parts = keys(("Esc", "stop"), ("Type", "to add to this request"), details, (scroll_key, "scroll back"))
        if self.scroll:
            return keys(("Ctrl+End", "newest"), ("PgDn", "down a page"),
                        ("Up/Down" if self.mode == "busy" and not self.input_buf.text else "Ctrl+Up/Down", "a line"),
                        lead=("class:flash", " Scrolled back. "))
        return parts

    def side_fits(self) -> bool:
        """Whether the window is wide enough for the side panel and the user has not switched it off."""
        return self.side and self._size().columns >= SIDE_PANEL_MIN_COLUMNS

    def _panel_shown(self) -> bool:
        """The side panel needs a wide window and something to show: a plan's steps, notes, files of this
        request, or the user's list (on the start screen, only a list with something left to do). With none of
        those the conversation has the whole width (2.21.1; before, each part held its place with a line saying
        what would appear there)."""
        return self.side_fits() and \
            bool(toolset.plan._TASKS or toolset.notes._PAD or security.checkpoints._ACTIVITY["using"] or security.checkpoints._ACTIVITY["changed"] or toolset.todo.todo_open() or (self.started and toolset.todo.todo_items()))

    @staticmethod
    def _side_entry(mark: str, mark_style: str, text: str, style: str, wrap: bool = True) -> list[tuple[str, str]]:
        """One entry of a list in the side panel: its mark, then its text over at most two lines (one without
        wrap), cut with an ellipsis where it does not fit."""
        lead = cell_len(mark) + 2
        width = SIDE_PANEL_WIDTH - lead - 1
        lines, current = [], ""
        for word in security.paths._visible_controls(text).split() if wrap else []:
            if cell_len(current) + cell_len(word) + 1 > width and current:
                lines.append(current)
                current = word
            else:
                current = f"{current} {word}".strip()
        lines.append(current if wrap else security.paths._visible_controls(text))
        if len(lines) > 2:
            lines = [lines[0], " ".join(lines[1:])]
        clip = lambda value: value if cell_len(value) <= width else set_cell_size(value, width - 1).rstrip() + "…"
        return [(mark_style, f" {mark} "), (style, clip(lines[0]) + "\n")] + [(style, " " * lead + clip(extra) + "\n") for extra in lines[1:]]

    def _side_progress(self) -> list[tuple[str, str]]:
        room = SIDE_PANEL_WIDTH - 2
        if not toolset.plan._TASKS:
            return []
        done = sum(t["status"] == "done" for t in toolset.plan._TASKS)
        filled = round(room * done / len(toolset.plan._TASKS))
        out = [("class:hint", f"\n PROGRESS · {'DONE' if done == len(toolset.plan._TASKS) else f'{done} OF {len(toolset.plan._TASKS)}'}\n"),
               ("class:ok" if done == len(toolset.plan._TASKS) else "class:prompt", " " + "━" * filled),
               ("class:bar.rule", "━" * (room - filled) + "\n")]
        for t in toolset.plan._TASKS:
            mark, style = {"done": ("✓", "class:ok"), "in_progress": ("❯", "class:prompt")}.get(t["status"], ("·", "class:hint"))
            out += self._side_entry(mark, style, t["text"], "" if t["status"] == "in_progress" else "class:hint")
        return out

    def _side_notes(self, rows: int | None = None) -> list[tuple[str, str]]:
        """Eustace's notes under their own heading, each section's name over its text, in at most `rows` rows
        (None: all of them). What does not fit is counted, with where to read it. Folded away, they are one row
        that says how to bring them back."""
        if not toolset.notes._PAD:
            return []
        if toolset.notes.pad_hidden():
            return [("class:hint", "\n EUSTACE'S NOTES · HIDDEN\n /scratchpad show\n")]
        width = SIDE_PANEL_WIDTH - 2
        body: list[list[tuple[str, str]]] = []   # one entry a row
        for name, text in list(toolset.notes._PAD.items()):   # a copy: the request's own thread writes them while this one draws
            if isinstance(text, toolset.charts.ChartNote):
                name = text.spec["title"]
            body.append([("class:prompt", f" {name if cell_len(name) <= width else set_cell_size(name, width - 1).rstrip() + '…'}\n")])
            if isinstance(text, toolset.charts.ChartNote):
                for row in toolset.charts.chart_rows(text.spec, width, toolset.charts._chart_fine(), False)[0]:
                    body.append([("", " ")] + [(f"fg:{toolset.charts.CHART_COLORS[key % len(toolset.charts.CHART_COLORS)]}" if isinstance(key, int) else "class:hint" if key else "", part)
                                               for key, part in row] + [("", "\n")])
                continue
            body += [[("", f" {row}\n")] for row in toolset.notes._pad_rows(text, width)]
        room = len(body) if rows is None else max(rows - 2, 1)
        if len(body) > room:
            body = body[:room - 1] + [[("class:hint", f" and {len(body) - room + 1} more · /scratchpad\n")]]
        return [("class:hint", "\n EUSTACE'S NOTES\n")] + [part for row in body for part in row]

    def _side_files(self, most: int) -> list[tuple[str, str]]:
        """What the request has read and changed, the newest `most` of each (none of it at 0)."""
        def fit(value: str, room: int = SIDE_PANEL_WIDTH - 4) -> str:
            value = security.paths._visible_controls(value)
            return value if cell_len(value) <= room else set_cell_size(value, room - 1).rstrip() + "…"

        out: list[tuple[str, str]] = []
        if not most:
            return out
        if security.checkpoints._ACTIVITY["using"]:
            out.append(("class:hint", "\n USING\n"))
            names = [os.path.basename(str(u).rstrip("\\/")) or str(u) for u in security.checkpoints._ACTIVITY["using"]]
            for name in names[-most:]:
                out.append(("", f" {fit(name)}\n"))
            if len(names) > most:
                out.append(("class:hint", f" and {len(names) - most} earlier\n"))
        if security.checkpoints._ACTIVITY["changed"]:
            out.append(("class:hint", "\n CHANGED\n"))
            for path, existed in security.checkpoints._ACTIVITY["changed"][-most:]:   # a long name leaves room for the word after it
                out.append(("", f" {fit(os.path.basename(path), SIDE_PANEL_WIDTH - (4 if existed else 8))}"))
                out.append(("class:hint", "\n" if existed else " new\n"))
        return out

    def _side_todos(self, rows: int) -> list[tuple[str, str]]:
        """The user's own list in at most `rows` rows, each item still to do with the number /todo takes. A list
        too long for the room goes to one row an item, and then says how many it left out."""
        items = toolset.todo.todo_items()
        if not items:
            return []
        left = sum(not t["done"] for t in items)
        head = [("class:hint", f"\n YOUR LIST · {f'{left} TO DO' if left else 'ALL DONE'}\n")]
        room = max(rows - 2, 1)
        for wrap in (True, False):
            entries = [self._side_entry("✓" if t["done"] else str(n), "class:ok" if t["done"] else "class:prompt", t["text"],
                                        "class:hint" if t["done"] else "", wrap) for n, t in enumerate(items, 1)]
            if sum(len(entry) - 1 for entry in entries) <= room:
                return head + [part for entry in entries for part in entry]
        shown = entries[:room - 1]
        return head + [part for entry in shown for part in entry] + [("class:hint", f" and {len(items) - len(shown)} more · /todo\n")]

    # ---- the preview pane and the side panel under it ---------------------------------------------------

    def _preview_up(self) -> bool:
        """Whether the preview pane is on the screen: it is wanted, there is a file in it, and the window is wide
        enough for the side column."""
        return ui.preview.PANE.state is not None and ui.preview.preview_wanted() and self.side_fits()

    def side_shown(self) -> bool:
        return self._panel_shown() or self._preview_up()

    def _side_split(self, rows: int) -> tuple[int, int]:
        """(rows for the preview pane, rows left for the side panel's parts) out of the side column's rows. The
        pane takes what the parts do not need, and at least three fifths; parts left with too little to say
        anything give the pane the whole column."""
        if not self._preview_up():
            return 0, rows
        lines = lambda parts: sum(text.count("\n") for _, text in parts)
        need = lines(self._side_progress() + self._side_notes() + self._side_files(8) + self._side_todos(rows))
        pane = max(rows - need, min(rows, max(12, rows * 3 // 5)))
        return (rows, 0) if rows - pane < 4 else (pane, rows - pane)

    def side_note_rows(self) -> int:
        rows = self._side_split(max(self._size().rows - 3 - self._il5_rows(), 1) + 1)[1]
        lines = lambda parts: sum(text.count("\n") for _, text in parts)
        return rows - lines(self._side_progress()) - min(lines(self._side_todos(rows)), SIDE_TODO_MIN_ROWS) - 2

    def _ui_preview_poll(self) -> None:
        """Looks at the watched file (never waiting on it) and takes a new reading into the pane."""
        feed = ui.preview.FEED
        if ui.preview.preview_wanted() and self.side_fits():
            feed.poll()
        if feed.serial != self._fed:
            self._fed = feed.serial
            ui.preview.PANE.show(feed.state)
            self._ui_refresh()

    def _ui_toggle_preview(self) -> None:
        on = not ui.preview.preview_wanted()
        ui.preview.set_wanted(on)
        if not on:
            self._flash = "Preview off. Ctrl+P or /preview on brings it back."
        elif not self.side_fits():
            self._flash = "Preview on. It needs a wider window" + ("." if self.side else ", and the side panel (Ctrl+B).")
        elif ui.preview._WATCH["path"] is None:
            self._flash = "Preview on. It shows when Eustace changes a workbook, deck or document, or with /preview <file>."
        self._ui_preview_poll()
        self._ui_refresh()

    # ---- from the worker thread to the view -----------------------------------------------------------

    def _do(self, action=None) -> None:
        """Asks the view's thread to run action (or just to draw again). Safe from any thread, at any time."""
        if action is not None:
            self._todo.append(action)
        self._dirty = True
        if not self._woken:
            self._woken = True
            try:
                if not self.app.post_message(_Wake()):
                    self._woken = False   # not running yet (it drains when it starts), or over
            except Exception:
                self._woken = False

    def _ui_drain(self) -> None:
        self._woken = False
        while self._todo:
            action = self._todo.popleft()
            try:
                action()
            except Exception as e:
                security.paths.log_event("view_error", error=f"{type(e).__name__}: {e}"[:300])
        if self._dirty:
            self._ui_refresh()

    def invalidate(self) -> None:
        self._do()

    def _printed(self, objects, kwargs, detail: bool) -> None:
        """Takes one print into the conversation. Called on any thread."""
        objects = tuple(_reply_markdown(o) for o in objects)
        whole = str(kwargs.get("end", "\n")).endswith("\n")
        with self._lock:
            last = self.items[-1] if self.items else None
            if last is not None and last.unfinished:
                last.parts.append((objects, kwargs, detail and last.kind != "plain"))
                item = last
            elif detail and _names_action(objects):
                item = _Item("tool", [(objects, kwargs, False)])
                self.items.append(item)
            elif detail and last is not None and last.kind in ("tool", "detail"):
                last.parts.append((objects, kwargs, True))
                item = last
            else:
                item = _Item("detail" if detail else "plain", [(objects, kwargs, detail)])
                self.items.append(item)
            item.unfinished = not whole
            item.version += 1
        self._do()

    # ---- drawing: on the view's thread ----------------------------------------------------------------

    def _ui_mounted(self) -> None:
        self._running = True
        self.transcript.anchor()
        # the wheel and the scrollbar move the conversation too: the key row says when it is scrolled back
        self.app.watch(self.transcript, "scroll_y", lambda: self._do(), init=False)
        self.composer.focus()
        self.app.set_interval(ui.star.STAR_FRAME_SECONDS, self._ui_tick)
        ui.preview.FEED.wake = lambda: self._do(self._ui_preview_poll)
        self.app.set_interval(PREVIEW_POLL_SECONDS, self._ui_preview_poll)
        try:
            self.app.begin_capture_print(self.app, stdout=False, stderr=True)
        except Exception:
            pass
        self._ui_set_side_width()
        self._ui_drain()
        self._ui_refresh()
        if self._work is not None:
            self._thread = threading.Thread(target=self._worker, name="eustace-session", daemon=True)
            self._thread.start()

    def _ui_tick(self) -> None:
        if self.status is not None and self.mode == "busy":
            self.frame += 1
            self._ui_put("#status", self._status_text())
        if self.preview != self._part("#preview", _Preview).source and time.monotonic() - self._previewed >= PREVIEW_SECONDS:
            self._ui_preview()

    def _ui_preview(self) -> None:
        preview = self._part("#preview", _Preview)
        began = time.monotonic()
        preview.source = self.preview
        preview.display = bool(self.preview)
        preview.refresh(layout=True)
        # a long reply takes longer to draw: it is drawn again less often, so typing and scrolling stay quick
        self._previewed = time.monotonic() + min((time.monotonic() - began) * 3, 1.0)

    def _ui_put(self, selector: str, fragments, shown: bool = True) -> None:
        """Sets a one-part row's text and whether it is there; nothing is drawn again when neither changed."""
        try:
            key = (tuple((style, text) for style, text, *_ in fragments), shown, self.palette)
        except Exception as e:
            key = ((("class:bad", f" (this part could not be drawn: {type(e).__name__}) "),), shown, self.palette)
        if self._shown.get(selector) == key:
            return
        self._shown[selector] = key
        widget = self._part(selector, Static)
        widget.display = shown
        if shown:
            widget.update(_fragments_text(key[0], self.palette))

    def _guard(self, part):
        try:
            return part()
        except Exception as e:
            return [("class:bad", f" (this part could not be drawn: {type(e).__name__}) ")]

    def _ui_refresh(self) -> None:
        """Draws again whatever changed: new prints, the bars, the side panel, which of the box, a question and
        the one-line box is there."""
        if not self._running:
            return
        self._dirty = False
        self._ui_entries()
        bottom = self.transcript.max_scroll_y - self.transcript.scroll_y
        self.scroll = int(bottom) if bottom >= 1 and (self._back or not self.transcript.is_anchored) else 0
        mode, il5 = self.mode, bool(self._il5_rows())
        self._ui_put("#il5", self._guard(self._il5_text) if il5 else [], il5)
        self._ui_put("#bar", self._guard(self._bar_text))
        self._ui_put("#status", self._guard(self._status_text), mode == "busy" and self.status is not None)
        self._ui_put("#queued", self._guard(self._queued_text), bool(self.queued))
        self._ui_put("#hints", self._guard(self._hint_text))
        self._ui_menu_row()
        typing = mode in ("input", "busy")
        self._part("#attached", _Attached).draw()
        self._part("#attached").display = typing and bool(self.attached)
        self._part("#compose").display = typing
        self._part("#line-ask").display = mode == "line"
        self._part("#card").display = mode == "menu"
        if not typing and self.suggest.display:
            self.suggest.offer([])
        self._ui_side()
        if self.preview == "" and self._part("#preview", _Preview).source:
            self._ui_preview()

    def _ui_menu_row(self) -> None:
        """The menu row: there or not, and in its long names or, in a narrow window, its short ones."""
        size = self.app.size
        shown = self._menu_shown(size.width, size.height)
        long = sum(cell_len(item[0]) + 3 for item in ui.tips.MENU) <= size.width
        if self._shown.get("#menu") == (shown, long):
            return
        self._shown["#menu"] = (shown, long)
        self._part("#menu").display = shown
        for item in self._part("#menu").query(_MenuItem):
            item.update(item.names[0 if long else 1])

    def _ui_menu(self, command: str) -> None:
        """A click on a word of the menu row: its command is sent as if typed, and what is in the box stays there.
        While Eustace works or asks something, nothing is sent: the key row says what to do first."""
        if self.mode == "input":
            self._ui_scroll_end()
            self._ui_finish(command)
            return
        self._flash = ("Eustace is working. Press Esc to stop it, or wait until it is done, then click again." if self.mode == "busy"
                       else "Answer the question first (Esc backs out of it), then click again.")
        self._ui_refresh()

    def _ui_fill(self, request: str) -> None:
        """A click on a request to start from: it goes in the box, to change or send."""
        if self.mode not in ("input", "busy"):
            return
        box = self.composer
        if box.text.strip() and box.text not in self._offered:
            self._flash = "The box already has text in it. Clear it (Ctrl+C), then click again."
        else:
            box.put(request)
        box.focus()
        self._ui_refresh()

    def _ui_started(self) -> None:
        """The conversation has its first message: the requests to start from have done their job."""
        if not self._offered:
            return
        self._offered = []
        with self._lock:
            gone = [item for item in self.items if item.kind in ("lead", "starter")]
            self.items = [item for item in self.items if item.kind not in ("lead", "starter")]
        for item in gone:
            if item.widget is not None:
                item.widget.remove()

    def _ui_attach(self, paths: list[str]) -> None:
        """Files were dragged in: their names go above the box until the next message takes them along."""
        self.attached += [path for path in paths if path not in self.attached]
        del self.attached[ui.widgets.MAX_DROPPED:]
        self._flash = f"{_dropped_name(self.attached[-1])} is ready. Say what to do with it, then press Enter."
        self._ui_refresh()

    def _ui_entries(self) -> None:
        """Puts new items on the screen, draws changed ones again, and folds the oldest into a page."""
        transcript, preview = self.transcript, self._part("#preview", _Preview)
        with self._lock:
            items = list(self.items)
        fresh = []
        for item in items:
            if item.widget is None:
                item.widget = _Entry(self, item)
                item._seen = item.version
                fresh.append(item.widget)
            elif getattr(item, "_seen", None) != item.version:
                item._seen = item.version
                item.widget.refresh(layout=True)
            item.widget.display = bool(item.shown(self.details))
        if fresh:
            transcript.mount_all(fresh, before=preview)
        if self._offered and len(items) > LIVE_ITEMS:   # scrolled far away by now, and a page could not keep them clickable
            self._ui_started()
            with self._lock:
                items = list(self.items)
        live = [item for item in items if item.kind != "page"]
        while len(live) > LIVE_ITEMS + PAGE_ITEMS:
            self._ui_fold(live[:PAGE_ITEMS])
            live = live[PAGE_ITEMS:]

    def _ui_fold(self, old: list[_Item]) -> None:
        """Many widgets make every new line slower to add. The oldest prints become one page: the same lines, as
        one widget. A tool line in a page no longer opens by itself; Ctrl+O still shows what is under it."""
        page = _Item("page", [part for item in old for part in item.parts])
        with self._lock:
            first = self.items.index(old[0])
            self.items[first:first + len(old)] = [page]
            pages = [item for item in self.items if item.kind == "page"]
            dropped = pages[:-MAX_PAGES] if len(pages) > MAX_PAGES else []
            for item in dropped:
                self.items.remove(item)
        page.widget = _Entry(self, page)
        page._seen = page.version
        self.transcript.mount(page.widget, before=old[0].widget)
        for item in old + dropped:
            if item.widget is not None:
                item.widget.remove()

    def _side_parts(self, rows: int) -> dict:
        """What each part of the side panel says in this many rows: Eustace's progress on the plan, its notes, the
        files of this request, the user's own list. When they do not all fit, the user's list gives up rows first,
        down to SIDE_TODO_MIN_ROWS; then the files show fewer names, and then none (they are in the conversation
        and under /open as well); last, Eustace's notes are cut to the rows that are left, and left out when those
        are fewer than SIDE_NOTES_MIN_ROWS: /scratchpad shows all of them."""
        lines = lambda parts: sum(text.count("\n") for _, text in parts)
        floor = min(lines(self._side_todos(rows)), SIDE_TODO_MIN_ROWS)
        progress, notes = self._side_progress(), self._side_notes()
        for most in (8, 3, 1, 0):
            files = self._side_files(most)
            if lines(progress + notes + files) + floor <= rows:
                break
        else:
            room = rows - floor - lines(progress)
            notes = self._side_notes(room) if notes and room >= SIDE_NOTES_MIN_ROWS else []
        todos = self._side_todos(max(rows - lines(progress + notes + files), 3))
        return {"progress": progress, "notes": notes, "files": files, "todos": todos}

    def _ui_side(self) -> None:
        """The side panel, each part (_side_parts) under a heading that folds, below the preview pane when a file
        is being shown."""
        if ui.preview._WATCH["serial"] != self._watched:   # another file to show: read it now, not at the next poll
            self._watched = ui.preview._WATCH["serial"]
            self._ui_preview_poll()
        shown = self.side_shown()
        for part in ("#side", "#divider"):
            self._part(part).display = shown
        if not shown:
            return
        if self.side_width != self._applied_width:   # the preview pane came or went: the column is wider with it
            self._ui_set_side_width()
            return
        rows = max(self._size().rows - 3 - self._il5_rows(), 1) + 1
        lines = lambda parts: sum(text.count("\n") for _, text in parts)
        pane = self._part("#pane", _PreviewPane)
        pane_rows, rows = self._side_split(rows)
        pane.display = bool(pane_rows)
        if pane_rows:
            drawn = (ui.preview.PANE.version, pane_rows, self.side_width, self.palette)
            pane.styles.height = pane_rows
            if drawn != self._pane_drawn:
                self._pane_drawn = drawn
                pane.refresh()
        try:
            if pane_rows and not rows:
                raise _NoRoom()
            parts = self._side_parts(rows)
        except _NoRoom:
            parts = {"progress": [], "notes": [], "files": [], "todos": []}
        except Exception as e:
            parts = {"progress": [("class:bad", f"\n (this part could not be drawn: {type(e).__name__}) \n")], "notes": [], "files": [], "todos": []}
        for name, fragments in parts.items():
            section = self._part(f"#side-{name}", _Section)
            if fragments and section.folded:
                heading = "".join(text for _, text in fragments).split("\n")[section.heading_row]
                fragments = [("class:hint", f"\n{heading} ▸\n")]
            if fragments:   # the last row's newline would be an empty row
                fragments = fragments[:-1] + [(fragments[-1][0], fragments[-1][1].rstrip("\n"))]
            self._ui_put(f"#side-{name}", fragments, bool(fragments))

    def _ui_todo_click(self, row: int) -> None:
        """A click on an item of the user's list ticks it, or opens it again."""
        items = toolset.todo.todo_items()
        if row < 0 or not items:
            return
        shown = "".join(text for _, text in self._shown.get("#side-todos", ((),))[0]).split("\n")
        one_row_each = len(shown) - self._part("#side-todos", _Section).heading_row - 1 <= len(items)
        at = 0
        for number, item in enumerate(items, 1):
            height = 1 if one_row_each else len(self._side_entry("1", "", item["text"], "")) - 1
            if at <= row < at + height:
                made, said = toolset.todo.change_todos("reopen" if item["done"] else "done", numbers=[number])
                if made:
                    toolset.todo._show_todo_change(said, undoable=True)
                else:
                    self._flash = said
                self._ui_refresh()
                return
            at += height

    def _ui_set_side_width(self, width: int | None = None, keep: bool = False) -> None:
        """Makes the side column `width` wide (None: as wide as it should be now). With the preview pane in it
        the width set is the pane's, kept apart from the panel's own, so each comes back as it was left."""
        global SIDE_PANEL_WIDTH
        wide = self._preview_up()
        if width is not None:
            low, high = self._side_width_limits()
            value = max(low, min(int(width), high))
            if wide:
                self.preview_width = value
            else:
                self.panel_width = value
            if keep:
                core.config._update_config(**{"preview_width" if wide else "side_width": value})
        self._applied_width = SIDE_PANEL_WIDTH = self.side_width
        self._part("#side").styles.width = self._applied_width
        self._shown.clear()
        self._ui_refresh()

    def _ui_reset_side_width(self) -> None:
        """A double click on the edge: the width Eustace starts with."""
        if self._preview_up():
            self.preview_width = None
            core.config._update_config(preview_width=None)
            self._ui_set_side_width()
        else:
            self._ui_set_side_width(SIDE_WIDTH_RANGE[0], keep=True)

    def _ui_set_details(self, on: bool) -> None:
        self.details = on
        for entry in self.transcript.query(_Entry):
            entry.display = bool(entry.item.shown(on))
            if entry.item.kind in ("tool", "page"):
                entry.refresh(layout=True)
        self._ui_refresh()

    def _ui_set_light(self, light: bool, keep: bool = False) -> None:
        self.palette = _Palette(light)
        self.app.theme = "eustace-light" if light else "eustace"
        if keep:
            core.config._update_config(theme="light" if light else "soft")
        self._shown.clear()
        for widget in self.transcript.query("_Entry, _Preview"):
            widget.refresh(layout=True)
        if self.suggest.display:
            self.suggest.draw()
        self._ui_refresh()

    def _ui_resized(self) -> None:
        """A window being dragged to a new size is drawn again once it stops, not at every step."""
        if not self._running:
            return
        self._holding = True
        if self._resize_timer is not None:
            self._resize_timer.stop()
        self._resize_timer = self.app.set_timer(RESIZE_SETTLE_SECONDS, self._ui_settled)
        low, high = self._side_width_limits()
        if self._preview_up():
            if self.side_width != self._applied_width:   # a share of the window, or held in by its limits
                self._ui_set_side_width()
        elif not low <= self.panel_width <= high:
            self._ui_set_side_width(self.panel_width)
        self._shown.clear()
        self._ui_refresh()

    def _ui_settled(self) -> None:
        self._holding = False
        self._shown.clear()
        self._ui_refresh()
        for widget in self.transcript.query(_Entry):
            widget.refresh(layout=True)

    def _ui_scroll_end(self) -> None:
        self.transcript.scroll_end(animate=False)
        self.transcript.anchor()
        self.scroll, self._back = 0, False

    def scroll_by(self, lines: int) -> None:
        """Moves the conversation: positive goes back toward older lines, negative toward the newest. Going past
        either end stops there. Called on the view's thread."""
        transcript = self.transcript
        if lines < 0 and transcript.scroll_y - lines >= transcript.max_scroll_y:
            self._ui_scroll_end()
        else:
            self._back = True
            transcript.release_anchor()
            transcript.scroll_to(y=max(transcript.scroll_y - lines, 0), animate=False, immediate=True)
        self._ui_refresh()

    def _ui_copy_selection(self) -> bool:
        """Copies what is selected, in the conversation or in the box. False when nothing is."""
        screen = self.app.screen_stack[0]
        selected = screen.get_selected_text() or (self.composer.selected_text if self.mode in ("input", "busy") else "")
        if not selected:
            return False
        self.app.copy_to_clipboard(selected)
        screen.clear_selection()
        self._flash = "Copied."
        return True

    def _ui_ctrl_c(self) -> None:
        if self.mode == "input":
            if self.composer.text or self.attached:
                self.composer.text, self.attached = "", []
            else:
                self._ui_finish(KeyboardInterrupt())
        elif self.mode == "busy":
            self._abort = True
        elif self.mode == "menu":
            self._ui_finish(None)
        elif self.mode == "line":
            self.line.value = ""
            self._ui_finish("")

    # ---- questions ------------------------------------------------------------------------------------

    def _ask(self, mode: str, **request):
        if self.closed:
            raise EOFError()
        self._answered.clear()
        self._result = None

        def begin():
            self._request = request
            self._abort = False
            self._flash = ""
            self.mode = mode
            if mode == "input":
                if request.get("prefill") and not self.composer.text:
                    self.composer.put(request["prefill"])
                self.composer.focus()
            elif mode == "line":
                self._part("#line-prompt", Static).update(Text(request.get("prompt") or "> ", end=""))
                self.line.value = ""
                self._part("#line-ask").display = True
                self.line.focus()
            elif mode == "menu":
                self.app.set_focus(None)
                self.app.run_worker(self.card.ask(request), exclusive=True, group="card")
            self._ui_refresh()

        self._do(begin)
        while not self._answered.wait(0.25):
            if self.closed:
                raise EOFError()
        if isinstance(self._result, BaseException):
            raise self._result
        return self._result

    def _ui_finish(self, result) -> None:
        self.mode = "busy"
        self._request = {}
        self._result = result
        self._answered.set()
        if self._running:
            self._part("#compose").display = True
            self.composer.focus()
            self._ui_refresh()

    def read_input(self, prefill: str = "") -> str:
        if self.queued and not self.closed:
            self.started = self.started or not self.queued[0].lstrip().startswith("/")
            text = self.queued.popleft()
            self._do(self._ui_started if self.started else None)
            return text
        return self._ask("input", prefill=prefill)

    def ask_menu(self, question: str, options: list[tuple[str, str]], allow_view: bool = False,
                 index: int | None = None, notes: dict[str, str] | None = None) -> str | None:
        return self._ask("menu", index=index, allow_view=allow_view, **ui.view._asked(question, options, notes))

    def ask_line(self, prompt: str) -> str:
        return self._ask("line", prompt=core.term.visible_controls(prompt))

    # ---- what was sent while Eustace worked -----------------------------------------------------------

    def take_steering(self) -> list[str]:
        taken = []
        while self.queued and not self.queued[0].lstrip().startswith("/"):
            taken.append(self.queued.popleft())
        if taken:
            self._do()
        return taken

    def unsend(self) -> None:
        back = []
        while self.queued:
            back.append(self.queued.popleft())
        if back:
            self._do(lambda: self.composer.put("\n".join(back + ([self.composer.text] if self.composer.text else []))))

    def check_abort(self) -> None:
        if self._abort:
            self._abort = False
            raise KeyboardInterrupt("Aborted via ESC key")

    def take_unshown(self) -> bool:
        return False   # every command here was typed, or clicked in the menu row, which shows it as typed

    def show_card(self, kind: str, data: dict) -> bool:
        return False   # this view prints its approvals, saved files, and tips

    # ---- what is shown --------------------------------------------------------------------------------

    def set_status(self, text: str | None) -> None:
        self.status, self.frame = text and core.term.visible_controls(text), 0
        self._do()

    def tick(self) -> None:
        pass   # the view moves the mark on its own clock (_ui_tick)

    def set_preview(self, text: str) -> None:
        self.preview = text
        if not text:
            self._do()   # taken away at once, with the print that replaces it; arriving text waits for the clock

    def print_detail(self, markup: str) -> None:
        self._printed((markup,), {}, True)

    def clear(self, started: bool) -> None:
        with self._lock:
            old, self.items = self.items, []
        self.started, self.preview, self._offered = started, "", []

        def emptied():
            for item in old:
                if item.widget is not None:
                    item.widget.remove()
            self._ui_scroll_end()

        self._do(emptied)

    def greet(self) -> bool:
        return False

    def offer(self, requests: list[str]) -> None:
        if not self.mouse or not requests:
            return
        items = [_Item("lead", [(("  [dim]Click one to put it in the box, or type your own:[/dim]",), {}, False)])]
        for request in requests:
            label = request.rstrip() + (" ..." if request != request.rstrip() else "")
            items.append(_Item("starter", [((f"    [cyan]{escape(label)}[/cyan]",), {}, False)], fill=request))
        items.append(_Item("lead", [(("",), {}, False)]))
        with self._lock:
            self.items += items
        self._offered = list(requests)
        self._do()

    def plain_text(self) -> str:
        with self._lock:
            parts = [(objects, kwargs) for item in self.items for objects, kwargs, _ in item.parts]
        sink = core.term.Console(file=io.StringIO(), width=self.body_size()[0], force_terminal=False, color_system=None, legacy_windows=False, highlight=False)
        with sink.capture() as capture:
            for objects, kwargs in parts:
                try:
                    sink.print(*objects, **kwargs)
                except Exception:
                    pass
        return ui.status._sym(capture.get()).rstrip("\n")

    # ---- running --------------------------------------------------------------------------------------

    def close(self) -> None:
        self.closed = True
        self._do(lambda: self.app.exit())

    def _worker(self) -> None:
        try:
            toolset.com.co_initialize()   # Outlook's COM objects live on this thread
        except Exception:
            pass
        try:
            self._work()
        except BaseException as e:
            self.error = e
        finally:
            self.close()

    def _ended(self) -> None:
        """The window is gone, by its own end or by a failure: a session still waiting for an answer is released
        (it gets EOFError), and the start of a line a library left on stderr goes to the log."""
        self._running = False
        self.closed = True
        self._result = EOFError()
        self._answered.set()
        self._stray.flush()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def run(self, work) -> None:
        global SIDE_PANEL_WIDTH
        self._work = work
        saved_width = SIDE_PANEL_WIDTH
        try:
            self.app.run(mouse=self.mouse)
        finally:
            self._ended()
            SIDE_PANEL_WIDTH = saved_width
        failed = getattr(self.app, "_exception", None)
        if self.error is None and failed is not None:
            self.error = failed
