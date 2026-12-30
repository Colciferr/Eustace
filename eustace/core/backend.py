"""Which service Eustace talks to, and the notice some addresses require."""

import os
from urllib.parse import urlsplit

import eustace.core.log  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core

# --- Backend selection ---
# The endpoint is a setting kept beside the key: EUSTACE_API_URL in <EUSTACE_HOME>/.env (or the environment).
# Any OpenAI-compatible address works. No address is built in: the first run asks for it, like the key.
API_URL_ENV = "EUSTACE_API_URL"
API_URL_WARNING = ""
GENAI_MIL_DOMAIN = "genai.mil"


def _endpoint_setting(raw: str | None, default: str = "") -> tuple[str, str]:
    """(the endpoint to use, a warning to show or ""). The key is sent to this address, so it must be https; plain
    http is accepted only for this PC itself (a local model server). default is what an empty or unusable value
    becomes: "" means there is no endpoint yet and the first run has to ask."""
    value = (raw or "").strip().strip('"').strip("'")
    if not value:
        return default, ""
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
    except ValueError:
        parts, host = None, ""
    local = host in ("localhost", "127.0.0.1", "::1")
    if not host or parts.scheme not in ("https", "http") or (parts.scheme == "http" and not local) \
            or parts.username or parts.password or any(ord(c) <= 32 or ord(c) == 127 for c in value):
        return default, (f"{API_URL_ENV} is not a usable address (it must start with https://, or http:// for "
                         "localhost)" + (f", so Eustace is using {default}" if default else "."))
    if not core.policy._host_allowed(host):
        return default, (f"{core.policy.POLICY_SAYS} limited Eustace to these AI services: {', '.join(core.policy.POLICY['hosts'])}. "
                         f"{host} is not one of them.")
    return value, ""


# The services the first start and Settings offer by name, each with the address its own documentation gives for
# OpenAI-compatible requests (read 2026-12-30). The person picks one and pastes a key; "another service" takes
# any address. An address is never guessed from a name: a service that is not here is typed in.
PROVIDERS: tuple[tuple[str, str], ...] = (
    ("OpenAI", "https://api.openai.com/v1"),
    ("Claude (Anthropic)", "https://api.anthropic.com/v1/"),
    ("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai/"),
    ("OpenRouter", "https://openrouter.ai/api/v1"),
    ("Groq", "https://api.groq.com/openai/v1"),
    ("DeepSeek", "https://api.deepseek.com"),
    ("GenAI.mil", "https://api.genai.mil/v1"),
    ("Ollama on this PC", "http://localhost:11434/v1"),
    ("LM Studio on this PC", "http://localhost:1234/v1"),
)


def providers() -> list[tuple[str, str]]:
    """The named services this PC may use: all of them, or those its policy's list of hosts lets through."""
    return [(name, url) for name, url in PROVIDERS if core.policy._host_allowed(urlsplit(url).hostname or "")]


def _provider_name(url: str) -> str:
    """The name of the listed service whose address this is, or ""."""
    at = (url or "").strip().rstrip("/").lower()
    return next((name for name, listed in PROVIDERS if at and listed.rstrip("/").lower() == at), "")


def needs_no_key(url: str) -> bool:
    """A model server on this PC itself asks for no key (Ollama and LM Studio ignore whatever is sent)."""
    try:
        return (urlsplit(url).hostname or "") in ("localhost", "127.0.0.1", "::1")
    except ValueError:
        return False


def _backend_name(url: str) -> str:
    if _provider_name(url):
        return _provider_name(url)
    try:
        host = (urlsplit(url).hostname or "").lower() if url else ""
    except ValueError:   # an address that cannot be read is not GenAI.mil's
        host = ""
    if host == GENAI_MIL_DOMAIN or host.endswith("." + GENAI_MIL_DOMAIN):
        return "GenAI.mil"
    return host or "the AI service"


def _on_genai_mil() -> bool:
    """Whether the endpoint in use is GenAI.mil's, which lists most models twice (see tool_enabled_model)."""
    return not core.env.DEV_MODE and _backend_name(BACKEND_BASE_URL) == "GenAI.mil"


# The green bar across the top of the screen. Eustace shows it only while the endpoint in use is exactly
# GenAI.mil's API (IL5_ENDPOINT): the line is that service's authorization, and it would be false of any other
# address (--devmode's public API, a local model, another host or path under genai.mil, anything else in
# EUSTACE_API_URL). Plain ASCII, so it draws in any console font. A window too narrow for the whole line gets
# the longest shorter wording that fits.
IL5_ENDPOINT = ("api.genai.mil", "/v1")   # the host and the path
IL5_BANNER = "IL5 - CUI AND PII ONLY - NO PHI"
IL5_BANNER_SHORTER = ("IL5 - NO PHI", "IL5")
IL5_BANNER_COLORS = ("#ffffff", "#007a33")   # the text and the bar


def _on_il5_endpoint() -> bool:
    """Whether the endpoint in use is IL5_ENDPOINT over https and nothing else. Letter case, a trailing slash,
    a spelled-out :443 and a left-out https:// make no difference; any other scheme, host, port or path does,
    and so does a user name, a query or a fragment."""
    if core.env.DEV_MODE:
        return False
    url = (BACKEND_BASE_URL or "").strip()
    if any(ord(c) <= 32 or ord(c) == 127 for c in url):   # urlsplit would drop a tab or a line break and read on
        return False
    try:
        parts = urlsplit(url if "://" in url else "https://" + url)
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        return False
    return (parts.scheme == "https" and (host, parts.path.rstrip("/").lower()) == IL5_ENDPOINT
            and port in (None, 443) and "@" not in parts.netloc and not parts.query and not parts.fragment
            and "?" not in url and "#" not in url)


def il5_banner(columns: int) -> str:
    """The authorization line for a row of `columns` cells, centered and filling the row, or "" when the
    endpoint is not GenAI.mil's API (or the row has no room for even the shortest wording)."""
    if not _on_il5_endpoint():
        return ""
    for wording in (IL5_BANNER, *IL5_BANNER_SHORTER):
        if len(wording) <= columns:
            return wording.center(columns)
    return ""


def _models_built_in() -> bool:
    """Whether DEFAULT_MODEL and AVAILABLE_MODELS are the models of the service in use. They are GenAI.mil's
    (dev mode has its own), so they hold on GenAI.mil, in dev mode, and before any service is chosen. Any other
    service has its own models: the one saved at the first start, or those it lists."""
    return core.env.DEV_MODE or not BACKEND_BASE_URL or _on_genai_mil()


def default_model() -> str:
    """The model to start with when none is saved, or "" on a service that does not have it."""
    return DEFAULT_MODEL if _models_built_in() else ""


def builtin_models() -> list[tuple[str, str]]:
    """The models Eustace knows without asking the service: none on a service that is not GenAI.mil."""
    return list(AVAILABLE_MODELS) if _models_built_in() else []


if core.env.DEV_MODE:
    BACKEND_NAME = "Gemini API (DEV)"
    BACKEND_BASE_URL = f"https://{core.policy.DEV_HOST}/v1beta/openai/"
    API_KEY_ENV = "GEMINI_API_KEY"
    DEFAULT_MODEL = os.environ.get("EUSTACE_DEV_MODEL", "").strip() or "gemini-3.1-flash-lite"
    AVAILABLE_MODELS = [
        (DEFAULT_MODEL, "Dev-mode default (override with EUSTACE_DEV_MODEL); /model lists live IDs"),
    ]
else:
    API_KEY_ENV = "STARK_API_KEY"
    # "" until the first run has asked for the address (ensure_api_url); an unusable saved one is asked for again
    BACKEND_BASE_URL, API_URL_WARNING = _endpoint_setting(os.environ.get(API_URL_ENV))
    BACKEND_NAME = _backend_name(BACKEND_BASE_URL)
    # IDs as listed by GenAI.mil's model list on 2026-11-30. /model also adds anything the service lists
    # that is not here, so a new model shows up without a code change. Older IDs saved in config.json keep working.
    AVAILABLE_MODELS = [
        ("gemini-4-hydrogen-withtools", "Fast & light (quick tasks)"),
        ("gemini-4-carbon-withtools",   "Fast daily driver (Default)"),
        ("gemini-4-neon-withtools",     "Balanced speed & stronger reasoning"),
        ("gemini-4-argon-withtools",    "Flagship for complex analysis & code"),
        ("gemini-3.8-flash-withtools",  "Legacy 3.x fallback"),
    ]
    DEFAULT_MODEL = "gemini-4-carbon-withtools"
