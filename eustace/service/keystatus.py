"""Whether the API key works: checked at start and after every request."""

import re
import threading
from urllib.parse import urlsplit

import eustace.service.client  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, service, ui

# ---------------------------------------------------------------------
# API KEY STATUS: checked when Eustace starts and after every request, shown in the corner of the screen.
# GenAI.mil keys lock themselves every few days and have to be unlocked by hand on its site. Any other service
# that refuses a key is told of in general words (locked_help, locked_label): its key is wrong, expired or without access.
# ---------------------------------------------------------------------

API_CHECK_TIMEOUT_SECONDS = 10.0
API_STATUS: dict = {"state": "unknown", "detail": ""}   # unknown | checking | ok | locked | unreachable
API_STATUS_LABELS = {"unknown": "API key not checked", "checking": "Checking API key", "ok": "API key OK",
                     "locked": "API key locked", "unreachable": "Can't reach the AI service"}
API_REFUSED_LABEL = "API key not accepted"   # the "locked" state on a service other than GenAI.mil
API_LOCKED_HELP = ("The AI service rejected your API key. GenAI.mil keys lock themselves every few days: unlock "
                   "yours on the GenAI.mil site, then type /key to check it again.")
API_REFUSED_HELP = ("{name} rejected your API key. The key may be incorrect or expired, or it may not have access "
                    "to this service. Replace the key in Settings, then type /key to check it again.")
MODEL_REFUSED_HELP = "Your API key works, but it is not allowed to use this model. Type /model and pick another."
_MODEL_REFUSED = re.compile(r"insufficient.{0,10}scope|scope.{0,40}model|model.{0,40}scope", re.IGNORECASE)


def _model_refused(e: Exception) -> bool:
    """A 403 that is about the model asked for, not the key: the service accepted the key and says its scope does
    not cover that model."""
    err = service.client._error_body(e)
    return (getattr(e, "status_code", None) == 403
            and bool(_MODEL_REFUSED.search(" ".join(str(err.get(k) or "") for k in ("code", "type", "message")))))


def _unlock_url(e: Exception) -> str:
    """The address the service gives for unlocking the key (error.unlock_url), when it is a plain https address
    on the service's own site. Anything else is not shown: the user is being told where to sign in."""
    url = str(service.client._error_body(e).get("unlock_url") or "")
    if not re.fullmatch(r"https://[!-~]{1,300}", url):
        return ""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    site = core.backend.GENAI_MIL_DOMAIN if core.backend._on_genai_mil() else (urlsplit(core.backend.BACKEND_BASE_URL).hostname or "").lower()
    return url if site and parts.username is None and (host == site or host.endswith("." + site)) else ""


def locked_help() -> str:
    """What to do about a key the service refused (401 or 403). Only GenAI.mil's keys lock themselves."""
    url = service.limits.SERVICE.get("unlock_url")
    if not core.backend._on_genai_mil():
        return API_REFUSED_HELP.format(name=core.backend.BACKEND_NAME) + (f" {core.backend.BACKEND_NAME} gives this address for it: {url}" if url else "")
    return API_LOCKED_HELP + (f" The service gives this address for unlocking it: {url}" if url else "")


def locked_label() -> str:
    """The "locked" state in a few words: GenAI.mil's keys lock, any other service's key was not accepted."""
    return API_STATUS_LABELS["locked"] if core.backend._on_genai_mil() else API_REFUSED_LABEL


def _api_state_for(e: Exception) -> tuple[str, str] | None:
    """What a failed request says about the key: locked (401/403), unreachable (no answer, or a server fault),
    ok (the service answered and turned the request down for another reason), or None when it says nothing.
    A refusal of the key also leaves the unlock address the service sent with it, if any, for locked_help."""
    status = getattr(e, "status_code", None)
    if _model_refused(e):
        return "ok", ""
    if status in (401, 403):
        service.limits.SERVICE["unlock_url"] = _unlock_url(e)
        return "locked", f"{core.backend.BACKEND_NAME} answered HTTP {status}"
    if isinstance(status, int):
        return ("unreachable", f"{core.backend.BACKEND_NAME} answered HTTP {status}") if status >= 500 else ("ok", "")
    # by name as well: with the SDK fallback in use, a failed connection is the SDK's own class of that name
    if isinstance(e, (service.client.APIConnectionError, ConnectionError, TimeoutError)) or type(e).__name__ in ("APIConnectionError", "APITimeoutError"):
        return "unreachable", f"no answer from {core.backend.BACKEND_NAME} ({type(e).__name__})"
    return None


def _set_api_status(state: str, detail: str = "") -> None:
    API_STATUS.update(state=state, detail=detail)
    if ui.view.SCREEN is not None:
        ui.view.SCREEN.invalidate()


def note_api_error(e: Exception) -> None:
    """Records what a failed request showed about the key, so the indicator follows real traffic too."""
    found = _api_state_for(e)
    if found:
        _set_api_status(*found)


def check_api_key(client=None) -> tuple[str, str]:
    """Asks the service whether the key works, without starting a conversation: the model list first (free),
    then, unless that answered cleanly, a one-token request to the chat endpoint, which is the one that counts
    (a gateway can answer 403 or 404 for an address it does not serve, whatever the key). `client` is one made
    for a key that is not in use yet (core.key.replace_api_key); left out, the key in use is checked."""
    client = client or core.key.client
    if client is None:
        return "unknown", "not connected yet"
    quick = client.with_options(timeout=API_CHECK_TIMEOUT_SECONDS, max_retries=0)
    try:
        _list_models(quick)
        return "ok", ""
    except Exception as e:
        if getattr(e, "status_code", None) is None:
            return _api_state_for(e) or ("unknown", f"the check failed ({type(e).__name__})")
    try:
        quick.chat.completions.create(model=core.models.MODEL, messages=[{"role": "user", "content": "ping"}], max_tokens=1)
        return "ok", ""
    except Exception as e:
        return _api_state_for(e) or ("unknown", f"the check failed ({type(e).__name__})")


def start_api_key_check() -> threading.Thread:
    """Checks the key in the background so a slow network never delays the first prompt."""
    _set_api_status("checking")

    def work():
        try:
            _set_api_status(*check_api_key())
            if API_STATUS["state"] == "ok":
                # kept in LISTED for the Model box in Settings, which must not wait for the service
                settle_model([m for m, _ in _live_models()])
        except Exception as e:  # never let the check take Eustace down
            _set_api_status("unknown", f"the check failed ({type(e).__name__})")

    thread = threading.Thread(target=work, name="eustace-key-check", daemon=True)
    thread.start()
    return thread



def _extra(obj, name: str):
    """A field the service adds to an object beyond the usual ones, wherever the object keeps it."""
    value = getattr(obj, name, None)
    if value is None:
        value = (getattr(obj, "model_extra", None) or {}).get(name)
    return value


def _remember_model(m) -> str:
    """Keeps what the service's model list says about one model, and returns its ID. GenAI.mil's gateway gives
    each model its capabilities (chat, tools, vision, embeddings...) and its credit weights: what a token sent
    and a token received cost against the daily allowance. A service that says neither leaves nothing here."""
    mid = str(getattr(m, "id", "")).removeprefix("models/")
    caps, weights = _extra(m, "capabilities"), _extra(m, "credit_weights")
    info = {k: v for k, v in (caps.items() if isinstance(caps, dict) else ()) if isinstance(v, bool)}
    if isinstance(weights, dict):
        pair = (service.limits._number(weights.get("input")), service.limits._number(weights.get("output")))
        if None not in pair:
            info["weights"] = pair
    if info:
        core.models.MODEL_INFO[mid] = info
    else:
        core.models.MODEL_INFO.pop(mid, None)
    return mid


def _list_models(quick) -> list[str]:
    """The IDs in the service's model list, asked for now. Free on GenAI.mil: it does not count against a limit."""
    return [_remember_model(m) for m in getattr(quick.models.list(), "data", None) or []]


def weights_label(model_id: str) -> str:
    """'1x in, 2x out': the model's credit weights, or '' when the service has not given them."""
    pair = core.models.MODEL_INFO.get(model_id, {}).get("weights")
    return "{:g}x in, {:g}x out".format(*pair) if pair else ""


NO_MODEL_HELP = "No model is selected for {name}. Type /model to select one."


def settle_model(listed: list[str]) -> None:
    """With no model selected (a service other than GenAI.mil, and none saved): takes the model Eustace starts
    with where this service lists it, or the service's only model. Otherwise none stays selected and a request
    says so (NO_MODEL_HELP): a model the service does not have is never sent to it."""
    if core.models.MODEL:
        return
    if core.backend.DEFAULT_MODEL in listed:
        core.models.MODEL = core.backend.DEFAULT_MODEL
    elif len(listed) == 1:
        core.models.MODEL = listed[0]
        core.config._update_config(model=listed[0])


LISTED: dict = {"models": []}   # the chat models the service last listed (_live_models), for screens that cannot wait for it


def _live_models() -> list[tuple[str, str]]:
    """Chat model IDs the service itself lists right now, so /model shows new ones without a code change.
    Empty when the service has no model list, the key is locked, or it does not answer within a few seconds."""
    if core.key.client is None:
        return []
    try:
        found = []
        for mid in _list_models(core.key.client.with_options(timeout=API_CHECK_TIMEOUT_SECONDS, max_retries=0)):
            low = mid.lower()
            chat = core.models.MODEL_INFO.get(mid, {}).get("chat")   # the service's word where it gives one, else the name
            if chat is False or chat is None and any(
                    x in low for x in ("embedding", "imagen", "veo", "tts", "aqa", "image", "audio", "live", "robotics")):
                continue
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", mid):
                continue   # an ID is shown and saved to config; anything unusual from the service is left out
            found.append(mid)
        # GenAI.mil lists most models twice, with and without tools. Eustace needs the tool-enabled one.
        found = [mid for mid in found if f"{mid}-withtools" not in found]
        LISTED["models"] = sorted(set(found))
        return [(mid, f"Listed by {core.backend.BACKEND_NAME}") for mid in sorted(set(found))]
    except Exception:
        return []
