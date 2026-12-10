"""The console everything is printed to."""

from rich.console import Console

import eustace.core.models  # noqa: F401  (the module before this one: see eustace/__init__.py)

console = Console()
