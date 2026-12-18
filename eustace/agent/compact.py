"""Compacting a conversation that has grown too long."""

from rich.markup import escape

import eustace.agent.loop  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, security, toolset, ui

COMPACT_INSTRUCTION = (
    "Summarize this entire conversation so far for your own future reference. Capture the user's goals, "
    "decisions made, files inspected or changed (with their paths), key facts learned, and any unfinished "
    "work. Be thorough but concise. Reply with the summary only."
)


DEFAULT_KEEP_RECENT_TOKENS = 12_000


def get_keep_recent_tokens() -> int:
    """How much of the end of a conversation a summary leaves word for word (tokens). config.json
    "compact_keep_tokens"; 0 summarizes all of it. Never more than a quarter of the size that sets a summary
    off, so a summarized conversation is always well under it."""
    value = core.config._read_config().get("compact_keep_tokens", DEFAULT_KEEP_RECENT_TOKENS)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        value = DEFAULT_KEEP_RECENT_TOKENS
    limit = agent.trim.get_compact_threshold()
    return min(int(value), limit // 4) if limit else int(value)


def _recent_start(messages: list[dict], keep_tokens: int) -> int:
    """Where the part of the conversation that a summary leaves word for word begins: the earliest request
    (a user message, so a tool call is never parted from its result) from which everything to the end fits in
    keep_tokens, and at most the newer half of the conversation, so a summary always has something to shorten.
    len(messages) when not even the last request fits."""
    start, size = len(messages), 0
    keep_tokens = min(keep_tokens, agent.cost._message_chars(messages[1:]) // 8)
    for i in range(len(messages) - 1, 1, -1):   # 0 is the instructions, and 1 must be left to summarize
        size += agent.cost._message_chars(messages[i:i + 1])
        if size > keep_tokens * 4:
            break
        if messages[i].get("role") == "user":
            start = i
    return start


def compact_messages(messages: list[dict], keep_tokens: int | None = None) -> list[dict]:
    """Replaces the older part of the conversation with a model-written summary to free up context space. The
    most recent requests and their answers stay as they are (keep_tokens of them; None: the configured amount),
    so what is being worked on right now is not blurred by the summary."""
    if len(messages) <= 1:
        return messages
    start = _recent_start(messages, get_keep_recent_tokens() if keep_tokens is None else keep_tokens)
    older, recent = messages[:start], messages[start:]

    waiting = "Compacting conversation... (press ESC or Ctrl+C to cancel)"
    ui.status._show_status_line(waiting)
    # Same worker as a normal turn, so ESC cancels. The history contains tool calls, so its tool list must
    # accompany it; tool_choice "none" makes the model answer in text.
    worker = agent.cost._ChatRequest(older + [{"role": "user", "content": COMPACT_INSTRUCTION}], tool_choice="none", status=waiting,
                          tools=agent.groups.tools_for(older))
    summary = ""
    try:
        for chunk in worker:
            delta = chunk.choices[0].delta if chunk.choices else None
            if delta is not None and delta.content:
                summary += delta.content
                worker.reply_chars = len(summary)
    finally:
        worker.cancel()
        ui.status._clear_status_line()

    summary = summary.strip()
    if not summary:
        raise RuntimeError("Model returned an empty summary; history left unchanged.")
    agent.cost._reset_usage_anchor()
    toolset.todo._TODO["seen"] = None   # the summary does not carry the user's list

    covers = ("Summary of the earlier part of our conversation (what came after it follows, word for word)" if recent
              else "Summary of our conversation so far")
    pad = toolset.notes.pad_from_messages(older)   # what the calls now summarized away had written; the ones in recent are still there
    mark = toolset.notes.pad_marks(pad) if pad else {}
    if security.permissions._UNTRUSTED["sources"]:
        mark["untrusted"] = list(security.permissions._UNTRUSTED["sources"])
    if loaded := agent.groups.tool_groups_for(older):
        # The calls that loaded these are summarized away. The summary keeps them loaded, so the tool list the
        # service has seen (and may have cached) does not shrink and grow back, and no tool in use goes missing.
        mark["groups"] = loaded
    return [
        {"role": "system", "content": agent.trim.build_system_prompt()},
        {"role": "user", "content": f"{agent.sessions.COMPACTED_MARK} {covers}:\n\n{summary}"
                                    + (f"\n\nCurrent checklist:\n{toolset.plan.tasks_summary()}" if toolset.plan._TASKS else "")
                                    + (f"\n\nYour scratchpad, as the user sees it:\n{toolset.notes.pad_text(pad)}" if pad else ""),
         **({agent.cost.MARK: mark} if mark else {})},
        {"role": "assistant", "content": agent.sessions.COMPACTED_REPLY},
        *recent,
    ]
  

def _compacted_into_new_file(messages: list[dict], before_summary=lambda: None, keep_tokens: int | None = None) -> list[dict]:
    """The summary that replaces a conversation. The whole conversation is saved first and keeps its file, so
    /resume can still bring it back; what follows the summary is saved to a new file under the same title."""
    title, full = agent.sessions._conversation_title(messages), agent.sessions.AUTOSAVE_NAME
    kept = agent.sessions.save_session(messages, quiet=True)
    before_summary()
    compacted = compact_messages(messages, keep_tokens)
    if kept:
        agent.sessions.start_conversation_file(title=title, continues=full)
    return compacted


def _auto_compact(messages: list[dict]) -> bool:
    """Before a request: when the conversation is past the size set for this model, it is saved and replaced by
    a summary, and the request just typed (the last message) goes on top of that. A summary that fails or is
    cancelled with ESC leaves the conversation as it was, and the request is still answered."""
    limit = agent.trim.get_compact_threshold()
    size = ui.commands._estimate_tokens(messages)
    if not limit or size <= limit or len(messages) < 4:
        return False
    request = messages.pop() if messages[-1].get("role") == "user" else None
    try:
        messages[:] = _compacted_into_new_file(messages)
        core.term.console.print(f"  [dim cyan]✓ The conversation had grown to about {ui.commands._short_count(size)} tokens (limit {ui.commands._short_count(limit)}), so it "
                      "was summarized to keep requests small. The full conversation is saved; /resume lists it.[/dim cyan]")
        return True
    except KeyboardInterrupt:
        core.term.console.print("  [dim yellow]Summarizing was cancelled; going on with the full conversation.[/dim yellow]")
    except Exception as e:
        core.term.console.print(f"  [dim yellow]The conversation could not be summarized ({escape(toolset.plan._clean_line(str(e), 200))}); "
                      "going on with all of it.[/dim yellow]")
    finally:
        if request is not None:
            messages.append(request)
    return False


def _shrink_after_refusal(messages: list[dict], turn_start: int, turn: int, error: Exception) -> int:
    """The model refused the conversation as too long, in the middle of a request. Large tool results are
    cleared (this request's too), the rest is summarized, and the request is put back on top to be carried on.
    Returns where the request now starts. Raises the model's own error when summarizing does not work either."""
    core.term.console.print("  [dim yellow]The conversation has grown past what the model accepts. Summarizing it and carrying on...[/dim yellow]")
    request = messages[turn_start - 1].get("content") if 0 < turn_start <= len(messages) else ""
    agent.calls._close_open_tool_calls(messages, turn_start)
    try:
        # All of it is summarized: the newest part is the request being answered, which is put back below
        compacted = _compacted_into_new_file(messages, before_summary=lambda: agent.trim.clear_old_results(messages, turn), keep_tokens=0)
    except KeyboardInterrupt:
        raise
    except Exception:
        raise error from None
    messages[:] = compacted + [{"role": "user", "content":
                                f"{agent.sessions.CARRY_ON_MARK} The summary above was made partway through it, so do not "
                                f"repeat what it says is already done:\n\n{request}"}]
    return len(messages)
