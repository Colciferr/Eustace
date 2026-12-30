"""The agent loop: one request from the user, through as many tool rounds as it takes."""

from datetime import datetime
import json
import os
import time
from rich.live import Live
from rich.markup import escape
from rich.padding import Padding
from rich.text import Text

import eustace.ui.status  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, security, service, toolset, ui


def _request_label(messages: list[dict]) -> str:
    """The user's latest request, as /undo names it: its first line, without a note Eustace put in front."""
    for m in reversed(messages):
        if m.get("role") == "user":
            return next((line for line in agent.sessions._typed_request(m).splitlines() if line.strip()), "")
    return ""


SUMMARY_MARK = "▸"   # starts the line that closes a request; the window folds the request's steps under it


def _turn_summary(actions: int, seconds: float) -> str:
    """The line that closes a request in the full-screen view: how many things Eustace did, how many files it
    read or changed, and how long it ran. Each action is under Ctrl+O; the files are in the side panel."""
    files = len({os.path.normcase(str(u)) for u in security.checkpoints._ACTIVITY["using"]} | {os.path.normcase(p) for p, _ in security.checkpoints._ACTIVITY["changed"]})
    seconds = int(round(seconds))
    took = f"{seconds}s" if seconds < 60 else f"{seconds // 60}m {seconds % 60:02d}s"
    parts = [f"{actions} action{'' if actions == 1 else 's'}"]
    if files:
        parts.append(f"{files} file{'' if files == 1 else 's'}")
    return SUMMARY_MARK + " " + " · ".join(parts + [took])


UNKNOWN_TOOL = "a tool Eustace does not have"
STEERING_NOTE = ("[Note from Eustace: the user sent this while you were working on their request. Take it into "
                 "account and carry on, unless it says to stop or to do something else.]\n\n")


def _take_steering(messages: list[dict]) -> None:
    """Between two steps of a request: what the user sent while Eustace worked (the full-screen view's box takes
    it) joins the conversation, so the next step is taken with it in mind. The model sees it as the user's, with
    a note saying when it came."""
    for text in ui.view.SCREEN.take_steering() if ui.view.SCREEN is not None else []:
        ui.commands._show_user_message(text.strip(), f"{datetime.now():%I:%M %p}".lstrip("0") + " · while Eustace worked")
        messages.append({"role": "user", "content": STEERING_NOTE + text.strip(), agent.cost.MARK: {"steer": True}})


def _unsend() -> None:
    """After anything that was stopped or went wrong: what the user sent while Eustace worked goes back in the
    box. Nothing is sent by itself once the user has said stop."""
    if ui.view.SCREEN is not None:
        ui.view.SCREEN.unsend()


FAILED_HEADING = "Eustace could not finish this request."


def _sentence(text: str) -> str:
    """With a capital first letter: the service's name is written to stand inside a sentence ("the AI service")."""
    return text[:1].upper() + text[1:]


def _explain_failure(e: Exception) -> str:
    """What went wrong with a request and what to do next, for someone who has never seen an HTTP status. The
    service's own account (service.client._format_api_error) is kept beside it, for whoever supports Eustace."""
    status, name = getattr(e, "status_code", None), core.backend.BACKEND_NAME
    said = str(service.client._error_body(e).get("message") or "").strip()
    if status == 429:
        advice = service.limits._limit_advice(e)
        if getattr(e, "eustace_also_tried", []):
            advice += f" Eustace tried {' and '.join(e.eustace_also_tried)} as well."
        return advice if service.limits._limit_hit(e)[0] else f"{name} is turning requests away for the moment. {advice}"
    if service.keystatus._model_refused(e):
        return service.keystatus.MODEL_REFUSED_HELP
    if status in (401, 403):
        return service.keystatus.locked_help()
    if agent.cost._is_context_error(e):
        return ("This conversation has grown too long for the model, even after Eustace shortened it. Type /new to start "
                "a fresh one (this one stays saved), or /model to pick a model with more room.")
    if status == 404:
        return (f"{name} does not have the model Eustace asked for, or Eustace has the wrong address for it. Type /model "
                "to pick a model. If that does not help, eustace --support writes a file to send to whoever helps you "
                "with Eustace.")
    if isinstance(status, int) and status >= 500:
        tries, also = getattr(e, "eustace_tries", 0), getattr(e, "eustace_also_tried", [])
        return (f"{name} is having trouble of its own right now."
                + (f" Eustace asked {tries} times and none got through." if tries else "")
                + (f" It tried {' and '.join(also)} as well." if also else "")
                + (" Wait a few minutes" if tries else " Wait a minute") + ", then send your request again.")
    if isinstance(status, int):
        return (f"{name} turned this request down. " + (f"It said: {said[:300].rstrip('.')}. " if said else "")
                + "Wording it another way sometimes helps.")
    kind = type(e).__name__
    if isinstance(e, (service.client.APITimeoutError, TimeoutError)) or kind == "APITimeoutError":
        return f"{name} took too long to answer. It may be busy: send your request again in a minute."
    if isinstance(e, (service.client.APIConnectionError, ConnectionError)) or kind == "APIConnectionError":
        return (f"Eustace could not reach {name}. Check that this PC is online, and on the network or VPN the service "
                "needs, then send your request again.")
    if isinstance(e, service.client.APIStatusError):   # a failure sent inside the reply, with no status of its own
        return f"{name} broke off its reply" + (f": {said[:300]}" if said else ".") + " Send your request again."
    return ("Something went wrong inside Eustace itself, not with what you asked. Send your request again. If it "
            "happens twice, eustace --support writes a file to send to whoever helps you with Eustace.")


def run_agent_turn(messages: list[dict], request: str | None = None) -> bool:
    """Streams responses & tool calls with instant ESC or Ctrl+C cancellation. `request` is what the user typed,
    used to name this turn's file changes in /undo (default: the latest user message). Returns whether the
    request was answered in full (not paused, stopped, or failed)."""
    partial_reply = ""
    if not core.models.MODEL:   # a service other than GenAI.mil with no model saved: its own list may settle it
        service.keystatus.settle_model([m for m, _ in service.keystatus._live_models()])
    if not core.models.MODEL:   # still none: nothing is sent
        help_text = service.keystatus.NO_MODEL_HELP.format(name=core.backend.BACKEND_NAME)
        core.term.console.print(f"  [bold yellow]{escape(help_text.replace('Type /model to select one', 'Select one in Settings') if ui.tips._buttons() else help_text)}[/bold yellow]")
        return False
    security.paths.APPROVAL_HANDLER.reset_turn()
    security.checkpoints._TURN["id"] += 1
    turn = security.checkpoints._TURN["id"]
    agent.cost._USAGE.update(turn_requests=0, turn_prompt=0, turn_completion=0)
    if messages and messages[-1].get("role") == "user":
        security.paths.log_event("request", text=security.paths._audit_digest(ui.commands._message_text(messages[-1])))
    agent.compact._auto_compact(messages)
    if messages and messages[-1].get("role") == "user":
        messages[-1][agent.cost.MARK] = {**messages[-1].get(agent.cost.MARK, {}), "turn": f"{agent.sessions.RUN_NAME}/{os.path.basename(security.checkpoints._turn_dir(turn))}"}
    turn_start_len = len(messages)
    finished = False        # the request was answered in full (not paused, stopped, or failed)
    shrunk = False          # the conversation was already made smaller once after the model refused its size
    security.checkpoints._TURN["request"] = toolset.plan._clean_line(request if request is not None else _request_label(messages), 200)
    toolset.plan._PLAN_GRANT["turn"] = None
    security.checkpoints._ACTIVITY.update(using=[], changed=[])
    security.checkpoints._TURN["actions"] = 0
    security.checkpoints._TURN.pop("stop", None)
    started = time.monotonic()

    empty_replies = 0
    tool_choice = "none" if agent.calls._is_acknowledgment_turn(messages) else "auto"
    try:
        for round_no in range(agent.calls.MAX_TOOL_ROUNDS + 1):
            if round_no == agent.calls.MAX_TOOL_ROUNDS:
                # Tools that need no approval could otherwise loop without the user ever being asked anything
                note = f"(Paused after {agent.calls.MAX_TOOL_ROUNDS} rounds of tool calls in one turn. Say \"continue\" to keep going.)"
                core.term.console.print(f"\n  [bold yellow]{escape(note)}[/bold yellow]")
                messages.append({"role": "assistant", "content": note})
                break
            ui.esc.check_user_abort()
            if round_no:
                _take_steering(messages)
            progress = toolset.plan.task_progress()
            again = "No reply yet, asking again... " if empty_replies else "Thinking..."
            waiting = f"{again}{' ' + progress if progress else ''} (press ESC or Ctrl+C to stop)"
            ui.status._show_status_line(waiting)

            stream = agent.cost._ChatRequest(messages, tool_choice=tool_choice, status=waiting)

            full_reply = ""
            tool_calls_buffer = {}
            live = None
            first_chunk = True
            finish_reason = ""

            try:
                for chunk in stream:
                    if first_chunk:
                        first_chunk = False
                        ui.status._clear_status_line()
                        if service.keystatus.API_STATUS["state"] != "ok":
                            service.keystatus._set_api_status("ok")   # an answer is arriving, so the key works

                    if not chunk.choices:
                        continue
                    finish_reason = str(getattr(chunk.choices[0], "finish_reason", None) or finish_reason)
                    delta = chunk.choices[0].delta
                    if delta is None:
                        continue

                    if delta.content:
                        full_reply += delta.content
                        partial_reply = full_reply
                        stream.reply_chars += len(delta.content)
                        if ui.view.SCREEN is not None:
                            ui.view.SCREEN.set_preview(security.paths._sanitize_for_display(full_reply))
                        elif not core.env.HEADLESS:
                            preview = Text(agent.calls._tail_lines(security.paths._sanitize_for_display(full_reply), max(core.term.console.size.height - 4, 5)))
                            if live is None:
                                print()
                                live = Live(
                                    preview,
                                    console=core.term.console,
                                    transient=True,
                                    refresh_per_second=10,
                                    vertical_overflow="crop",
                                )
                                live.start()
                            else:
                                live.update(preview)

                    for tc in delta.tool_calls or []:
                        agent.calls._accumulate_tool_call(tool_calls_buffer, tc)
                        stream.reply_chars += len(getattr(getattr(tc, "function", None), "arguments", None) or "")
            except Exception as e:
                # The conversation no longer fits the model. Make it smaller and ask again, once per request.
                if shrunk or not agent.cost._is_context_error(e):
                    raise
                shrunk = True
                stream.cancel()
                turn_start_len = agent.compact._shrink_after_refusal(messages, turn_start_len, turn, e)
                partial_reply = ""
                continue
            finally:
                if live is not None:
                    live.stop()
                if ui.view.SCREEN is not None:
                    ui.view.SCREEN.set_preview("")
                stream.cancel()
                if first_chunk:
                    ui.status._clear_status_line()

            if not full_reply.strip() and not tool_calls_buffer:
                # The model sent nothing at all (Gemini does this for a blocked or malformed answer). Saying nothing
                # back looks like Eustace ignored the user, so try once more and then say what happened.
                reason = toolset.plan._clean_line(finish_reason or "none given", 60)
                security.paths.log_event("empty_reply", reason=reason, model=core.models.MODEL)   # countable afterwards
                if empty_replies == 0:
                    empty_replies += 1
                    ui.view._detail(f"  [dim]The model sent an empty reply (reason: {escape(reason)}); asking again.[/dim]")
                    continue
                note = (f"(No reply came back from the AI service, twice in a row. Reason it gave: {reason}.)")
                core.term.console.print(f"\n  [bold yellow]Eustace got no reply from the AI service. Try again.[/bold yellow]\n"
                              "  [dim]It asked twice and both answers came back empty, which is usually a brief network or "
                              f"service hiccup. If it keeps happening, pick another model with /model. (Reason given: {escape(reason)})[/dim]")
                messages.append({"role": "assistant", "content": note})
                break

            toolset.web._ROUND["named"] = bool(full_reply)   # plain prompt: a reply's box carries Eustace's name
            if full_reply:
                if not core.env.HEADLESS or tool_calls_buffer:   # -p prints its answer itself, once, where it was asked to
                    agent.calls._show_reply(full_reply, f"{core.models.short_model_label(core.models.MODEL)}{' | DEV' if core.env.DEV_MODE else ''}")
                partial_reply = ""

            if tool_calls_buffer:
                tool_calls_list = []
                for i in sorted(tool_calls_buffer.keys()):
                    item = tool_calls_buffer[i]
                    entry = {
                        "id": item["id"],
                        "type": "function",
                        "function": {
                            "name": item["function"]["name"],
                            "arguments": item["function"]["arguments"],
                        },
                    }
                    if item.get("extra_content"):
                        entry["extra_content"] = item["extra_content"]  # Gemini thought_signature round-trip
                    tool_calls_list.append(entry)

                assistant_msg = {
                    "role": "assistant", 
                    "content": full_reply if full_reply else None,
                    "tool_calls": tool_calls_list
                }
                messages.append(assistant_msg)

                for tc in tool_calls_list:
                    ui.esc.check_user_abort()
                    fn_name = tc["function"]["name"]
                    fn_args, arg_err = agent.calls._parse_tool_args(fn_name, tc["function"]["arguments"])
                    if fn_name not in toolset.registry.AVAILABLE_FUNCTIONS:
                        fn_name = UNKNOWN_TOOL   # a made-up name is not shown (the status row is not a print); the audit keeps it

                    if ui.view.SCREEN is None:
                        core.term.console.print(f"  [yellow]●[/yellow] {agent.calls._summarize_args(fn_name, fn_args or {})}")
                    elif fn_name not in agent.calls.SELF_DESCRIBING_TOOLS:
                        # The full-screen view names what is being done on one row that the next action
                        # replaces. The line itself is kept with the details (Ctrl+O), and the turn ends with a
                        # count. "Step" is left to the plan's own steps, which the row names when there is one.
                        action = agent.calls._summarize_args(fn_name, fn_args or {}, plain=True)
                        security.checkpoints._TURN["actions"] += 1
                        ui.view._detail(f"  [yellow]●[/yellow] {action}")
                        ui.view.SCREEN.set_status(f"{Text.from_markup(action).plain} · {toolset.plan.task_progress() or 'action ' + str(security.checkpoints._TURN['actions'])}")
                    ui.view._detail(f"    [dim]{escape(fn_name)} {escape(security.paths._visible_controls(json.dumps(fn_args or {}, ensure_ascii=False)[:400]))}[/dim]")

                    security.paths.APPROVAL_HANDLER.last_decision = "auto"
                    security.paths.APPROVAL_HANDLER.current_tool = fn_name
                    security.permissions._OUTSIDE_TEXT.update(returned=False, outside=False)
                    if arg_err:
                        # Never run a tool on arguments the model did not actually send
                        core.term.console.print(f"  [bold red]{escape(arg_err)}[/bold red]")
                        result = arg_err
                    else:
                        try:
                            result = toolset.registry.AVAILABLE_FUNCTIONS[fn_name](**fn_args)
                        except Exception as fe:
                            core.term.console.print(f"[bold red]Tool execution error inside '{escape(fn_name)}':[/bold red] {escape(str(fe))}")
                            result = f"Error: Tool execution failed: {fe}"

                    security.checkpoints._note_reading(fn_name, fn_args or {}, result)
                    agent.connections.saw(fn_name, fn_args or {}, str(result))
                    brought = "" if arg_err else security.permissions._untrusted_label(fn_name, fn_args or {}, str(result),
                                                                  **security.permissions._OUTSIDE_TEXT)
                    security.permissions.note_untrusted(brought)
                    if security.paths.APPROVAL_HANDLER.last_decision == security.paths.HEADLESS_DENIED:
                        result = f"{result}\n{security.paths.HEADLESS_DENIAL_NOTE}"
                    ui.tips.note_feature_use(fn_name, fn_args)
                    feedback = getattr(security.paths.APPROVAL_HANDLER, "last_feedback", "")
                    if feedback:
                        result = f"{result}\nThe user said: {feedback}"
                        security.paths.APPROVAL_HANDLER.last_feedback = ""

                    security.paths.log_audit_event(tc["function"]["name"], fn_args or {}, security.paths.APPROVAL_HANDLER.last_decision, result)

                    content = str(result)
                    if len(content) > agent.calls.MAX_TOOL_RESULT_CHARS:
                        content = content[:agent.calls.MAX_TOOL_RESULT_CHARS] + "\n... [Tool output truncated for context]"

                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": content,
                        # what it brought in, as decided now: a resumed conversation reads this back instead of
                        # working it out again from another working folder
                        agent.cost.MARK: {"untrusted": [brought] if brought else []},
                    })
                    if security.checkpoints._TURN.get("stop"):
                        break

                if security.checkpoints._TURN.get("stop"):
                    # A tool ended the turn (a skill the request calls for could not be loaded). The calls after
                    # it are not run, and what the user is told is the turn's answer.
                    said = security.checkpoints._TURN.pop("stop")
                    for rest in tool_calls_list[tool_calls_list.index(tc) + 1:]:
                        messages.append({"role": "tool", "tool_call_id": rest["id"], "content": toolset.skilltool.SKILL_STOP_NOTE})
                    core.term.console.print("\n  [bold yellow]■ Stopped: a skill could not be loaded[/bold yellow]")
                    if not core.env.HEADLESS:
                        core.term.console.print(agent.calls._render_markdown(said))
                    else:
                        toolset.report._PROBLEMS.append(toolset.plan._clean_line(said, 500))
                        core.term.console.print(f"Problem: {toolset.plan._clean_line(said, 500)}", markup=False, highlight=False)
                    messages.append({"role": "assistant", "content": said})
                    finished = True
                    break
                continue

            if ui.view.SCREEN is None:
                print()
            messages.append({"role": "assistant", "content": full_reply})
            finished = True
            break

    except KeyboardInterrupt:
        window = getattr(ui.view.SCREEN, "cards", False)   # the window says it to the person, in a sentence
        core.term.console.print("\n  [bold red]■ " + ("You stopped Eustace." if window else "Stopped by user") + "[/bold red]")
        if partial_reply:
            core.term.console.print(agent.calls._render_markdown(partial_reply))
            core.term.console.print("[dim]" + ("The reply ends where you stopped it." if window else "(partial reply)") + "[/dim]")
        # Keep what already happened: tool calls that ran changed real files, and the model must still know.
        agent.calls._close_open_tool_calls(messages, turn_start_len)
        note = "(Response interrupted by the user before completion.)"
        messages.append({"role": "assistant", "content": f"{partial_reply}\n\n{note}" if partial_reply else note})
    except Exception as e:
        err_line = service.client._format_api_error(e)
        service.keystatus.note_api_error(e)
        # What happened and what to do next, in plain words; the service's own account goes under Ctrl+O
        asked = request or next((agent.sessions._typed_request(m) for m in reversed(messages)
                                 if m.get("role") == "user" and agent.sessions._typed_request(m).strip()), "")
        said = _sentence(_explain_failure(e))
        if ui.view.SCREEN is not None and ui.view.SCREEN.show_card("error", {"head": FAILED_HEADING, "text": said, "request": asked}):
            # the window says it on a card with a Try again button; the service's own account is among the steps
            ui.view._detail(f"  [dim]{escape(err_line)}[/dim]")
        else:
            core.term.console.print(f"\n  [bold red]■ {FAILED_HEADING}[/bold red]")
            core.term.console.print(Padding(f"[yellow]{escape(said)}[/yellow]", (0, 2)))
            if ui.view.SCREEN is not None:
                core.term.console.print("  [dim]The Up key brings your request back. Ctrl+O shows the technical details.[/dim]")
                ui.view._detail(f"  [dim]{escape(err_line)}[/dim]")
            else:
                core.term.console.print(f"  [dim]{escape(err_line)}[/dim]")
        if partial_reply:
            core.term.console.print(agent.calls._render_markdown(partial_reply))
            core.term.console.print("[dim]" + ("The reply ends where it failed." if getattr(ui.view.SCREEN, "cards", False) else "(partial reply)") + "[/dim]")
        # Roll the turn back so a request the API rejected cannot poison every later one, but carry a plain-text
        # record of the tool calls that did run.
        ran = agent.calls._ran_tool_calls(messages, turn_start_len)
        added = [agent.sessions._typed_request(m) for m in messages[turn_start_len:] if m.get("role") == "user"]
        del messages[turn_start_len:]
        note = f"(Response failed with an error: {err_line})"
        if ran:
            note += "\nTool calls that completed before the failure:\n" + "\n".join(ran)
        if added:
            note += "\nThe user added while it ran:\n" + "\n".join(f"- {text}" for text in added)
        messages.append({"role": "assistant", "content": note})
    finally:
        ui.status._abandon_status_line()
        toolset.plan._PLAN_GRANT["turn"] = None
        if finished:
            # Only once the answer is given: a paused or stopped request is carried on from what it had read
            cleared = agent.trim.clear_old_results(messages, turn)
            if cleared:
                ui.view._detail(f"  [dim]Cleared {cleared:,} characters of old tool results from the conversation (kept in "
                        f"{escape(os.path.basename(agent.trim._results_path()))}).[/dim]")
        for notice in service.limits.service_notices():
            core.term.console.print(f"  [yellow]{escape(notice)}[/yellow]")
        if not finished:
            _unsend()
        if security.checkpoints._TURN["actions"]:   # counted in the full-screen view only
            core.term.console.print(f"  [dim]{escape(_turn_summary(security.checkpoints._TURN['actions'], time.monotonic() - started))}[/dim]")
        if finished:      # the facts of the project documents this request read, kept for Connections
            try:
                noted = agent.connections.pick_up(ui.status._show_status_line)
            finally:
                ui.status._clear_status_line()
            if noted:
                core.term.console.print(f"  [dim]Kept the facts of {noted} document{'' if noted == 1 else 's'} for Connections.[/dim]")
        agent.memory.log_turn(turn, messages)      # the line this conversation leaves in its project's record
        security.checkpoints._finalize_checkpoints(turn)
        changed = security.checkpoints.changed_files_note(turn)
        if changed:
            manifest = security.checkpoints._load_manifest(security.checkpoints._turn_dir(turn)) or {"files": []}
            security.checkpoints._LAST_RESULT[:] = [e["path"] for e in manifest["files"] if os.path.isfile(e["path"])]
        if changed and ui.view.SCREEN is not None:
            security.checkpoints._print_result_card(turn)
        elif changed:
            core.term.console.print(f"  [dim]{escape(security.paths._visible_controls(changed))}[/dim]")
    return finished
