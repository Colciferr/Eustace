"""What a session costs, and the request that is sent."""

import json
import os
import re
import time
from rich.markup import escape

import eustace.agent.groups  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, security, service, ui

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
        # dev mode's turn to another model (_fall_back): the failure that started it, the model the user chose,
        # the models still to try and the ones tried
        self.first_failure, self.chosen, self.fallbacks, self.tried = None, "", [], []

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
        """The reply's chunks. A failure that may pass, met before anything arrived, is waited out and the request
        sent again: a per-minute limit where the service says how long that is (see _limit_wait), and a service
        too busy to answer, a few times with longer waits (see _busy_wait). In dev mode a model that stays busy
        or over its quota is then left for another one (_fall_back)."""
        limit_waits = busy_waits = 0
        while True:
            arrived = False
            try:
                for chunk in self._attempt():
                    if not arrived and self.first_failure is not None:
                        self._keep_fallback()
                    arrived = True
                    yield chunk
                return
            except Exception as e:
                if arrived:
                    raise
                self.cancel()
                if self.first_failure is not None:      # a model turned to instead: the next one, with no waiting
                    self._fall_back(e)
                    continue
                seconds = service.limits._limit_wait(e) if limit_waits < service.limits.LIMIT_WAITS_PER_REQUEST else None
                if seconds is not None:
                    limit_waits += 1
                    self._wait(seconds, f"A per-minute limit was reached. Waiting {service.limits._span(seconds)}, then asking again...")
                    continue
                seconds = service.limits._busy_wait(e, busy_waits)
                if seconds is not None:
                    busy_waits += 1
                    tries = len(service.limits.busy_waits()) + 1
                    ui.view._detail(f"  [dim]{escape(service.client._format_api_error(e))}[/dim]")
                    self._wait(seconds, f"{core.backend.BACKEND_NAME} is busy. Asking again in {service.limits._span(seconds)} "
                                        f"(try {busy_waits + 1} of {tries})...")
                    continue
                if busy_waits:
                    e.eustace_tries = busy_waits + 1    # for what the user is told (agent.loop._explain_failure)
                self._fall_back(e)

    def _wait(self, seconds: float, saying: str) -> None:
        """Waits with `saying` on the status line. ESC or Ctrl+C ends the wait and the request."""
        ui.status._clear_status_line()
        ui.status._show_status_line(f"{saying[:1].upper() + saying[1:]} (press ESC or Ctrl+C to stop)")
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            ui.esc.check_user_abort()
            ui.status._star_tick()
            time.sleep(min(0.1, max(until - time.monotonic(), 0)))
        ui.status._clear_status_line()
        if self.status:
            ui.status._show_status_line(self.status)

    def _fall_back(self, e: Exception) -> None:
        """DEV MODE ONLY. After a failure that waiting did not cure (the model is too busy, or over its quota):
        points the request at the next model to turn to, or raises the first failure when there is none left.
        On any other service the failure is raised as it came: service.limits.dev_fallback_models is empty there."""
        if self.first_failure is None:
            if not core.env.DEV_MODE or not (service.limits._busy(e) or getattr(e, "status_code", None) == 429):
                raise e
            ui.status._show_status_line(f"{self.kwargs['model']} is not answering. Looking for another model... (press ESC or Ctrl+C to stop)")
            self.first_failure, self.chosen = e, self.kwargs["model"]
            listed = [] if os.environ.get(service.limits.DEV_FALLBACK_ENV, "").strip() else [m for m, _ in service.keystatus._live_models()]
            self.fallbacks = service.limits.dev_fallback_models(self.chosen, listed)
            ui.esc.check_user_abort()
        else:
            ui.view._detail(f"  [dim]{escape(self.kwargs['model'])}: {escape(service.client._format_api_error(e))}[/dim]")
        if not self.fallbacks:
            failure, self.first_failure, self.kwargs["model"] = self.first_failure, None, self.chosen
            if self.tried:
                failure.eustace_also_tried = list(self.tried)
            raise failure
        self.kwargs["model"] = self.fallbacks.pop(0)
        self.tried.append(self.kwargs["model"])
        ui.status._show_status_line(f"{self.chosen} is not answering. Trying {self.kwargs['model']}... (press ESC or Ctrl+C to stop)")

    def _keep_fallback(self) -> None:
        """The model turned to has begun to answer: it is the model in use until Eustace is closed or /model
        picks another. config.json keeps the user's own choice, so the next start is back on it."""
        was, now, failure = self.chosen, self.kwargs["model"], self.first_failure
        self.first_failure = None
        core.models.MODEL = now
        security.paths.log_event("model_fallback", was=was, now=now)
        ui.status._clear_status_line()
        why = "over its limit" if getattr(failure, "status_code", None) == 429 else "too busy to answer"
        core.term.console.print(f"  [yellow]{escape(was)} is {why}, so Eustace is using {escape(now)} for the rest of this "
                                "session. /model switches back.[/yellow]")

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
                # arrived: that may be the ask itself. A key or quota refusal (401, 403, 429) is never that, and
                # neither is a service too busy to answer (a 5xx): a second try that got through would be taken
                # for proof that the model refuses the ask, and its counts would never be asked for again.
                status = getattr(e, "status_code", None)
                if not (asked and known is None and not started and isinstance(status, int)
                        and status not in (401, 403, 429) and status < 500 and not _is_context_error(e)):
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
