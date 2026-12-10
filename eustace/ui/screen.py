"""The full-screen view. This is the only module that uses prompt_toolkit."""

import collections
import ctypes
from ctypes import wintypes
import io
import os
import sys
import threading
import time
from rich.cells import cell_len, set_cell_size
from rich.console import Console, ConsoleDimensions
from rich.markup import escape
from rich.text import Text

import eustace.ui.widgets  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, security, service, toolset, ui

# =====================================================================
# FULL-SCREEN VIEW (2.0): one screen with a top bar, the conversation, a docked input and key hints.
# The view runs on the main thread; everything else (the session loop, tools, the model stream) runs on one
# worker thread and reaches the view through the same functions the plain prompt uses: console.print,
# _read_user_input, _ask_menu, _ask_line, _typed, _show_status_line and check_user_abort.
# =====================================================================

SCREEN = None            # the running _Screen, or None at the plain prompt
MAX_TRANSCRIPT_LINES = 5000
SIDE_PANEL_WIDTH = 32
SIDE_PANEL_MIN_COLUMNS = 100
SIDE_NOTES_MIN_ROWS = 3     # blank row, heading, and one row: how many rows of notes there are and where to read them
SIDE_TODO_MIN_ROWS = 6      # blank row, heading, and four rows of the user's list, however long the plan above it is
# The full-screen view's own colors: an off-black ground with off-white text, so nothing is at full contrast,
# and a second, slightly lighter shade for the bar, the side panel and the input box. Every color is given as
# an exact value. The console's own sixteen are not used, because Windows PowerShell's shortcut redefines two of
# them (its "dark yellow" is nearly white and its "dark magenta" is navy), and the console ignores "dim".
# Each text color keeps a contrast of at least 4.5:1 on both grounds (tests check this).
THEME = {
    "ground": "#161618", "panel": "#1f1f23", "line": "#3a3a41",
    "text": "#d2d2d6", "strong": "#ebebee", "dim": "#93939b",
    "blue": "#74b4e4", "cyan": "#6fc2cf", "green": "#84c98e", "yellow": "#dcc472", "red": "#e88484", "magenta": "#c9a0dc",
    "dim_cyan": "#6da1ab", "dim_green": "#7aab82", "dim_yellow": "#b3a369", "dim_red": "#c97f7f",
}
_ANSI_SOFT = {   # what Rich's named colors become in the conversation
    "ansiblack": THEME["panel"], "ansired": THEME["red"], "ansigreen": THEME["green"], "ansiyellow": THEME["yellow"],
    "ansiblue": THEME["blue"], "ansimagenta": THEME["magenta"], "ansicyan": THEME["cyan"], "ansigray": THEME["text"],
    "ansibrightblack": THEME["dim"], "ansibrightred": THEME["red"], "ansibrightgreen": THEME["green"],
    "ansibrightyellow": THEME["yellow"], "ansibrightblue": THEME["blue"], "ansibrightmagenta": THEME["magenta"],
    "ansibrightcyan": THEME["cyan"], "ansiwhite": THEME["strong"],
}
_DIM_SOFT = {THEME["cyan"]: THEME["dim_cyan"], THEME["green"]: THEME["dim_green"], THEME["yellow"]: THEME["dim_yellow"],
             THEME["red"]: THEME["dim_red"]}
_FS_STYLE = {
    **ui.widgets._UI_STYLE,
    "screen": f"bg:{THEME['ground']} {THEME['text']}", "panel": f"bg:{THEME['panel']}",
    "frame.border": THEME["line"], "prompt": f"bold {THEME['blue']}", "status": THEME["dim"], "question": f"bold {THEME['strong']}",
    "pick.current": f"bg:#27414f {THEME['strong']}", "pick.meta": THEME["dim"], "current": THEME["blue"],
    "auto": f"bold {THEME['yellow']}", "admin": f"bg:{THEME['red']} {THEME['ground']} bold", "flash": THEME["yellow"],
    "bar": THEME["dim"], "bar.name": f"bold {THEME['strong']}", "bar.title": THEME["text"], "bar.rule": THEME["line"],
    "ok": THEME["green"], "warn": THEME["yellow"], "bad": f"bold {THEME['red']}", "key": THEME["text"], "hint": THEME["dim"],
    "preview": THEME["dim"], "working": THEME["cyan"],
    "il5": f"bg:{core.backend.IL5_BANNER_COLORS[1]} {core.backend.IL5_BANNER_COLORS[0]} bold",
}


def get_theme() -> str:
    """config.json "theme": "soft" (default: Eustace paints the off-black ground itself) or "console" (keep the
    window's own background and text color; the softened accent colors still apply)."""
    value = core.config._read_config().get("theme", "soft")
    return "console" if isinstance(value, str) and value.strip().lower() == "console" else "soft"


def _soften_style(style: str) -> str:
    """A style Rich produced, with the console's named colors and "dim" replaced by the theme's exact colors."""
    parts, dim, fg_at = [], False, None
    for token in style.split():
        if token == "dim":
            dim = True
        elif token.startswith("bg:"):
            parts.append("bg:" + _ANSI_SOFT.get(token[3:], token[3:]))
        elif token in _ANSI_SOFT or token.startswith("#"):
            fg_at = len(parts)
            parts.append(_ANSI_SOFT.get(token, token))
        else:
            parts.append(token)
    if dim:
        if fg_at is None:
            parts.append(THEME["dim"])
        else:
            parts[fg_at] = _DIM_SOFT.get(parts[fg_at], parts[fg_at])
    elif fg_at is None and "bold" in parts:
        parts.append(THEME["strong"])   # emphasis is a step brighter than body text, not pure white
    return " ".join(parts)


WHEEL_LINES = 3   # lines one notch of the mouse wheel moves the conversation


def mouse_wanted() -> bool:
    """config.json "mouse": false turns the mouse off in the full-screen view. With it on, the wheel scrolls and a
    click picks a choice, but the classic console no longer selects text by dragging (Windows Terminal still does
    with Shift held); /copy puts the last reply on the clipboard either way."""
    value = core.config._read_config().get("mouse", True)
    return not (value is False or value == 0 or str(value).strip().lower() in ("false", "off", "no"))


def _typed() -> str:
    """One typed line for the plain yes/no questions: input() at the plain prompt, the docked line otherwise.
    A run with -p has nobody to type one, and what is piped in is the request, never an answer: every question
    gets the empty line, which each of them takes as no."""
    if core.env.HEADLESS:
        core.term.console.print()
        return ""
    if SCREEN is None:
        return input()
    answer = SCREEN.ask_line("")
    core.term.console.print(escape(security.paths._sanitize_for_display(answer)))  # ends the question's line in the conversation
    return answer


def _detail(markup: str) -> None:
    """A line that only shows after Ctrl+O in the full-screen view; the plain prompt does not print it."""
    if SCREEN is not None:
        SCREEN.transcript.tag = "detail"
        try:
            core.term.console.print(markup)
        finally:
            SCREEN.transcript.tag = None


def _merge_fragments(fragments) -> list[tuple[str, str]]:
    merged: list[tuple[str, str]] = []
    for style, text, *_ in fragments:
        if merged and merged[-1][0] == style:
            merged[-1] = (style, merged[-1][1] + text)
        else:
            merged.append((style, text))
    return merged


class _Transcript:
    """The conversation as styled lines. Rich prints into it (it is the full-screen console's file); the view
    shows the newest lines that fit. Lines tagged "detail" appear only while details are switched on.

    It is kept as entries, one per print, each with the thing that was printed. When the conversation area
    changes width (the window is resized, the side panel comes or goes) every entry is drawn again at the new
    width, so text is never cut off at the edge and never left wrapped for a width the window no longer has."""

    def __init__(self):
        self.entries: list[dict] = []   # {"tag", "rows", "source": (objects, kwargs) or None, "width"}
        self.tag: str | None = None
        self.on_change = lambda: None
        self._pending = ""
        self._count = 0
        self._open: dict | None = None  # the print in progress
        self._lock = threading.RLock()
        self._ansi = toolset.files._need("prompt_toolkit.formatted_text", ui.widgets.UI_FEATURE)

    @property
    def lines(self) -> list[tuple[str | None, list[tuple[str, str]]]]:
        with self._lock:
            return [(e["tag"], row) for e in self.entries for row in e["rows"]]

    def _parse(self, line: str) -> list[tuple[str, str]]:
        raw = self._ansi.to_formatted_text(self._ansi.ANSI(ui.status._sym(line.replace("\r", ""))))
        return _merge_fragments((_soften_style(style), text) for style, text, *_ in raw)

    def printing(self, source, width: int):
        """Wraps one print: the lines written inside it belong to one entry that can be drawn again later.
        A print that starts or ends in the middle of a line (a prompt waiting for its answer) is kept as drawn."""
        transcript = self

        class Printing:
            def __enter__(self):
                transcript._lock.acquire()
                self.outer = transcript._open
                if self.outer is None:   # a print inside a print belongs to the outer one
                    whole = not transcript._pending and str(source[1].get("end", "\n")).endswith("\n")
                    transcript._open = {"tag": transcript.tag, "rows": [], "source": source if whole else None, "width": width}
                    transcript.entries.append(transcript._open)

            def __exit__(self, *exc):
                transcript._open = self.outer
                transcript._lock.release()
        return Printing()

    def write(self, text: str) -> int:
        with self._lock:
            *done, self._pending = (self._pending + text).split("\n")
            if done:
                entry = self._open
                if entry is None or entry["tag"] != self.tag:
                    last = self.entries[-1] if self.entries else None
                    entry = last if last and last["source"] is None and last["tag"] == self.tag and last is not self._open else None
                    if entry is None:
                        entry = {"tag": self.tag, "rows": [], "source": None, "width": 0}
                        self.entries.append(entry)
                entry["rows"].extend(self._parse(line) for line in done)
                self._count += len(done)
                self._trim()
        self.on_change()
        return len(text)

    def _trim(self) -> None:
        over = self._count - MAX_TRANSCRIPT_LINES
        while over > 0 and self.entries:
            first = self.entries[0]
            if len(first["rows"]) <= over and first is not self._open:
                over -= len(first["rows"])
                self._count -= len(first["rows"])
                del self.entries[0]
            else:
                cut = min(over, len(first["rows"]))
                del first["rows"][:cut]
                self._count -= cut
                break

    def clear(self) -> None:
        """Forgets everything shown (a new conversation, or another one brought back)."""
        with self._lock:
            self.entries, self._pending, self._count, self._open = [], "", 0, None
        self.on_change()

    def stale(self, width: int) -> bool:
        """True if any entry was drawn for a width other than this one."""
        with self._lock:
            return any(e["source"] is not None and e["width"] != width for e in self.entries)

    def reflow(self, width: int, render) -> None:
        """Draws every entry again for width. render((objects, kwargs), width) gives the text Rich prints for it.
        An entry that fails to draw again keeps the lines it has."""
        with self._lock:
            for entry in self.entries:
                if entry["source"] is None or entry["width"] == width:
                    continue
                entry["width"] = width
                try:
                    printed = render(entry["source"], width)
                    lines = printed.split("\n")
                    if lines and lines[-1] == "":
                        lines.pop()
                    rows = [self._parse(line) for line in lines]
                except Exception:
                    continue
                self._count += len(rows) - len(entry["rows"])
                entry["rows"] = rows
            self._trim()

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return True

    def visible(self, details: bool) -> list[list[tuple[str, str]]]:
        with self._lock:
            rows = [row for e in self.entries if details or e["tag"] != "detail" for row in e["rows"]]
            if self._pending:   # a question printed without its newline yet
                rows.append(self._parse(self._pending))
        return rows

    def plain_text(self) -> str:
        return "\n".join("".join(t for _, t in row) for row in self.visible(True))


def _wrap_cells(value: str, width: int) -> list[str]:
    """value as rows no wider than width screen cells (wide characters count double); at least one row."""
    rows = [row.plain.rstrip() for row in Text(value).wrap(core.term.console, max(width, 10))]
    return rows or [""]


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


def _suggestion_rows(buf) -> list[tuple[str, str]]:
    """The completion list under the input box."""
    state = buf.complete_state
    items = state.completions if state else []
    current = state.complete_index if state and state.complete_index is not None else -1
    first = max(0, min(current - 7, len(items) - 8))
    width = max((cell_len(c.text) for c in items), default=0)
    parts = []
    for i, c in enumerate(items[first:first + 8], start=first):
        style = "class:pick.current" if i == current else ""
        parts.append((style, f"  {set_cell_size(c.text, width)}  "))
        parts.append((style or "class:pick.meta", f"{c.display_meta_text}\n"))
    parts.append(("class:status", "  Up/Down to move · Tab to complete · Enter to choose"))
    return parts


_SCREEN_CONSOLE = dict(force_terminal=True, color_system="truecolor", legacy_windows=False, highlight=False)
RESIZE_SETTLE_SECONDS = 0.2   # a window being dragged to a new size is redrawn once it stops, not at every step


def _printed_at(source, width: int) -> str:
    """What Rich prints for one recorded print at a given width."""
    objects, kwargs = source
    sink = io.StringIO()
    Console(file=sink, width=width, **_SCREEN_CONSOLE).print(*objects, **kwargs)
    return sink.getvalue()


class _Screen:
    """The full-screen view. Methods named ask_*/read_input/check_abort are called from the worker thread and
    block until the person answers; everything prefixed _ui_ runs on the view's own (main) thread."""

    def __init__(self):
        self.transcript = _Transcript()
        self.transcript.on_change = self.invalidate
        screen = self

        class ScreenConsole(Console):
            """Always as wide as the conversation area is right now, so a panel printed in the moment the side
            panel appears (or the window is resized) is drawn at the width it will be shown at."""
            @property
            def size(self):
                return ConsoleDimensions(*screen.body_size())

            @size.setter
            def size(self, value):
                pass

            def print(self, *objects, **kwargs):
                with screen.transcript.printing((objects, kwargs), self.width):
                    super().print(*objects, **kwargs)

        self.console = ScreenConsole(file=self.transcript, **_SCREEN_CONSOLE)
        self._seen_width: int | None = None
        self._width_since = 0.0
        self.mode = "busy"          # busy | input | menu | line
        self.details = False
        self.side = True            # Ctrl+B hides or shows the side panel
        self.started = False        # set by the first message sent
        self.scroll = 0             # lines scrolled up from the newest
        self._rows_seen: tuple[int, bool, int] | None = None   # (rows, details, width) at the last draw
        self._seen_scrolled = False   # whether that draw was scrolled back
        self.status: str | None = None
        self.frame = 0
        self.preview = ""
        self.closed = False
        self.error: BaseException | None = None
        self._abort = False
        self._flash = ""
        self._request: dict = {}
        self._result = None
        self.queued: collections.deque[str] = collections.deque()   # sent while Eustace worked, not yet taken
        self._answered = threading.Event()
        self._drawn = 0.0
        self._animating = False
        self._last_row = 0
        self._build()

    # ---- construction -------------------------------------------------------------------------------

    def _build(self) -> None:
        pt = toolset.files._need("prompt_toolkit.application", ui.widgets.UI_FEATURE)
        layout = toolset.files._need("prompt_toolkit.layout", ui.widgets.UI_FEATURE)
        controls = toolset.files._need("prompt_toolkit.layout.controls", ui.widgets.UI_FEATURE)
        completion = toolset.files._need("prompt_toolkit.completion", ui.widgets.UI_FEATURE)
        filters = toolset.files._need("prompt_toolkit.filters", ui.widgets.UI_FEATURE)
        Buffer = toolset.files._need("prompt_toolkit.buffer", ui.widgets.UI_FEATURE).Buffer
        FileHistory = toolset.files._need("prompt_toolkit.history", ui.widgets.UI_FEATURE).FileHistory
        kb = toolset.files._need("prompt_toolkit.key_binding", ui.widgets.UI_FEATURE).KeyBindings()

        class Completer(completion.Completer):
            def get_completions(self, document, complete_event):
                for value, start, meta in ui.widgets._completions_for(document.text_before_cursor):
                    yield completion.Completion(value, start_position=start, display_meta=meta)

        os.makedirs(core.env.EUSTACE_HOME, exist_ok=True)
        self.input_buf = buf = Buffer(multiline=True, completer=Completer(), complete_while_typing=True,
                                      history=FileHistory(os.path.join(core.env.EUSTACE_HOME, "history")))
        self.line_buf = Buffer(multiline=False)
        buf.on_text_changed += lambda _: setattr(self, "_flash", "")
        self.line_buf.on_text_changed += lambda _: setattr(self, "_flash", "")

        in_input = filters.Condition(lambda: self.mode == "input")
        # The box is there while Eustace works too: what is sent from it then joins the request under way
        # (see take_steering). Esc must stop at once, so no key that starts with Esc is bound while it works.
        typing = filters.Condition(lambda: self.mode in ("input", "busy"))
        in_menu = filters.Condition(lambda: self.mode == "menu")
        in_line = filters.Condition(lambda: self.mode == "line")
        in_busy = filters.Condition(lambda: self.mode == "busy")
        idle_box = filters.Condition(lambda: self.mode == "busy" and not buf.text)
        has_suggestions = filters.Condition(lambda: bool(buf.complete_state and buf.complete_state.completions))

        # -- the input box
        @kb.add("enter", filter=typing)
        def _(event):
            state = buf.complete_state
            if state and state.current_completion:
                buf.apply_completion(state.current_completion)
            elif buf.text.endswith("\\") and buf.cursor_position == len(buf.text):
                buf.delete_before_cursor(1)
                buf.insert_text("\n")
            elif buf.text.strip():
                buf.append_to_history()
                text = buf.text
                buf.reset()
                self.scroll = 0
                if self.mode == "busy":
                    self.queued.append(text)
                    return
                self.started = self.started or not text.lstrip().startswith("/")
                self._ui_finish(text)

        @kb.add("escape", "enter", filter=in_input)
        @kb.add("c-j", filter=typing)
        def _(event):
            buf.insert_text("\n")

        @kb.add("tab", filter=typing)
        def _(event):
            buf.complete_next() if buf.complete_state else buf.start_completion(select_first=True)

        @kb.add("s-tab", filter=in_input)
        def _(event):
            if buf.complete_state:
                buf.complete_previous()
            elif not security.permissions.set_permission_mode("default" if security.permissions.PERMISSION_MODE == "auto" else "auto"):
                self._flash = security.permissions.ELEVATED_AUTO_REFUSAL

        @kb.add("c-c", filter=in_input)
        def _(event):
            buf.reset() if buf.text else self._ui_finish(KeyboardInterrupt())

        @kb.add("c-d", filter=in_input)
        def _(event):
            buf.delete() if buf.text else self._ui_finish(EOFError())

        # -- while Eustace works
        # eager: with the box in focus Esc also starts every Alt+key, and stopping must not wait to see whether
        # one follows
        @kb.add("escape", filter=in_busy, eager=True)
        @kb.add("c-c", filter=in_busy)
        def _(event):
            self._abort = True

        # -- a question with choices
        @kb.add("up", filter=in_menu)
        def _(event):
            n, i = len(self._request["options"]), self._request["index"]
            self._request["index"] = n - 1 if i is None else (i - 1) % n

        @kb.add("down", filter=in_menu)
        def _(event):
            n, i = len(self._request["options"]), self._request["index"]
            self._request["index"] = 0 if i is None else (i + 1) % n

        for digit in range(1, 10):
            @kb.add(str(digit), filter=in_menu)
            def _(event, digit=digit):
                if digit <= len(self._request["options"]):
                    self._request["index"] = digit - 1

        @kb.add("enter", filter=in_menu)
        def _(event):
            if self._request["index"] is not None:   # nothing is highlighted at first: a stray Enter cannot choose
                self._ui_finish(self._request["options"][self._request["index"]][0])

        @kb.add("escape", filter=in_menu)
        @kb.add("c-c", filter=in_menu)
        def _(event):
            self._ui_finish(None)

        @kb.add("v", filter=in_menu)
        def _(event):
            if self._request.get("allow_view"):
                self._ui_finish("view")

        @kb.add("c-v", filter=typing)
        def _(event):
            note = _paste_clipboard(buf)
            self._flash = note   # after the insert: any change to the box clears the note

        @kb.add("c-v", filter=in_line)
        def _(event):
            self._flash = _paste_clipboard(self.line_buf, one_line=True)

        # -- one typed line
        @kb.add("enter", filter=in_line)
        def _(event):
            text = self.line_buf.text.strip()
            self.line_buf.reset()
            self._ui_finish(text)

        @kb.add("escape", filter=in_line)
        @kb.add("c-c", filter=in_line)
        def _(event):
            self.line_buf.reset()
            self._ui_finish("")

        # -- always
        @kb.add("c-o")
        def _(event):
            self.details = not self.details

        @kb.add("c-b")
        def _(event):
            self.side = not self.side

        # -- scrolling the conversation. Up/Down and Home/End belong to the input box and the choices, so they
        # scroll only while Eustace works and nothing is typed in the box; with Ctrl held they always scroll.
        page = lambda: max(self._height() - 2, 1)

        @kb.add("pageup")
        def _(event):
            self.scroll_by(page())

        @kb.add("pagedown")
        def _(event):
            self.scroll_by(-page())

        @kb.add("c-up")
        @kb.add("up", filter=idle_box)
        def _(event):
            self.scroll_by(1)

        @kb.add("c-down")
        @kb.add("down", filter=idle_box)
        def _(event):
            self.scroll_by(-1)

        @kb.add("c-home")
        @kb.add("home", filter=idle_box)
        def _(event):
            self.scroll_by(MAX_TRANSCRIPT_LINES * 4)   # clamped to the oldest line when drawn

        @kb.add("c-end")
        @kb.add("end", filter=idle_box)
        def _(event):
            self.scroll = 0

        def prefix(lineno, wrap_count):
            return [("class:prompt", "> ")] if lineno == 0 and wrap_count == 0 else [("", "  ")]

        def line_prefix(lineno, wrap_count):
            return [("class:prompt", (self._request.get("prompt") or "> ") if lineno == 0 and wrap_count == 0 else "  ")]

        Point = toolset.files._need("prompt_toolkit.data_structures", ui.widgets.UI_FEATURE).Point
        def body_text():
            # The cursor row is counted from the very text handed back, on this thread: a count kept by
            # _body_text could be changed by another thread between this draw and the cursor being placed.
            try:
                out = self._body_text()
                self._last_row = sum(t.count("\n") for _, t, *_ in out)
                return out
            except Exception as e:
                self._last_row = 0
                return [("class:bad", f" (the conversation could not be drawn: {type(e).__name__}) ")]

        MouseEventType = toolset.files._need("prompt_toolkit.mouse_events", ui.widgets.UI_FEATURE).MouseEventType
        self.mouse = mouse_wanted()

        class Scrolling(controls.FormattedTextControl):
            """The wheel moves the conversation, over the conversation and over the side panel alike (the
            window's own scrolling would fight the cursor that keeps the newest line in view)."""
            def mouse_handler(control, mouse_event):
                if mouse_event.event_type == MouseEventType.SCROLL_UP:
                    self.scroll_by(WHEEL_LINES)
                    return None
                if mouse_event.event_type == MouseEventType.SCROLL_DOWN:
                    self.scroll_by(-WHEEL_LINES)
                    return None
                return super().mouse_handler(mouse_event)

        self.body = layout.Window(Scrolling(
            body_text, focusable=True, show_cursor=False, get_cursor_position=lambda: Point(0, self._last_row)),
            wrap_lines=False)
        soft_panel = "class:panel" if get_theme() == "soft" else ""
        self.editor = layout.Window(controls.BufferControl(buffer=buf), get_line_prefix=prefix, wrap_lines=True,
                                    height=layout.Dimension(min=1, max=8), dont_extend_height=True, style=soft_panel)
        self.line = layout.Window(controls.BufferControl(buffer=self.line_buf), get_line_prefix=line_prefix,
                                  wrap_lines=True, height=layout.Dimension(min=1, max=3), dont_extend_height=True,
                                  style=soft_panel)
        def rounded(inside):
            """A box with the same rounded corners as the panels in the conversation (prompt_toolkit's own Frame
            has square ones)."""
            edge = lambda char, **kw: layout.Window(char=lambda: ui.status._sym(char), style="class:frame.border " + panel, **kw)
            return layout.HSplit([
                layout.VSplit([edge("╭", width=1, height=1), edge("─", height=1), edge("╮", width=1, height=1)]),
                layout.VSplit([edge("│", width=1), inside, edge("│", width=1)]),
                layout.VSplit([edge("╰", width=1, height=1), edge("─", height=1), edge("╯", width=1, height=1)]),
            ])

        def guarded(fn):
            """A part that fails to draw shows a short note in its place; the rest of the screen keeps working."""
            def draw():
                try:
                    return [(style, ui.status._sym(shown), *rest) for style, shown, *rest in fn()]
                except Exception as e:
                    return [("class:bad", f" (this part could not be drawn: {type(e).__name__}) ")]
            return draw

        text = lambda fn, **kw: layout.Window(Scrolling(guarded(fn)), dont_extend_height=True, **kw)
        when = layout.ConditionalContainer
        side_on = filters.Condition(self.side_shown)
        soft = get_theme() == "soft"
        panel = "class:panel" if soft else ""
        # hidden while a question waits for its answer: nothing is running then
        self.status_row = when(text(self._status_text, height=1),
                               filter=in_busy & filters.Condition(lambda: self.status is not None))
        # In the soft theme the gap beside the side panel carries the panel's shade: left on the ground color
        # it was a dark strip between the input box and the panel.
        self.gap = layout.Window(width=1, char=" " if soft else "│", style=panel or "class:bar.rule")
        root = layout.HSplit([
            when(text(self._il5_text, height=1, style="class:il5"), filter=filters.Condition(lambda: bool(self._il5_rows()))),
            text(self._bar_text, height=1, style=panel),
            # with its own shade the bar needs no rule under it; on the console's ground the rule separates it
            layout.Window(height=1, char=" " if soft else "─", style="class:bar.rule"),
            # The side panel runs from the bar down to the key row. Everything the person reads or answers
            # (the conversation, a question, the input box) shares the column beside it and never runs under it.
            layout.VSplit([
                layout.HSplit([
                    self.body,
                    self.status_row,
                    when(text(self._queued_text), filter=filters.Condition(lambda: bool(self.queued))),
                    when(rounded(self.editor), filter=typing),
                    when(text(lambda: _suggestion_rows(buf)), filter=typing & has_suggestions),
                    when(text(self._menu_text), filter=in_menu),
                    when(rounded(self.line), filter=in_line),
                ]),
                when(self.gap, filter=side_on),
                when(layout.Window(Scrolling(guarded(self._side_text)), width=SIDE_PANEL_WIDTH, style=panel),
                     filter=side_on),
            ]),
            text(self._hint_text, height=1),
        ], style="class:screen" if soft else "")
        style = toolset.files._need("prompt_toolkit.styles", ui.widgets.UI_FEATURE).Style.from_dict(_FS_STYLE)
        self.app = pt.Application(layout=layout.Layout(root, focused_element=self.editor), key_bindings=kb, style=style,
                                  full_screen=True, mouse_support=self.mouse, input=ui.widgets._UI_IO["input"], output=ui.widgets._UI_IO["output"])
        self.app.ttimeoutlen = 0.05

    # ---- what each part of the screen shows ---------------------------------------------------------

    def _size(self):
        return self.app.output.get_size()

    def body_size(self) -> tuple[int, int]:
        """(columns, rows) Rich may draw on: the conversation area, less one spare column so nothing wraps."""
        try:
            size = self._size()
            columns = size.columns - (SIDE_PANEL_WIDTH + 1 if self.side_shown() else 0)
            return max(columns, 20) - 1, max(size.rows - 7 - self._il5_rows(), 5)
        except Exception:
            return 99, 30

    def _height(self) -> int:
        info = self.body.render_info
        return info.window_height if info else max(self._size().rows - 7 - self._il5_rows(), 3)

    def _reflow_if_resized(self, width: int) -> None:
        now = time.monotonic()
        if width != self._seen_width:
            self._seen_width, self._width_since = width, now
        if not self.transcript.stale(width):
            return
        if now - self._width_since >= RESIZE_SETTLE_SECONDS:
            self.transcript.reflow(width, _printed_at)
        else:
            try:
                self.app.loop.call_later(RESIZE_SETTLE_SECONDS, self.app.invalidate)
            except Exception:
                pass   # not running yet: the next draw does it

    def _body_text(self):
        self._reflow_if_resized(self.body_size()[0])
        width, height = self.body_size()[0] + 1, self._height()
        rows = self.transcript.visible(self.details)
        if self.preview and self.scroll == 0:
            tail = []
            for raw in self.preview.splitlines()[-height:]:
                while cell_len(raw) > width - 6:
                    tail.append(raw[:width - 6])
                    raw = raw[width - 6:]
                tail.append(raw)
            rows = rows + [[]] + [[("class:preview", "  " + t)] for t in tail[-max(height // 2, 3):]]
        # Scrolled back, the lines being read stay put while new ones arrive below them. A redraw at another
        # width or with details switched has different rows, so it keeps the distance from the newest instead.
        # Only lines that arrived after a draw that was already scrolled back count: the draw before the first
        # scroll key may be older than the newest lines, and those must not push the view further back.
        seen = (len(rows), self.details, width)
        if self.scroll and self._rows_seen and self._rows_seen[1:] == seen[1:] and seen[0] > self._rows_seen[0] and self._seen_scrolled:
            self.scroll += seen[0] - self._rows_seen[0]
        self._rows_seen, self._seen_scrolled = seen, bool(self.scroll)
        self.scroll = max(min(self.scroll, len(rows) - height), 0)
        end = len(rows) - self.scroll
        # A few rows more than fit: the window may be taller than it was when its height was last measured.
        # The cursor sits on the last row, so the window always scrolls to show the newest line.
        shown = rows[max(end - height - 12, 0):end]
        shown = [[]] * (height - len(shown)) + shown   # short conversations sit at the bottom, by the input
        out: list[tuple[str, str]] = []
        for row in shown:
            out.extend(row)
            out.append(("", "\n"))
        return out[:-1]

    def scroll_by(self, lines: int) -> None:
        """Moves the conversation: positive goes back toward older lines, negative toward the newest. Going past
        either end stops there (the far end is clamped when the conversation is drawn)."""
        self.scroll = max(self.scroll + lines, 0)
        self.invalidate()

    def side_fits(self) -> bool:
        """Whether the window is wide enough for the side panel and the user has not switched it off."""
        return self.side and self._size().columns >= SIDE_PANEL_MIN_COLUMNS

    def side_shown(self) -> bool:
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

    def side_note_rows(self) -> int:
        """The rows Eustace's notes can fill before they would be cut: the panel's, less the progress above them,
        their own heading and what is always kept for the user's list."""
        rows = max(self._size().rows - 3 - self._il5_rows(), 1) + 1
        lines = lambda parts: sum(text.count("\n") for _, text in parts)
        return rows - lines(self._side_progress()) - min(lines(self._side_todos(rows)), SIDE_TODO_MIN_ROWS) - 2

    def _side_text(self):
        """Top to bottom: Eustace's progress on the plan, its notes, the files of this request, the user's own
        list. A part with nothing in it takes no room. When they do not all fit, the user's list gives up rows
        first, down to SIDE_TODO_MIN_ROWS. Then the files show fewer names, and then none: they are in the
        conversation and under /open as well. Last, Eustace's notes are cut to the rows that are left, and left
        out when those are fewer than SIDE_NOTES_MIN_ROWS: /scratchpad shows all of them."""
        rows = max(self._size().rows - 3 - self._il5_rows(), 1) + 1   # under the bar and its rule, above the key row; the first blank row is dropped
        lines = lambda parts: sum(text.count("\n") for _, text in parts)
        floor = min(lines(self._side_todos(rows)), SIDE_TODO_MIN_ROWS)
        notes = self._side_notes()
        progress = self._side_progress()
        for most in (8, 3, 1, 0):
            above = progress + notes + self._side_files(most)
            if lines(above) + floor <= rows:
                break
        else:
            if notes:
                room = rows - floor - lines(progress)
                above = progress + (self._side_notes(room) if room >= SIDE_NOTES_MIN_ROWS else [])
        out = above + self._side_todos(max(rows - lines(above), 3))
        return [(out[0][0], out[0][1][1:])] + out[1:] if out else []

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

    def _menu_text(self):
        """A question and its choices, wrapped to the conversation's width: a long one takes more rows, it is
        never cut off and never runs under the side panel."""
        req = self._request
        room = self.body_size()[0] - 1
        parts = [("class:question", f" {row}\n") for row in _wrap_cells(req.get("question", ""), room)]
        options = req.get("options", [])
        first, last = ui.widgets._menu_window(len(options), req.get("index"))
        if first:
            parts.append(("class:hint", f"   ↑ {first} more\n"))
        for i, (_, label) in list(enumerate(options))[first:last]:
            style = "class:pick.current" if i == req.get("index") else ""
            lead = f" {'❯' if style else ' '} {i + 1}. "
            click = self._menu_click(i)
            for n, row in enumerate(_wrap_cells(label, room - cell_len(lead) - 1)):
                parts.append((style, f"{lead if n == 0 else ' ' * cell_len(lead)}{row} \n", click))
        if last < len(options):
            parts.append(("class:hint", f"   ↓ {len(options) - last} more\n"))
        parts += [("class:hint", f"      {row}\n")
                  for row in [""] * bool(req.get("notes")) + ui.widgets._menu_note_rows(req.get("notes"), options, req.get("index"), room - 6)]
        return parts[:-1] + [(parts[-1][0], parts[-1][1].rstrip("\n"), *parts[-1][2:])]

    def _menu_click(self, i: int):
        """A click on a choice highlights it; a click on the highlighted one confirms it, like Enter. One stray
        click never chooses, the same as a stray Enter with nothing highlighted."""
        mouse_up = toolset.files._need("prompt_toolkit.mouse_events", ui.widgets.UI_FEATURE).MouseEventType.MOUSE_UP

        def handler(mouse_event):
            if mouse_event.event_type != mouse_up or self.mode != "menu":
                return NotImplemented
            if self._request.get("index") == i:
                self._ui_finish(self._request["options"][i][0])
            else:
                self._request["index"] = i
            return None
        return handler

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

    # ---- called from the worker thread --------------------------------------------------------------

    def invalidate(self) -> None:
        try:
            self.app.invalidate()   # safe from any thread; a no-op before the view starts
        except Exception:
            pass

    def _ask(self, mode: str, focus, **request):
        if self.closed:
            raise EOFError()
        self._answered.clear()
        self._result = None

        def begin():
            self._request = request
            self._abort = False
            if request.get("prefill") and not self.input_buf.text:
                self.input_buf.text = request["prefill"]
                self.input_buf.cursor_position = len(request["prefill"])
            self.mode = mode
            self.app.layout.focus(focus)
            self.app.invalidate()

        self.app.loop.call_soon_threadsafe(begin)
        self._answered.wait()
        if isinstance(self._result, BaseException):
            raise self._result
        return self._result

    def _ui_finish(self, result) -> None:
        self.mode = "busy"
        self._request = {}
        self.app.layout.focus(self.editor)
        self._result = result
        self._answered.set()

    def read_input(self, prefill: str = "") -> str:
        """What the user sends next: the oldest message sent while Eustace worked that no request took, or else
        what is typed now. prefill is put in the box first, unless something is typed there already."""
        if self.queued and not self.closed:
            self.started = self.started or not self.queued[0].lstrip().startswith("/")
            return self.queued.popleft()
        return self._ask("input", self.editor, prefill=prefill)

    def take_steering(self) -> list[str]:
        """The messages sent while Eustace worked, for the request under way to take in. A command (/...) cannot
        join a request: it and whatever was sent after it wait until the request is done."""
        taken = []
        while self.queued and not self.queued[0].lstrip().startswith("/"):
            taken.append(self.queued.popleft())
        if taken:
            self.invalidate()
        return taken

    def unsend(self) -> None:
        """Puts what was sent while Eustace worked back in the box, ahead of what is typed there: the request
        was stopped or failed, and nothing may be sent by itself after that."""
        back = []
        while self.queued:
            back.append(self.queued.popleft())
        if not back:
            return

        def restore():
            text = "\n".join(back + ([self.input_buf.text] if self.input_buf.text else []))
            self.input_buf.text, self.input_buf.cursor_position = text, len(text)
            self.app.invalidate()

        try:
            self.app.loop.call_soon_threadsafe(restore)
        except Exception:
            pass   # the view is not running: there is no box to put it back in

    def ask_menu(self, question: str, options: list[tuple[str, str]], allow_view: bool = False,
                 index: int | None = None, notes: dict[str, str] | None = None) -> str | None:
        return self._ask("menu", self.body, question=question, options=options, index=index, allow_view=allow_view,
                         notes=notes)

    def ask_line(self, prompt: str) -> str:
        return self._ask("line", self.line, prompt=prompt)

    def check_abort(self) -> None:
        if self._abort:
            self._abort = False
            raise KeyboardInterrupt("Aborted via ESC key")

    def set_status(self, text: str | None) -> None:
        self.status, self.frame = text, 0
        self.invalidate()
        if text is not None and not self._animating:
            # The wait for the model draws the star's frames itself (tick); while a tool runs nothing does,
            # so the view keeps the mark moving on its own clock.
            self._animating = True
            try:
                self.app.loop.call_soon_threadsafe(self._ui_animate)
            except Exception:
                self._animating = False   # the view is not running (a test, or it has closed)

    def _ui_animate(self) -> None:
        if self.status is None or self.closed:
            self._animating = False
            return
        self.tick()
        self.app.loop.call_later(ui.star.STAR_FRAME_SECONDS, self._ui_animate)

    def tick(self) -> None:
        now = time.monotonic()
        if self.status is not None and now - self._drawn >= ui.star.STAR_FRAME_SECONDS * 0.8:
            self.frame += 1
            self._drawn = now
            self.invalidate()

    def set_preview(self, text: str) -> None:
        self.preview = text
        self.invalidate()

    def close(self) -> None:
        """Ends the view (the session is over, or the worker failed)."""
        self.closed = True
        try:
            self.app.loop.call_soon_threadsafe(lambda: self.app.is_running and self.app.exit())
        except Exception:
            pass

    # ---- running --------------------------------------------------------------------------------------

    def run(self, work) -> None:
        """Shows the view and runs work() on the worker thread; returns when work() has finished."""
        def worker():
            try:
                toolset.files._need("pythoncom", "Outlook support").CoInitialize()   # Outlook's COM objects live on this thread
            except Exception:
                pass
            try:
                work()
            except BaseException as e:
                self.error = e
            finally:
                self.close()

        thread = threading.Thread(target=worker, name="eustace-session", daemon=True)
        try:
            self.app.run(pre_run=thread.start)
        finally:
            # If the view itself failed, release a worker that is waiting for an answer
            self.closed = True
            self._result = EOFError()
            self._answered.set()
        thread.join(timeout=5)


_ENABLE_QUICK_EDIT_MODE, _ENABLE_EXTENDED_FLAGS = 0x0040, 0x0080


def _console_input_mode() -> int | None:
    """The console's input mode, or None when there is no console to ask (a pipe, a test)."""
    try:
        mode = wintypes.DWORD()
        if toolset.desktop._kernel32.GetConsoleMode(toolset.desktop._kernel32.GetStdHandle(ui.esc._STD_INPUT_HANDLE), ctypes.byref(mode)):
            return int(mode.value)
    except Exception:
        pass
    return None


def _set_console_input_mode(mode: int) -> None:
    try:
        toolset.desktop._kernel32.SetConsoleMode(toolset.desktop._kernel32.GetStdHandle(ui.esc._STD_INPUT_HANDLE), wintypes.DWORD(mode))
    except Exception:
        pass


def _run_fullscreen(session) -> None:
    """Runs session() inside the full-screen view, then puts the plain console back."""
    global SCREEN
    plain = core.term.console
    screen = _Screen()
    SCREEN, core.term.console = screen, screen.console
    # The classic console keeps mouse drags for selecting text (Quick Edit) and never passes the wheel on while
    # it does. With the mouse on, Quick Edit is off while the view runs and the window gets exactly its old
    # mode back afterward, so selecting works again at the prompt Eustace returns to.
    saved_mode = _console_input_mode() if screen.mouse else None
    if saved_mode is not None:
        _set_console_input_mode((saved_mode | _ENABLE_EXTENDED_FLAGS) & ~_ENABLE_QUICK_EDIT_MODE)
    # Anything a library writes to stderr would be drawn straight over the view; it goes to the log instead
    saved_stderr, sys.stderr = sys.stderr, core.log._LogStream()
    try:
        screen.run(session)
    finally:
        SCREEN, core.term.console = None, plain
        try:
            sys.stderr.flush()
        finally:
            sys.stderr = saved_stderr
        if saved_mode is not None:
            _set_console_input_mode(saved_mode)
    if screen.error is not None and not isinstance(screen.error, (SystemExit, ui.commands._Quit, EOFError)):
        raise screen.error
