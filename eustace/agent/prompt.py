"""The system prompt and the persona file."""

import os
from rich.markup import escape

import eustace.toolset.report  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, install

# =====================================================================
# SYSTEM PROMPT AND AGENT STREAMING LOOP
# =====================================================================

# The persona lives in system_prompt.md: the user's copy in the Eustace home (setup.ps1 puts it there and it is
# theirs to edit), else the one shipped beside this file when running from a source checkout.
GLOBAL_PROMPT_PATH = os.path.join(core.env.EUSTACE_HOME, "system_prompt.md")
BUNDLED_PROMPT_PATH = os.path.join(os.path.dirname(os.path.abspath(core.base.CLI_FILE)), "system_prompt.md")
FALLBACK_SYSTEM_PROMPT = (
    "You are Eustace, a CLI assistant running locally on the user's Windows workstation. Be clear and direct. "
    "When the user asks about a local file, look at it yourself instead of asking them to paste it."
)


def _load_persona() -> str:
    for path in (GLOBAL_PROMPT_PATH, BUNDLED_PROMPT_PATH, install.update.SHIPPED_PROMPT_PATH):
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                text = f.read().strip()
            if text:
                return text
        except OSError:
            continue
    core.term.console.print(f"[dim yellow]No persona file at {escape(GLOBAL_PROMPT_PATH)}; using the built-in default.[/dim yellow]")
    return FALLBACK_SYSTEM_PROMPT
