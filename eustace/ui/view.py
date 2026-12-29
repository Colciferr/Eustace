"""What the rest of Eustace may ask of the full-screen view.

View is the whole interface: a view is one class that offers these methods, and nothing outside the module a view
is written in may use anything else of the running view. Eustace has two: _WindowView in eustace/ui/window_view.py,
a window of its own in Microsoft Edge, which is the one it shows, and _TextualView in eustace/ui/textual_view.py,
built with Textual, in the terminal, which it shows when it is asked to (--terminal, "view": "textual") or the
window cannot be opened. _view_class below is the one place that picks. Where neither can be shown Eustace is the
plain typed prompt (the view it had before these, built with prompt_toolkit, was retired in 3.8.0).

The view runs on the main thread. The session (the loop, the tools, the model's stream) runs on one worker thread
and reaches the view through SCREEN, which is None at the plain prompt."""

import ctypes
from ctypes import wintypes
import importlib
import os
import sys
from rich.markup import escape

import eustace.ui.widgets  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, security, toolset, ui


def _asked(question: str, options, notes) -> dict:
    """A menu's words as a view may draw them. The status row, a question and its choices are drawn by the
    view, not printed, so the console's own cleaning (core.term.Console) never sees them."""
    clean = core.term.visible_controls
    return dict(question=clean(question), options=[(key, clean(label)) for key, label in options],
                notes=notes and {key: clean(note) for key, note in notes.items()})


class View:
    """The full-screen view, as the rest of the program sees it. Unless a method says otherwise it is called from
    the worker thread, and may be called at any moment while the view runs."""

    console = None                        # a rich Console that prints into the conversation, as wide as it is shown
    error: BaseException | None = None    # what ended the session, once run() has returned
    mouse = False                         # whether the view takes the mouse (the wheel scrolls, a click picks)
    help_keys: tuple = ()                 # (key, what it does) rows for /help that only this view has
    preview = False                       # whether the view has the preview pane (eustace/ui/preview.py)

    @classmethod
    def available(cls) -> bool:
        """Whether this view can be shown on this PC (its library loads). May raise instead of answering False."""
        return True

    # ---- running: called on the main thread ---------------------------------------------------------

    def run(self, work) -> None:
        """Shows the view and runs work() on the worker thread. Returns when work() has finished; what ended it,
        if anything did, is left in self.error."""
        raise NotImplementedError

    def close(self) -> None:
        """Ends the view. Safe from any thread, and more than once. Questions still open raise EOFError."""
        raise NotImplementedError

    # ---- questions: each waits until the person answers ----------------------------------------------

    def read_input(self, prefill: str = "") -> str:
        """What the person sends next: the oldest message sent while Eustace worked that no request took, or
        else what is typed now. prefill is put in the box first, unless something is typed there already.
        Raises EOFError when the view closes, and KeyboardInterrupt on Ctrl+C in an empty box."""
        raise NotImplementedError

    def ask_menu(self, question: str, options: list[tuple[str, str]], allow_view: bool = False,
                 index: int | None = None, notes: dict[str, str] | None = None) -> str | None:
        """One choice from options, each (key, label). Returns the key, or None when the person backs out with
        Esc. index is the choice highlighted first, notes an explanation shown for the highlighted key, and
        allow_view lets Ctrl+O show the hidden detail lines while the question is open."""
        raise NotImplementedError

    def ask_line(self, prompt: str) -> str:
        """One typed line, shown after prompt."""
        raise NotImplementedError

    # ---- what was sent while Eustace worked ---------------------------------------------------------

    def take_steering(self) -> list[str]:
        """The messages sent while Eustace worked, for the request under way to take in. A command (/...) cannot
        join a request: it and whatever was sent after it wait until the request is done."""
        raise NotImplementedError

    def unsend(self) -> None:
        """Puts what was sent while Eustace worked back in the box, ahead of what is typed there."""
        raise NotImplementedError

    def check_abort(self) -> None:
        """Raises KeyboardInterrupt once if the person pressed Esc or Ctrl+C since the last question."""
        raise NotImplementedError

    def take_unshown(self) -> bool:
        """Whether what read_input last returned came from a button, not the box: a command the person did not
        type is not shown in the conversation as if they had. Answers True once."""
        raise NotImplementedError

    def show_card(self, kind: str, data: dict) -> bool:
        """Offers the view something to draw in its own way instead of as printed text: "approval" (what an
        approval is about, for the question that follows), "saved" (the files a request changed), "tip", "chart"
        (a chart for the conversation: its "data" as toolset.charts.chart_data gives it, and its "text"). True
        when the view has taken it; False leaves the caller to print it."""
        raise NotImplementedError

    # ---- what is shown ------------------------------------------------------------------------------

    def set_status(self, text: str | None) -> None:
        """The line that says what Eustace is doing, with the moving mark beside it. None takes it away."""
        raise NotImplementedError

    def tick(self) -> None:
        """Moves the mark on the status line one frame, if one is due. Called often while the model answers."""
        raise NotImplementedError

    def set_preview(self, text: str) -> None:
        """The reply as far as it has arrived, shown under the conversation until it is printed. "" clears it."""
        raise NotImplementedError

    def print_detail(self, markup: str) -> None:
        """Prints a line that only shows after Ctrl+O."""
        raise NotImplementedError

    def invalidate(self) -> None:
        """Something the view shows beside the conversation changed (the plan, the notes, the credits): draw
        again soon. Safe from any thread, and before the view runs."""
        raise NotImplementedError

    def clear(self, started: bool) -> None:
        """Empties the conversation for another one. started: whether that conversation has anything in it yet
        (the side panel stays off the start screen)."""
        raise NotImplementedError

    def plain_text(self) -> str:
        """Everything in the conversation, as text without colors."""
        raise NotImplementedError

    def offer(self, requests: list[str]) -> None:
        """Requests to start from, shown under an empty conversation: a click on one puts it in the box, to
        change or send. They go when the first message is sent. A view with nothing to click shows none."""
        raise NotImplementedError

    def greet(self) -> bool:
        """Plays the animation of a start again (/animation). False where the view has none."""
        raise NotImplementedError

    # ---- the side panel -----------------------------------------------------------------------------

    def side_fits(self) -> bool:
        """Whether the window is wide enough for the side panel."""
        raise NotImplementedError

    def side_shown(self) -> bool:
        """Whether the side panel is on the screen now."""
        raise NotImplementedError

    def side_note_rows(self) -> int:
        """How many rows the side panel has for the notes."""
        raise NotImplementedError


SCREEN: View | None = None   # the running view, or None at the plain prompt


class NoWindow(Exception):
    """The view in a window of its own could not be shown. Raised by its run() before any of the session has
    run, so the session can be run in another view instead."""


VIEWS = ("window", "textual")   # the first is the one shown when nothing says otherwise
_RETIRED = {"classic": "textual"}   # a view asked for by a name from before: the one it means now
_TEXTUAL: dict = {"failed": None, "told": False}   # why Textual could not be loaded, once that has failed; whether the user was told
_WINDOW: dict = {"failed": None, "told": False}    # the same for the view in an Edge window


def _view_asked() -> str:
    """The view the user named, or "" when nothing names one: --edge or --terminal on the command line, else
    EUSTACE_VIEW in the environment, else "view" in config.json."""
    if "--edge" in core.flags._ARGS:
        return "window"
    if "--terminal" in core.flags._ARGS:
        return "textual"
    value = os.environ.get("EUSTACE_VIEW", "").strip().lower() or str(core.config._read_config().get("view", "")).strip().lower()
    value = _RETIRED.get(value, value)
    return value if value in VIEWS else ""


def view_wanted() -> str:
    """Which view to show: "window" (a window of its own, in Microsoft Edge: eustace/ui/window_view.py), which is
    the one shown when nothing says otherwise, or "textual", the view in the terminal. See _view_asked for who
    says. "classic", the view retired in 3.8.0, means the one in the terminal."""
    return _view_asked() or VIEWS[0]


def _view_class() -> type[View] | None:
    """The class of the view Eustace shows. The one place that picks which. A view's module is loaded here, the
    first time a view is wanted: a run with -p, a piped run and the plain prompt never load one. A PC without
    Microsoft Edge gets the view in the terminal, and a PC where that one does not load either gets None: Eustace
    is then the plain typed prompt. The log says why each time, and so does the first line shown
    (_fallback_notice), so nobody is left wondering which screen they are looking at."""
    if view_wanted() == "window" and _WINDOW["failed"] is None:
        try:
            window = importlib.import_module("eustace.ui.window_view")._WindowView
            if window.available():
                return window
            _WINDOW["failed"] = "Microsoft Edge was not found on this PC."
        except Exception as e:
            _WINDOW["failed"] = f"{type(e).__name__}: {e}"[:300]
        security.paths.log_event("view_fallback", view="window", error=_WINDOW["failed"])
    if _TEXTUAL["failed"] is None:
        try:
            return importlib.import_module("eustace.ui.textual_view")._TextualView
        except Exception as e:
            _TEXTUAL["failed"] = f"{type(e).__name__}: {e}"[:300]
            security.paths.log_event("view_fallback", error=_TEXTUAL["failed"])
    return None


def _fallback_notice() -> str:
    """What to tell the user, once, when a view is shown only because the one asked for did not start, or none
    is; else ""."""
    if _TEXTUAL["failed"] is not None:   # the plain prompt: one line for it says enough, whatever became of the window
        if _TEXTUAL["told"]:
            return ""
        _TEXTUAL["told"] = _WINDOW["told"] = True
        return ("[yellow]This is Eustace's plain prompt: its full-screen view could not start on this PC.[/yellow]\n"
                f"[dim]Why: {escape(_TEXTUAL['failed'])}\nEustace works here too: you type, and it asks its questions as numbered "
                "lists. eustace --update latest puts a missing part back, and eustace --support writes a file with the reason in it.[/dim]")
    if _WINDOW["failed"] is not None and not _WINDOW["told"]:
        _WINDOW["told"] = True
        if not _view_asked() and "not found" in _WINDOW["failed"]:
            return ""   # nobody asked for the window and this PC has no Edge: the terminal view is simply the view here
        return ("[yellow]Eustace could not open its own window, so it is here instead.[/yellow]\n"
                f"[dim]Why: {escape(_WINDOW['failed'])}\nEverything works here too.[/dim]")
    return ""


def _new_view() -> View | None:
    """The view Eustace shows, or None where none can be shown."""
    made = _view_class()
    return made() if made is not None else None


def _typed() -> str:
    """One typed line for the plain yes/no questions: input() at the plain prompt, the docked line otherwise.
    A run with -p has nobody to type one, and what is piped in is the request, never an answer: every question
    gets the empty line, which each of them takes as no. At the plain prompt, keys pressed before the question was
    shown are dropped first: an answer is what is typed after reading it."""
    if core.env.HEADLESS:
        core.term.console.print()
        return ""
    if SCREEN is None:
        core.term.forget_typed_ahead()
        return input()
    answer = SCREEN.ask_line("")
    core.term.console.print(escape(security.paths._sanitize_for_display(answer)))  # ends the question's line in the conversation
    return answer


def _detail(markup: str) -> None:
    """A line that only shows after Ctrl+O in the full-screen view; the plain prompt does not print it."""
    if SCREEN is not None:
        SCREEN.print_detail(markup)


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
    screen = _new_view()
    if screen is None:   # no view can be shown on this PC: the session runs at the plain typed prompt, which says why first
        notice = _fallback_notice()
        if notice:
            plain.print(notice)
        return session()
    SCREEN, core.term.console = screen, screen.console
    # The classic console keeps mouse drags for selecting text (Quick Edit) and never passes the wheel on while
    # it does. With the mouse on, Quick Edit is off while the view runs and the window gets exactly its old
    # mode back afterward, so selecting works again at the prompt Eustace returns to.
    saved_mode = _console_input_mode() if screen.mouse else None
    if saved_mode is not None:
        _set_console_input_mode((saved_mode | _ENABLE_EXTENDED_FLAGS) & ~_ENABLE_QUICK_EDIT_MODE)
    # Anything a library writes to stderr would be drawn straight over the view; it goes to the log instead
    saved_stderr, sys.stderr = sys.stderr, core.log._LogStream()
    notice = _fallback_notice()

    def told():
        core.term.console.print(notice)
        session()
    no_window = None
    try:
        screen.run(told if notice else session)
    except NoWindow as e:
        no_window = str(e)
    finally:
        SCREEN, core.term.console = None, plain
        try:
            sys.stderr.flush()
        finally:
            sys.stderr = saved_stderr
        if saved_mode is not None:
            _set_console_input_mode(saved_mode)
    if no_window is not None:   # nothing of the session has run: it runs in the next view down instead
        _WINDOW["failed"] = no_window[:300]
        security.paths.log_event("view_fallback", view="window", error=_WINDOW["failed"])
        return _run_fullscreen(session)
    if screen.error is not None and not isinstance(screen.error, (SystemExit, ui.commands._Quit, EOFError)):
        raise screen.error
