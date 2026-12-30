"""The model in use, and which models can use tools."""

import eustace.core.config  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core


def load_saved_model() -> str:
    """The user's last selected model, or the backend default ("" on a service that does not have that model)."""
    return str(core.config._read_config().get("model") or "").strip() or core.backend.default_model()


TOOLS_SUFFIX = "-withtools"
CHAT_ONLY_WARNING = ("is a chat-only model on GenAI.mil: it cannot use Eustace's tools (files, Outlook, search) and "
                     "does not follow Eustace's instructions, so it answers as a plain chatbot. Type /model and pick "
                     "one ending in -withtools.")
NO_TOOLS_WARNING = ("is listed by the service as a model without tools: it cannot use Eustace's tools (files, Outlook, "
                    "search), so it answers as a plain chatbot. Type /model and pick another.")

# What the service's model list says about each model (see _remember_model): capabilities and credit weights.
MODEL_INFO: dict[str, dict] = {}


def tool_enabled_model(model_id: str, known: list[str] | None = None) -> str:
    """GenAI.mil lists most models twice: "gemini-4-neon" is chat only, "gemini-4-neon-withtools" is the one an
    agent needs. Returns the -withtools twin when model_id is the chat-only one and the twin is known; otherwise
    model_id unchanged. Other services (dev mode, another EUSTACE_API_URL) have no such pairs and are left alone."""
    if not core.backend._on_genai_mil() or model_id.endswith(TOOLS_SUFFIX):
        return model_id
    twin = model_id + TOOLS_SUFFIX
    return twin if twin in (known if known is not None else [m[0] for m in core.backend.builtin_models()]) else model_id


def is_chat_only(model_id: str) -> bool:
    """Whether the model cannot use tools. The service's own word (capabilities.tools in its model list) decides
    wherever the name is silent. On GenAI.mil the name speaks first: -withtools has tools, and the plain name of
    a pair, or a name the service has said nothing about, is chat only."""
    said = MODEL_INFO.get(model_id, {}).get("tools")
    if not core.backend._on_genai_mil():
        return said is False
    if model_id.endswith(TOOLS_SUFFIX):
        return False
    return tool_enabled_model(model_id, [*MODEL_INFO, *(m[0] for m in core.backend.builtin_models())]) != model_id or said is not True


def chat_only_warning(model_id: str) -> str:
    return f"{model_id} {CHAT_ONLY_WARNING if core.backend._on_genai_mil() else NO_TOOLS_WARNING}"


def short_model_label(model_name: str) -> str:
    """Returns a compact badge name like 'gemini-4-argon' for UI headers."""
    return model_name.replace("-withtools", "")

MODEL = load_saved_model()
