"""The session loop, a run with -p, and main()."""

from datetime import datetime
import os
import sys
from rich.markup import escape

import eustace.program.support  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, install, program, security, service, toolset, ui


def _note_start() -> None:
    """Start-of-run housekeeping that leaves a trace: conversations past
    their keep time go, and the start (and a change of version since the last one) is recorded."""
    for problem in core.policy.POLICY_PROBLEMS:   # found as the policy was read, before there was a log to write to
        install.font._LOG.warning("PC policy: %s", problem)
    security.checkpoints.prune_checkpoints()
    agent.sessions._prune_autosaves()
    before = core.config._read_config().get("last_version")
    if before != core.base.VERSION:
        if isinstance(before, str) and before:
            security.paths.log_event("version_changed", before=before, after=core.base.VERSION)
        try:
            core.config._update_config(last_version=core.base.VERSION)
        except Exception:
            pass
    security.paths.log_event("start", policy=sorted(k for k, v in core.policy.POLICY.items() if v),
              policy_problems=list(core.policy.POLICY_PROBLEMS) or None, allow_rules=len(security.permissions.get_allow_rules()),
              key=core.key.key_at_rest(), keep_days=agent.sessions.get_keep_days())


def _session() -> None:
    """One sitting: the opening screen, then requests until the user leaves. Runs on the worker thread in the
    full-screen view and on the main thread at the plain prompt."""
    if ui.view.SCREEN is None:
        ui.startscreen._print_banner()
    state = {"messages": [{"role": "system", "content": agent.trim.build_system_prompt()}]}  # also loads skills, which may ask
    ui.tips._print_opening()
    if core.backend.API_URL_WARNING:
        core.term.console.print(f"[yellow]{escape(core.backend.API_URL_WARNING)}[/yellow]")
    if install.wtfont._WT_STAR.pop("wrote", False):
        core.term.console.print(install.wtfont.WT_FONT_NOTE)
    ui.startscreen._check_saved_model()
    if core.env.START_IN_AUTO_MODE and core.policy.POLICY["no_auto"]:
        core.term.console.print(f"[yellow]--auto was ignored: {core.policy.POLICY_SAYS[0].lower() + core.policy.POLICY_SAYS[1:]} switched auto mode off.[/yellow]")
    elif security.permissions.ELEVATED and core.env.START_IN_AUTO_MODE:
        core.term.console.print("[yellow]--auto was ignored: auto mode isn't available while Eustace runs as Administrator.\n"
                      "Start Eustace from a normal (non-elevated) PowerShell window to use it.[/yellow]")
    _note_start()

    while True:
        try:
            user_input = ui.commands._read_user_input(state["messages"], state.pop("prefill", "")).strip()
            if user_input and ui.startscreen._submit(state, user_input):
                # one line under a reply at most: a tip the request earned, or else the offer to keep the work as a skill
                if not ui.tips.offer_tip(state, user_input) and not user_input.startswith("/"):
                    ui.skillify.offer_skill(state)
            ui.commands.say_update()   # a release found after the start screen was drawn
        except ui.commands._Quit:
            core.term.console.print("[dim]Goodbye![/dim]")
            break
        except KeyboardInterrupt:
            agent.loop._unsend()
            core.term.console.print("\n[dim yellow]Interrupted. Type /exit to quit, or enter your next prompt.[/dim yellow]")
            continue
        except EOFError:
            core.term.console.print("\n[dim]Goodbye![/dim]")
            break
        except Exception as e:
            agent.loop._unsend()
            core.term.console.print(f"\n[bold red]Error:[/bold red] {escape(str(e))}")
            if state["messages"] and state["messages"][-1].get("role") == "user":
                state["messages"].pop()



# ---------------------------------------------------------------------
# HEADLESS (eustace -p "request"): one request with no window, for scripts and Task Scheduler. The answer is the
# only thing written to standard output. Nobody is there to ask, so every question Eustace has is answered no
# (see HEADLESS_DENIED), and the conversation is saved like any other: /resume in the window picks it up.
# ---------------------------------------------------------------------

MAX_PIPED_CHARS = 200_000


def _console_code_page(of_output: bool) -> str | None:
    """The code page of the console Eustace was started from ("cp437"), or None when there is none. It is what
    PowerShell reads a program's piped output as, whatever Python would have written by default."""
    try:
        number = toolset.desktop._kernel32.GetConsoleOutputCP() if of_output else toolset.desktop._kernel32.GetConsoleCP()
        return f"cp{number}" if isinstance(number, int) and number > 0 else None
    except Exception:
        return None


def _piped_text() -> str:
    """What was piped to Eustace, or "" when its input is the keyboard or there is none (Task Scheduler). Read as
    UTF-8 when it is that, and else in the console's code page."""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return ""
        raw = sys.stdin.buffer.read(MAX_PIPED_CHARS * 4 + 1)
    except (OSError, ValueError, AttributeError):
        return ""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return raw.decode(_console_code_page(of_output=False) or "mbcs", errors="replace")
        except LookupError:
            return raw.decode("latin-1")


def _headless_request(asked: str | None, piped: str) -> tuple[str, str]:
    """(the request to send, why there is none). What was piped in follows what was asked, marked as piped."""
    asked, piped = (asked or "").strip(), piped.strip()
    if len(piped) > MAX_PIPED_CHARS:
        return "", f"What was piped in is longer than {MAX_PIPED_CHARS:,} characters. Save it to a file and name the file in the request."
    if not asked and not piped:
        return "", 'Nothing to do: -p takes a request, such as  eustace -p "Summarize notes.docx"'
    if asked and piped:
        return f"{asked}\n\n[Piped to Eustace with this request:]\n{piped}", ""
    return asked or piped, ""


def _answer_stream(stream):
    """Standard output set up for the answer. Piped, it is written in the console's code page (UTF-8 with no
    console, or when PYTHONIOENCODING or PYTHONUTF8 says so), and a character that page lacks becomes a question
    mark instead of ending the run with an encoding error."""
    try:
        chosen = os.environ.get("PYTHONIOENCODING") or os.environ.get("PYTHONUTF8")
        if stream.isatty() or chosen:
            stream.reconfigure(errors="replace")
        else:
            stream.reconfigure(encoding=_console_code_page(of_output=True) or "utf-8", errors="replace")
    except (AttributeError, LookupError, OSError, ValueError):
        pass   # not a text stream that can be set up (a test's, or none at all): it is used as it is
    return stream


def _headless_refusal() -> str:
    """Why this run with -p may not start; "" when it may. With nobody at the window, auto mode needs to have
    been switched on for it beforehand, by the user, in config.json."""
    if core.policy.POLICY["no_headless"]:
        return f"{core.policy.POLICY_SAYS} switched off running Eustace with -p."
    if core.env.START_IN_AUTO_MODE and core.config._read_config().get("headless_auto") is not True:
        return ('--auto with -p runs commands and changes files with nobody there to ask. To allow it, add '
                '"headless_auto": true to ' + core.env.CONFIG_PATH + ". Without --auto, -p reads and answers.")
    return ""


PIPED_TEXT = "text piped in with the request"


def _run_headless(asked: str | None) -> int:
    """Carries out one request and prints the answer. Returns the exit code: 0 answered, 1 stopped or failed,
    2 nothing to do, 3 answered with a problem reported along the way (report_problem)."""
    pass  # (its names live in other modules now)
    answer_to, sys.stdout = _answer_stream(sys.stdout), sys.stderr   # nothing but the answer may reach standard output
    core.term.console = core.term.Console(file=sys.stderr)
    try:
        piped = _piped_text()
        request, problem = _headless_request(asked, piped)
        if not problem and request.startswith("/") and request.split()[0].lower() in set(ui.tips.COMMANDS) | set(ui.tips._COMMAND_ALIASES):
            problem = f"-p takes a request or a skill's shortcut; {request.split()[0]} is a command for the window."
        problem = problem or _headless_refusal()
        if problem:
            core.term.console.print(problem, markup=False, highlight=False)
            return 2
        service.client._init_client()
        toolset.report._PROBLEMS.clear()
        agent.sessions.start_conversation_file(datetime.now().strftime("run_%Y%m%d_%H%M%S"))
        state = {"messages": [{"role": "system", "content": agent.trim.build_system_prompt()}]}
        ui.startscreen._check_saved_model()
        _note_start()
        if (asked or "").strip() and piped.strip():   # what the request is about, written by whoever wrote it
            security.permissions.note_untrusted(PIPED_TEXT)
            state["pending_mark"] = {"untrusted": [PIPED_TEXT]}   # kept with the request, so a resumed run knows too
        finished = ui.startscreen._submit(state, request)
        if finished is None:   # a shortcut that could not be loaded, or a /word Eustace does not know
            return 2
        if answer_to is not None:
            answer_to.write(ui.commands._message_text(state["messages"][-1]).strip() + "\n")
            answer_to.flush()
        return 1 if not finished else toolset.report.EXIT_PROBLEM if toolset.report._PROBLEMS else 0
    finally:
        sys.stdout = answer_to


def main():
    """Starts Eustace. In a window of its own (--window, which the shortcut passes) a start or a sitting that ends
    in an error waits for Enter: the window closes with the program, and what went wrong would go with it."""
    if "--window" not in core.flags._ARGS:
        return _main()
    try:
        _main()
    except SystemExit as e:
        if e.code not in (0, None):
            _wait_before_closing()
        raise
    except KeyboardInterrupt:
        raise
    except BaseException:
        import traceback
        traceback.print_exc()
        print(f"\nEustace stopped because of the error above. To check this install and write a report of it:  eustace --fix"
              f"\n(or, if typing eustace does nothing:  {install.doctor._rescue_words()})", file=sys.stderr)
        _wait_before_closing()
        raise SystemExit(1)


def _wait_before_closing() -> None:
    try:
        input("\nPress Enter to close this window.")
    except (EOFError, KeyboardInterrupt):
        pass


def _main():
    core.log._setup_logging()  # first, so nothing a library reports is ever written to the console
    if "--support" in core.flags._ARGS:
        raise SystemExit(program.support._write_support_file())
    if core.env.HEADLESS:
        raise SystemExit(_run_headless(core.flags._flag_value(core.flags._ARGS, *core.flags._PRINT_FLAGS)))
    install.doctor._ensure_rescue()  # the way to "eustace --fix" that needs neither the PATH nor eustace.exe
    install.startcmd._check_start_command()  # before the screen is taken over: it may have something to say, once
    if not core.env.DEV_MODE:
        install.shortcut._ensure_shortcuts()  # the first start puts Eustace on the desktop and in the Start menu
        install.uninstall._ensure_listed()    # and in Windows' list of installed apps, where Uninstall removes it
    ui.title._adopt_window_title()  # the tab reads "Eustace" with a star until Eustace exits
    install.font._ensure_star_font()  # before the window's font is chosen, so the first start already shows the star
    ui.star._adopt_star_font()  # before anything is printed, so the banner is drawn once, in the font it will keep
    ui.status._refresh_star()     # the start screen is drawn before the first message is read
    service.client._init_client()
    service.keystatus.start_api_key_check()
    install.update.start_update_check(ui.commands._update_changed)
    if not ui.widgets._ui_enabled():   # the plain typed prompt
        notice = ui.view._fallback_notice()   # it is here because no view could start: said once, with why
        if notice:
            core.term.console.print(notice)
        _session()
        return
    try:
        ui.view._run_fullscreen(_session)
        core.term.console.print("[dim]Eustace closed. Your conversation is saved: type /resume next time to pick it up.[/dim]")
    except Exception as e:
        core.term.console.print(f"[bold red]The full-screen view stopped:[/bold red] {escape(type(e).__name__)}: {escape(str(e))}\n"
                      "Your conversation was saved after each reply; start Eustace and type /resume to pick it up.\n"
                      "To use the plain typed prompt instead, set EUSTACE_PLAIN=1 before starting Eustace.")
        raise SystemExit(1)
