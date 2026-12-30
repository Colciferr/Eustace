"""What the service says about its limits: credits, rate limits, and the key's expiry."""

from datetime import datetime, timezone
import math
import os
import re
import time

import eustace.service.keystatus  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, service, ui

# ---------------------------------------------------------------------
# WHAT THE SERVICE SAYS ABOUT ITS LIMITS. GenAI.mil's gateway puts this in the headers of every answer: the
# day's allowance of credits (tokens times the model's weights), how much of it is left and when it starts
# again, the per-minute limits, and, in a key's last week, when the key expires. Another service sends none of
# these headers and nothing here shows.
# ---------------------------------------------------------------------

SERVICE: dict = {}   # credits_limit, credits_left, credits_reset (a time.time()), credits_used (the last answer's),
                     # spent (the fall in credits_left seen this run), tokens_limit, requests_limit (per minute),
                     # key_expiring, key_expires (a time.time(), or None when only "soon" was said), warned (the
                     # low-credit level already said), key_warned, unlock_url
_SERVICE_HEADERS = {"x-ratelimit-limit-credits-day": "credits_limit", "x-ratelimit-remaining-credits-day": "credits_left",
                    "x-ratelimit-reset-credits-day": "credits_reset", "x-ratelimit-credits-used": "credits_used",
                    "x-ratelimit-limit-tokens-minute": "tokens_limit", "x-ratelimit-limit-requests-minute": "requests_limit"}
CREDIT_WARNING_LEVELS = (10, 25)     # percent of the day's credits left at which Eustace says so, once each
LIMIT_WAIT_MAX_SECONDS = 90.0        # a per-minute limit is waited out; a longer wait is the user's to decide
LIMIT_WAIT_PAD_SECONDS = 1.0
LIMIT_WAITS_PER_REQUEST = 1
# A service that is too busy to answer (a 5xx: Gemini's "This model is currently experiencing high demand") is
# asked again after each of these waits, with the wait showing and ESC ending it. Dev mode waits less: it has
# other models to turn to (dev_fallback_models), and an overloaded model often stays that way for minutes.
BUSY_WAITS_SECONDS = (2.0, 4.0, 8.0, 16.0)
DEV_BUSY_WAITS_SECONDS = (2.0, 5.0)
DEV_FALLBACK_ENV = "EUSTACE_DEV_FALLBACK_MODELS"   # model IDs to turn to, in order, or "none" to stay with the model chosen
DEV_FALLBACK_TRIES = 3
# What the public API listed on 2026-12-21, for when its model list does not answer either
DEV_FALLBACK_MODELS = ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.8-flash", "gemini-3.6-flash")
_FLASH_MODEL = re.compile(r"gemini-(\d+)(?:\.(\d+))?-flash(-lite)?")   # the released ones: no -preview, no dated copy
_BUSY_WORDS = re.compile(r"overloaded|high demand", re.IGNORECASE)


def _number(value) -> float | None:
    """A count the service sent, or None for anything that is not a number from zero to more than any real count."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if 0 <= n <= 1e15 else None   # also turns away nan and inf


def _headers_of(answer) -> dict:
    """The headers of an answer, or of the answer behind a failed request, names in lower case; {} when there
    are none to read."""
    try:
        return {str(k).lower(): str(v) for k, v in getattr(answer, "response", answer).headers.items()}
    except Exception:
        return {}


def note_headers(headers: dict) -> None:
    """Keeps what one answer's headers (names in lower case) say about credits and the key. Expiry, once said,
    stays said for this run: an answer without it may only be an answer of a kind that never carries it."""
    before = SERVICE.get("credits_left")
    for header, key in _SERVICE_HEADERS.items():
        n = _number(headers.get(header))
        if n is not None:
            SERVICE[key] = time.time() + n if key == "credits_reset" else n
    left = SERVICE.get("credits_left")
    if before is not None and left is not None and left < before:
        SERVICE["spent"] = SERVICE.get("spent", 0) + before - left
    soon = headers.get("x-stark-key-expiring-soon", "").strip().lower() == "true"
    try:
        expires = datetime.fromisoformat(headers.get("x-stark-key-expires-at", "").strip().replace("Z", "+00:00"))
        expires = (expires if expires.tzinfo else expires.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, OverflowError, OSError):
        expires = None
    if soon or expires is not None:
        SERVICE.update(key_expiring=True, key_expires=expires if expires is not None else SERVICE.get("key_expires"))
    if ui.view.SCREEN is not None:
        ui.view.SCREEN.invalidate()


def note_response(response) -> None:
    """The HTTP client calls this with every answer as its headers arrive, on whichever thread asked. It must
    never raise: a fault here would fail the request it is watching."""
    try:
        note_headers(_headers_of(response))
    except Exception:
        pass


def credits_left() -> tuple[float, float | None, int | None] | None:
    """(credits left today, the day's allowance or None, the percentage left or None), or None when the service
    has not said or what it said is past its own reset time."""
    left, limit, reset = SERVICE.get("credits_left"), SERVICE.get("credits_limit") or None, SERVICE.get("credits_reset")
    if left is None or (reset is not None and time.time() >= reset):
        return None
    return left, limit, min(int(100 * left / limit), 100) if limit else None


def _clock(when: float) -> str:
    """'6:12 AM', with 'tomorrow', the weekday or the date when that is not today. '' for a time no calendar has."""
    try:
        t = datetime.fromtimestamp(when)
    except (ValueError, OverflowError, OSError):
        return ""
    days = (t.date() - datetime.now().date()).days
    day = "" if days == 0 else " tomorrow" if days == 1 else f" on {t:%A}" if 1 < days < 7 else f" on {t:%d %b %Y}"
    return f"{t:%I:%M %p}".lstrip("0") + day


def _span(seconds: float) -> str:
    """'40 seconds', '23 min', '16 h 4 min', '2 h', '3 days'."""
    seconds = int(math.ceil(seconds))
    if seconds < 120:
        return f"{seconds} second{'' if seconds == 1 else 's'}"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{minutes} min"
    if minutes >= 48 * 60:
        return f"{minutes // 1440} days"
    return f"{minutes // 60} h" + (f" {minutes % 60} min" if minutes % 60 else "")


def credits_label(short: bool = False) -> str:
    """'41.2k of 100.0k credits left today (41%), starting again at about 6:12 AM', or for the top row
    '41% credits left'. '' when the service has not said."""
    found = credits_left()
    if not found:
        return ""
    left, limit, percent = found
    if short:
        return f"{percent}% credits left" if percent is not None else f"{ui.commands._short_count(int(left))} credits left"
    text = f"{ui.commands._short_count(int(left))} credits left today"
    if limit:
        text = f"{ui.commands._short_count(int(left))} of {ui.commands._short_count(int(limit))} credits left today ({percent}%)"
    clock = _clock(SERVICE.get("credits_reset") or math.inf)
    return text + (f", starting again at about {clock}" if clock else "")


def budget_note() -> str:
    """What the model is told about the day's credits with a request, or "". It is said from the level at which
    the user is warned (CREDIT_WARNING_LEVELS) and not above it: a limit that is far off is nothing to plan
    around, and a model that is shown a countdown all day starts to stop early. The steps are requests the
    size of the last one, by the service's own price for it."""
    found = credits_left()
    if not found or found[2] is None or found[2] > max(CREDIT_WARNING_LEVELS) or found[0] <= 0:
        return ""
    left, _, percent = found
    last = SERVICE.get("credits_used")
    steps = f", enough for about {int(left // last)} more steps the size of the last one" if last and last > 0 else ""
    clock = _clock(SERVICE.get("credits_reset") or math.inf)
    return (f"the user has {percent}% of today's credits left{steps}" + (f", and no more until about {clock}" if clock else "")
            + ". Do what was asked in as few steps as you can. If it cannot all be done, do the part that matters "
              "most and say what is left.")


def key_expiry() -> str:
    """'expires in 3 days' during the key's last week, else ''."""
    if not SERVICE.get("key_expiring"):
        return ""
    expires = SERVICE.get("key_expires")
    if expires is None:
        return "expires within a week"
    left = expires - time.time()
    if left <= 0:
        return "has expired"
    if left < 86400:
        return f"expires at {_clock(expires)}"
    return f"expires in {int(left // 86400)} day{'' if left < 2 * 86400 else 's'}"


def api_label() -> str:
    """The state of the key in a few words, for the corner of the screen and /status."""
    state = service.keystatus.API_STATUS["state"]
    if state == "locked":
        return service.keystatus.locked_label()
    return f"API key {key_expiry()}" if state == "ok" and key_expiry() else service.keystatus.API_STATUS_LABELS[state]


def service_notices() -> list[str]:
    """What the user should hear now and has not yet: the day's credits running low (once at each level), and
    the key nearing its expiry (once a run). Called between requests, never while an answer is arriving."""
    out = []
    left, _, percent = credits_left() or (None, None, None)
    level = next((n for n in CREDIT_WARNING_LEVELS if percent is not None and percent <= n), None)
    if level is None:
        SERVICE["warned"] = None            # above every level (a new day): each can be said again
    elif SERVICE.get("warned") is None or level < SERVICE["warned"]:
        SERVICE["warned"] = level
        if left > 0:                        # with none left the refusal has just said so, and when they start again
                out.append(f"{credits_label()}. /compact makes every request smaller, and /model shows what "
                       "each model costs.")
    if key_expiry() and not SERVICE.get("key_warned"):
        SERVICE["key_warned"] = True
        out.append(f"Your API key {key_expiry()}. Renew it on the {core.backend.BACKEND_NAME} site.")
    return out


def _retry_delay(err: dict) -> float | None:
    """The wait the public Gemini API names inside a refusal (details: retryDelay "23s"), in seconds."""
    details = err.get("details")
    for d in details if isinstance(details, list) else []:
        delay = d.get("retryDelay") if isinstance(d, dict) else None
        if isinstance(delay, str) and delay.endswith("s"):
            return _number(delay[:-1])
    return None


def _limit_hit(e: Exception) -> tuple[str | None, float | None]:
    """Which limit a 429 is about, and how many seconds until it lifts where the service says: "day" (the day's
    credits are used up), "minute" (a per-minute limit, short enough to wait out), "long" (told to wait longer
    than that), or None when the service gave nothing to go on."""
    headers, err = _headers_of(e), service.client._error_body(e)
    hint = next((n for n in (_number(headers.get("retry-after")), _number(err.get("retry_after_seconds")), _retry_delay(err))
                 if n is not None), None)
    left = _number(headers.get("x-ratelimit-remaining-credits-day"))
    if "credit" in f"{err.get('code')} {err.get('type')}".lower() or (left is not None and left <= 0):
        reset = _number(headers.get("x-ratelimit-reset-credits-day"))
        return "day", reset if reset is not None else hint
    if hint is None:   # no wait named: the per-minute window that is empty says when it refills
        resets = [_number(headers.get(f"x-ratelimit-reset-{unit}-minute")) for unit in ("tokens", "requests")
                  if _number(headers.get(f"x-ratelimit-remaining-{unit}-minute")) == 0]
        hint = max((n for n in resets if n is not None), default=None)
    if hint is None:
        return None, None
    return ("minute" if hint <= LIMIT_WAIT_MAX_SECONDS else "long"), hint


def _limit_advice(e: Exception) -> str:
    """What to do about a 429, in a sentence."""
    kind, seconds = _limit_hit(e)
    clock = _clock(time.time() + seconds) if seconds else ""
    wait = f"in {_span(seconds)}" + (f", at about {clock}" if clock else "") if seconds else "within a day"
    if kind == "day":
        return (f"Today's credits are used up. They start again {wait}. Switching models is unlikely to help: "
                "one daily allowance covers them all.")
    if kind == "minute":
        return f"A per-minute limit was reached. Try again in {_span(seconds)}."
    if kind == "long":
        # the public Gemini API (the one that names its wait this way) counts each model's quota by itself
        other = " Or switch models with /model." if _retry_delay(service.client._error_body(e)) is not None else ""
        return f"The service asks you to try again {wait}.{other}"
    return "Switch models with /model" + (" or set EUSTACE_DEV_MODEL." if core.env.DEV_MODE else ", or wait and retry.")


def _limit_wait(e: Exception) -> float | None:
    """Seconds to wait before sending a request again after this failure, or None when waiting is not the answer."""
    if getattr(e, "status_code", None) != 429:
        return None
    kind, seconds = _limit_hit(e)
    return seconds + LIMIT_WAIT_PAD_SECONDS if kind == "minute" else None


def _busy(e: Exception) -> bool:
    """Whether a failure is the service saying it cannot answer just now (a 5xx, or the same said inside a
    reply that had not begun), which a moment's wait may cure. A refusal of the request itself never is."""
    status = getattr(e, "status_code", None)
    if isinstance(status, int):
        return status >= 500
    if not isinstance(e, service.client.APIStatusError):
        return False
    err = service.client._error_body(e)
    code = _number(err.get("code"))
    return ((code is not None and code >= 500) or str(err.get("status") or "").upper() == "UNAVAILABLE"
            or bool(_BUSY_WORDS.search(str(err.get("message") or ""))))


def busy_waits() -> tuple:
    return DEV_BUSY_WAITS_SECONDS if core.env.DEV_MODE else BUSY_WAITS_SECONDS


def _busy_wait(e: Exception, waited: int) -> float | None:
    """Seconds to wait before sending a request again after this failure, having waited `waited` times for it
    already; None when the service is not merely busy, the tries are used up, or it asks to be left alone for
    longer than Eustace waits by itself."""
    waits = busy_waits()
    if not _busy(e) or waited >= len(waits):
        return None
    asked = _number(_headers_of(e).get("retry-after"))
    if asked is not None and asked > LIMIT_WAIT_MAX_SECONDS:
        return None
    return max(waits[waited], asked or 0.0)


def _flash_rank(model_id: str, lite: bool):
    """Sort key among the public API's flash models: the kind in use first (lite or not), newest first."""
    major, minor, is_lite = _FLASH_MODEL.fullmatch(model_id).groups()
    return (bool(is_lite) != lite, -int(major), -int(minor or 0))


def dev_fallback_models(current: str, listed: list[str] | None = None) -> list[str]:
    """The models to turn to when `current` stays too busy or over its quota, best first. DEV MODE ONLY: on any
    other service this is empty, and Eustace never answers with a model the user did not choose. They are the
    released flash models the public API lists now (listed; the built-in names when it does not say), the kind
    in use first and the newest first, or the ones EUSTACE_DEV_FALLBACK_MODELS names, in its order."""
    if not core.env.DEV_MODE:
        return []
    named = os.environ.get(DEV_FALLBACK_ENV, "").strip()
    if named:
        wanted = [] if named.lower() in ("none", "off", "0") else [m.strip() for m in named.split(",")]
        found = [m for m in dict.fromkeys(wanted) if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", m)]
    else:
        found = [m for m in dict.fromkeys(listed or DEV_FALLBACK_MODELS)
                 if _FLASH_MODEL.fullmatch(m) and core.models.MODEL_INFO.get(m, {}).get("tools") is not False]
        found.sort(key=lambda m: _flash_rank(m, lite="lite" in current.lower()))
    return [m for m in found if m != current][:DEV_FALLBACK_TRIES]
