"""What an empty conversation shows, and sending a request."""

from datetime import datetime
import os
import re
from rich.markup import escape
from rich.padding import Padding
from rich.panel import Panel

import eustace.ui.tips  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, install, security, service, toolset, ui


def _greeting() -> str:
    hour = datetime.now().hour
    return "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening"


def _session_title(item: dict) -> str:
    """A saved conversation named by what was first asked, not by its file name."""
    return toolset.plan._clean_line(item.get("title") or "", 70) or str(item.get("name", ""))


def _session_when(item: dict) -> str:
    try:
        when = datetime.strptime(str(item.get("updated_at", "")), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return str(item.get("updated_at", ""))
    days = (datetime.now().date() - when.date()).days
    day = "Today" if days == 0 else "Yesterday" if days == 1 else when.strftime("%a") if 0 < days < 7 else when.strftime("%b %d")
    return f"{day} " + f"{when:%I:%M %p}".lstrip("0")   # the clock as the credits line says it (service.limits._clock)


def _standing_rules_line() -> str:
    """One row for the start screen naming what runs without asking because of a saved rule; "" when no rule is
    saved. A rule is saved once and works from then on, so it is shown at every start."""
    rules = security.permissions.get_allow_rules()
    if not rules:
        return ""
    shown = ", ".join(rules[:3]) + (f", and {len(rules) - 3} more" if len(rules) > 3 else "")
    return (f"[yellow]Runs without asking ({len(rules)} saved rule{'s' if len(rules) != 1 else ''}):[/yellow] "
            f"{escape(shown)} [dim]· /permissions lists and removes them[/dim]")


def _print_start_screen() -> None:
    """The full-screen view's opening: a greeting, where the user left off, and where to look for more. What
    Eustace can do is in /tips and the commands are in /help, so the first screen stays a few lines long."""
    core.term.console.print()
    core.term.console.print(f"  [bold]{_greeting()}. What do you need done?[/bold]")
    if security.permissions.ELEVATED:
        core.term.console.print()
        core.term.console.print("  [bold red]Running as Administrator.[/bold red] [red]Everything Eustace runs gets admin rights, "
                      "so it always asks first.[/red]")
    if core.env.DEV_MODE:
        core.term.console.print()
        core.term.console.print("  [bold yellow]DEV MODE: public Gemini API. Test data only. Never CUI / PII / PHI.[/bold yellow]")
    core.term.console.print()
    if install.shortcut.NOTICE["text"]:   # once, at the start that made the shortcut
        core.term.console.print(Padding(f"[green]{escape(install.shortcut.NOTICE['text'])}[/green]", (0, 2)))
        install.shortcut.NOTICE["text"] = ""
    last = ui.tips._last_conversation_line()
    if last:
        core.term.console.print("  " + last, no_wrap=True, overflow="ellipsis")
    if _standing_rules_line():
        core.term.console.print("  " + _standing_rules_line(), no_wrap=True, overflow="ellipsis")
    ui.commands.say_update("  ")
    core.term.console.print(Padding(f"{ui.tips.start_pointers()}\n[dim]{ui.tips.AI_NOTICE}[/dim]", (0, 2)))   # a narrow window wraps it inside the margin
    core.term.console.print()
    if ui.view.SCREEN is not None:
        ui.view.SCREEN.offer(ui.tips.starters())


def _print_banner() -> None:
    """The plain prompt's startup panel."""
    if core.env.DEV_MODE:
        title_line = (
            f"[bold yellow]Eustace v{core.base.VERSION} — DEV MODE: public Gemini API[/bold yellow] "
            f"([dim]{escape(core.models.MODEL)}[/dim])\n"
            f"[bold yellow]Test data only. Never CUI / PII / PHI. Config: {escape(core.env.EUSTACE_HOME)}[/bold yellow]\n"
        )
    else:
        title_line = f"[bold cyan]GenAI.mil CLI — Eustace v{core.base.VERSION}[/bold cyan] ([dim]{escape(core.models.MODEL)}[/dim])\n"
    if security.permissions.ELEVATED:
        title_line += ("[bold red]!  Running as Administrator (elevated)[/bold red]\n"
                       "[red]   Everything Eustace runs gets admin rights. Auto mode is off for this session.[/red]\n")
    il5 = core.backend.il5_banner(min(core.term.console.width, 80))
    if il5:
        core.term.console.print(il5, style=f"bold {core.backend.IL5_BANNER_COLORS[0]} on {core.backend.IL5_BANNER_COLORS[1]}", markup=False, highlight=False)
    core.term.console.print(
        Panel.fit(
            title_line
            + f"[dim]Folder:[/dim] {escape(os.getcwd())}\n"
            + ui.tips.start_pointers() + "\n"
            f"[dim]{ui.tips.AI_NOTICE}[/dim]"
            + ("\n[bold yellow]Auto mode is on[/bold yellow] [dim](started with --auto)[/dim]" if security.permissions.PERMISSION_MODE == "auto" else ""),
            border_style=ui.star._accent(),
        )
    )


def _print_where_things_stand() -> None:
    """Under the plain prompt's panel, which has no side panel: the last conversation and the to-do list."""
    last = ui.tips._last_conversation_line()
    if last:
        core.term.console.print(last, no_wrap=True, overflow="ellipsis")
    if toolset.todo.todo_open():
        core.term.console.print(f"[dim]Your list has {toolset.todo.todo_open()} to do:[/dim] [cyan]/todo[/cyan] [dim]shows it[/dim]")
    if _standing_rules_line():
        core.term.console.print(_standing_rules_line(), no_wrap=True, overflow="ellipsis")
    ui.commands.say_update()


def _check_saved_model() -> None:
    """A chat-only model saved earlier (by typing its short name into /model) makes Eustace answer as a plain
    chatbot with no tools. Move to its tool-enabled twin when there is one; otherwise say so plainly."""
    pass  # (its names live in other modules now)
    better = core.models.tool_enabled_model(core.models.MODEL)
    if better != core.models.MODEL:
        core.term.console.print(f"  [yellow]Your saved model, {escape(core.models.MODEL)}, is chat only. Switched to {escape(better)} so "
                      "Eustace can use its tools.[/yellow]")
        core.models.MODEL = better
        core.config._update_config(model=core.models.MODEL)
    elif core.models.is_chat_only(core.models.MODEL):
        core.term.console.print(f"  [bold yellow]{escape(core.models.chat_only_warning(core.models.MODEL))}[/bold yellow]")


def _submit(state: dict, user_input: str) -> bool | None:
    """Carries out one thing the user typed: a command, a skill's shortcut, or a request of the model. Returns
    whether a request was answered in full; None when nothing was sent to the model."""
    raw_input = user_input.splitlines()[0]
    word, _, arg = user_input.partition(" ")
    name = ui.tips._COMMAND_ALIASES.get(word.lower(), word.lower())
    if name in ui.tips.COMMANDS:
        ui.tips.note_feature_use(name)
        user_input = ui.tips.COMMANDS[name][1](state, arg.strip())
    elif name.startswith("/") and name[1:] in agent.skills.SKILLS:
        ui.tips.note_feature_use(name)
        user_input = ui.tips._skill_invocation(name[1:], arg.strip())
    elif re.fullmatch(r"/[a-z]+", name) and "\n" not in user_input:
        core.term.console.print(f"[dim yellow]Unknown command {escape(word)}. Type /help for the list.[/dim yellow]")
        return None
    if user_input is None:
        return None

    # an "okay" is sent with no tools (_is_acknowledgment_turn reads the message as typed): nothing to plan there
    budget = "" if agent.calls._ACKNOWLEDGMENT.fullmatch(user_input.strip()) else service.limits.budget_note()
    note = "\n".join(part for part in (state.pop("pending_note", ""), budget) if part)
    content = f"[Note from Eustace: {note}]\n\n{user_input}" if note else user_input
    mark = state.pop("pending_mark", None)   # what is known about this request beyond its text (see agent.cost.MARK)
    state["messages"].append({"role": "user", "content": content, **({agent.cost.MARK: mark} if mark else {})})
    finished = agent.loop.run_agent_turn(state["messages"], request=raw_input)
    agent.sessions.save_session(state["messages"], quiet=True)   # every request ends in this conversation's autosave file
    ui.tips._reload_instructions(state)
    return finished
