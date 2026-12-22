"""The colors of the full-screen views, and the styles written with them.

The view in the terminal, built with Textual, is drawn with these, the preview pane's rows are
(eustace/ui/preview.py), and so are a few lines the slash commands print. This module knows nothing of a view's
library."""

import eustace.ui.view  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, ui

# The colors of the view in the terminal: an off-black ground with off-white text, so nothing is at full contrast,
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


SCREEN_CONSOLE = dict(force_terminal=True, color_system="truecolor", legacy_windows=False, highlight=False)   # how a view's own Rich console is made
