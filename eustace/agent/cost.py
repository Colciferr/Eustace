"""What a session costs, and the request that is sent."""

import json
import re
import time

import eustace.agent.groups  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, service, ui

# ---------------------------------------------------------------------
# What a session costs. Every request re-sends the whole conversation and the tool list, so the count that
# matters is tokens in per request, times requests. The service's own counts are used when it sends them
# (stream_options.include_usage); otherwise about four characters per token.
# ---------------------------------------------------------------------

_USAGE = {"requests": 0, "prompt": 0, "completion": 0,                   # this run of Eustace
          "turn_requests": 0, "turn_prompt": 0, "turn_completion": 0,    # the request being answered
          "real": False,                                                 # the service has sent its own counts
          "cached": None,                                                # sent tokens the service read from its cache (None: it has not said)
          "anchor_tokens": 0, "anchor_chars": 0}                         # the last real size of the conversation

_CONTEXT_ERROR = re.compile(
    r"context (length|window)|maximum.{0,40}tokens|too many tokens|token count.{0,60}exceed|"
    r"exceeds? the (maximum|limit|context)|(prompt|input|request).{0,30}too (long|large)", re.IGNORECASE)


def _is_context_error(e: Exception) -> bool:
    """Whether the service refused a request because the conversation no longer fits the model."""
    if getattr(e, "status_code", None) not in (400, 413, 422):
        return False
    body = getattr(e, "body", None)
    text = json.dumps(body, default=str) if body is not None else str(e)
    return bool(_CONTEXT_ERROR.search(text))


def _message_chars(messages: list[dict]) -> int:
    return sum(len(str(m.get("content") or "")) + len(json.dumps(m.get("tool_calls") or "")) for m in messages)


def _usage_option(model: str) -> bool | None:
    """Whether to ask this model for token counts: True (it sends them), False (it refused or ignored the ask),
    None (not tried yet)."""
    known = core.config._read_config().get("usage_counts")
    value = known.get(model) if isinstance(known, dict) else None
    return value if isinstance(value, bool) else None


def _remember_usage_option(model: str, works: bool) -> None:
    known = core.config._read_config().get("usage_counts")
    known = dict(known) if isinstance(known, dict) else {}
    if known.get(model) is not works:
        known[model] = works
        core.config._update_config(usage_counts=known)


def _reset_usage_anchor() -> None:
    """The conversation was replaced (/new, /resume, compaction): its last measured size no longer applies."""
    _USAGE.update(anchor_tokens=0, anchor_chars=0)


# A message's own notes, kept with it in the conversation and its saved file and never sent to the service:
# "turn" names the request's checkpoint folder (run/turn), which is how /undo finds the files a request changed;
# "steer" marks a message typed while Eustace worked, which belongs to the request it was sent into.
MARK = "eustace"


def _wire(messages: list[dict]) -> list[dict]:
    """messages as the service gets them: without Eustace's own notes."""
    return [{k: v for k, v in m.items() if k != MARK} if MARK in m else m for m in messages]


class _ChatRequest:
    """One request to the model, streamed. Counts it, asks for the service's token counts where that works, and
    keeps what comes back in _USAGE. A model that has not been asked for counts yet is asked once: if the service
    refuses the request for it, the same request is sent again without the ask and the answer is remembered in
    config.json (usage_counts), so the extra request happens at most once per model."""

    def __init__(self, messages: list[dict], tool_choice: str = "auto", status: str = "", tools: list[dict] | None = None):
        self.messages = messages
        self.status = status   # the line showing while the reply is awaited, put back after a wait took its place
        self.kwargs = dict(model=core.models.MODEL, messages=_wire(messages), tools=agent.groups.tools_for(messages) if tools is None else tools,
                           tool_choice=tool_choice, stream=True)
        if not self.kwargs["tools"]:   # a request that is not part of a conversation: a service may refuse an empty tool list
            del self.kwargs["tools"], self.kwargs["tool_choice"]
        self.worker = None
        self.reply_chars = 0

    def _start(self, with_counts: bool):
        kwargs = dict(self.kwargs)
        if with_counts:
            kwargs["stream_options"] = {"include_usage": True}
        _USAGE["requests"] += 1
        _USAGE["turn_requests"] += 1
        self.worker = service.client._StreamWorker(**kwargs)
        return self.worker

    def cancel(self):
        if self.worker is not None:
            self.worker.cancel()

    def __iter__(self):
        """The reply's chunks. A per-minute limit met before anything arrived is waited out and the request sent
        again, where the service says how long that is (see _limit_wait)."""
        for waits in range(service.limits.LIMIT_WAITS_PER_REQUEST + 1):
            arrived = False
            try:
                for chunk in self._attempt():
                    arrived = True
                    yield chunk
                return
            except Exception as e:
                seconds = None if arrived or waits == service.limits.LIMIT_WAITS_PER_REQUEST else service.limits._limit_wait(e)
                if seconds is None:
                    raise
                self.cancel()
                ui.status._show_status_line(f"A per-minute limit was reached. Waiting {service.limits._span(seconds)}, then asking again... "
                                  "(press ESC or Ctrl+C to stop)")
                until = time.monotonic() + seconds
                while time.monotonic() < until:
                    ui.esc.check_user_abort()
                    ui.status._star_tick()
                    time.sleep(0.1)
                if self.status:
                    ui.status._show_status_line(self.status)

    def _attempt(self):
        model = self.kwargs["model"]
        known = _usage_option(model)
        asked = known is not False
        usage, started, finished = None, False, False
        try:
            try:
                for chunk in self._start(asked):
                    started = True
                    usage = getattr(chunk, "usage", None) or usage
                    yield chunk
                finished = True
            except Exception as e:
                # Only an untried ask is retried, and only when the service answered with a refusal before anything
                # arrived: that may be the ask itself. A key or quota refusal (401, 403, 429) is never that.
                status = getattr(e, "status_code", None)
                if not (asked and known is None and not started and isinstance(status, int)
                        and status not in (401, 403, 429) and not _is_context_error(e)):
                    raise
                self.cancel()
                asked = False
                for chunk in self._start(False):
                    started = True
                    yield chunk
                finished = True
                _remember_usage_option(model, False)   # reached only when the request got through without the ask
        finally:
            if finished and started and asked and known is None:   # a reply with nothing in it settles nothing
                _remember_usage_option(model, usage is not None)
            if started:   # also a reply that was stopped partway: what was sent was still sent
                self._count(usage)

    def _count(self, usage) -> None:
        chars = _message_chars(self.messages)
        prompt = getattr(usage, "prompt_tokens", None) if usage is not None else None
        if isinstance(prompt, int) and prompt > 0:
            completion = getattr(usage, "completion_tokens", None)
            completion = completion if isinstance(completion, int) else self.reply_chars // 4
            _USAGE.update(real=True, anchor_tokens=prompt, anchor_chars=chars)
            cached = _cached_tokens(usage)
            if cached is not None:
                _USAGE["cached"] = (_USAGE["cached"] or 0) + min(cached, prompt)
        else:
            prompt, completion = chars // 4 + _tools_tokens(self.kwargs.get("tools") or []), self.reply_chars // 4
        for key, n in (("prompt", prompt), ("completion", completion)):
            _USAGE[key] += n
            _USAGE["turn_" + key] += n


def _cached_tokens(usage) -> int | None:
    """How many of a request's tokens the service says it read from its cache (usage.prompt_tokens_details
    .cached_tokens, the OpenAI shape the gateway speaks); None when it does not say."""
    details = getattr(usage, "prompt_tokens_details", None)
    cached = details.get("cached_tokens") if isinstance(details, dict) else getattr(details, "cached_tokens", None)
    return cached if isinstance(cached, int) and not isinstance(cached, bool) and cached >= 0 else None


def _tools_tokens(tools: list[dict]) -> int:
    """About what a tool list adds to every request that carries it."""
    return len(json.dumps(tools)) // 4
