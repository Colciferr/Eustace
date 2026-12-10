"""Whether the star can be shown, and the status line."""

import atexit
from rich import box
from rich.markup import escape

import eustace.ui.title  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, install, ui


def _star_reason() -> tuple[bool, str]:
    """(whether the star can be shown, why), decided fresh so a font change takes effect at the next message."""
    mode = ui.star.get_star_mode()
    if mode == "off":
        return False, 'switched off ("star": "off" in config.json)'
    if not ui.widgets._ui_enabled():
        return False, "the plain prompt is in use"
    if mode == "on":
        return True, f'"star": "on" in config.json (this needs {install.font.STAR_FONT_FAMILY} as the window\'s font)'
    if ui.star._console_is_hosted():
        return install.wtfont._wt_star_reason()
    face = ui.star._console_font_face()
    if face == install.font.STAR_FONT_FAMILY:
        return True, f"this window's font is {install.font.STAR_FONT_FAMILY}"
    return False, (f"this window's font is {face or 'unknown'} and could not be switched to {install.font.STAR_FONT_FAMILY}; "
                   "run  eustace --install-font  and start Eustace again")


def _console_lacks_star_font() -> bool:
    """True in a classic console window whose font is not the star font (and config.json does not vouch for it
    with "star": "on"). A hosted terminal finds missing characters in other fonts and lines them up itself."""
    return ui.star.get_star_mode() != "on" and not ui.star._console_is_hosted() and ui.star._console_font_face() != install.font.STAR_FONT_FAMILY


def _refresh_star() -> bool:
    ui.star._STAR["on"] = _star_reason()[0]
    ui.star._STAR["plain"] = not ui.star._STAR["on"] and _console_lacks_star_font()
    return ui.star._STAR["on"]


def _panel_box():
    """The box for a panel: rounded corners in the star font, square ones in a console font that lacks the
    rounded ones (the full-screen view replaces them as it draws; the plain prompt prints straight to the
    console, so the choice is made here)."""
    return box.SQUARE if ui.star._STAR["plain"] else box.ROUNDED


def _sym(text: str) -> str:
    """text as the full-screen view shows it: unchanged in the star font, with plain stand-ins otherwise."""
    return text.translate(ui.star._PLAIN_SYMBOLS) if ui.star._STAR["plain"] else text


def _show_status_line(text: str) -> None:
    """The transient line shown while waiting for the model: the full-screen view's status row (where the star
    turns), or one dim line at the plain prompt. _clear_status_line takes it away."""
    if core.env.HEADLESS:
        return   # nobody is watching, and the line would end up in whatever file collects the run's messages
    if ui.screen.SCREEN is not None:
        ui.screen.SCREEN.set_status(text.replace(" (press ESC or Ctrl+C to stop)", ""))  # the key hints already say so
        return
    core.term.console.print(f"  [dim cyan]{escape(text)}[/dim cyan]", end="\r")


def _star_tick() -> None:
    """Draws the next frame of the star if a status line is showing and a frame's time has passed."""
    if ui.screen.SCREEN is not None:
        ui.screen.SCREEN.tick()


def _clear_status_line() -> None:
    """Blanks the transient status line."""
    if core.env.HEADLESS:
        return
    if ui.screen.SCREEN is not None:
        ui.screen.SCREEN.set_status(None)
        return
    print(" " * 70, end="\r", flush=True)


def _abandon_status_line() -> None:
    """Safety net for exits that skipped _clear_status_line."""
    if ui.screen.SCREEN is not None:
        ui.screen.SCREEN.set_status(None)


atexit.register(_abandon_status_line)
