"""The console everything is printed to, and the one place a control character is kept from reaching the window."""
import ctypes
import re

from rich.console import Console as _RichConsole
from rich.segment import Segment

import eustace.core.models  # noqa: F401  (the module before this one: see eustace/__init__.py)

# What a terminal acts on instead of showing (escape, the one-byte CSI 0x9b, bell, backspace, carriage return).
_TERMINAL = "\x00-\x08\x0b-\x1f\x7f-\x9f"
# What draws nothing or reorders what is drawn: zero-width space, word joiner, the byte order mark, the line and
# paragraph separators, and the bidi embeddings, overrides and isolates. The zero-width joiners and the
# left-to-right and right-to-left marks stay: emoji and right-to-left writing need them, and they move nothing far.
_UNSEEN = r"\u200b\u2028\u2029\u202a-\u202e\u2060\u2066-\u2069\ufeff"   # spelled for re, not for Python
_ACTED_ON = re.compile(f"[{_TERMINAL}]")
_NOT_SHOWN = re.compile(f"[{_TERMINAL}{_UNSEEN}]")


def _written_out(match) -> str:
    o = ord(match.group())
    return f"\\x{o:02x}" if o < 0x100 else f"\\u{o:04x}"


def visible_controls(text) -> str:
    """text with every character that would act, hide or reorder written out (\\x1b, \\u202e), so what is shown is
    what is there. Newline and tab stay. This is for names, commands and previews somebody approves."""
    return _NOT_SHOWN.sub(_written_out, str(text))


class Console(_RichConsole):
    """Rich's console, for every view. Whatever is printed, and from wherever its text came, no piece of text
    reaches the window with a control character in it: each is written out instead. Rich's own cursor and color
    codes are not text and pass. A print that forgot to clean a file name, a subject or a tool name is covered."""

    def render(self, renderable, options=None):
        for segment in super().render(renderable, options):
            text = segment.text
            if segment.control or text == "\r" or not _ACTED_ON.search(text):   # "\r" alone is print(end="\r")
                yield segment
            else:
                yield Segment(_ACTED_ON.sub(_written_out, text), segment.style)


def forget_typed_ahead() -> None:
    """Drops the keys pressed (or pasted) before a question was on the screen, so only what is typed after reading
    it answers it. Input that is piped in is not a keyboard and is left alone: Windows refuses the call for it."""
    try:
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.FlushConsoleInputBuffer(kernel32.GetStdHandle(-10))
    except (OSError, AttributeError):
        pass


console = Console()
