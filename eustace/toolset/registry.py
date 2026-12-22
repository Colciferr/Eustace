"""The tool registry: @tool is the single place a tool is declared."""

import inspect
import types
import typing

import eustace.security.checkpoints  # noqa: F401  (the module before this one: see eustace/__init__.py)

# ---------------------------------------------------------------------
# Tool registry: @tool is the single place a tool is declared. The model-facing schema is derived from the
# function itself (name, docstring, annotations, defaults) plus the per-parameter descriptions given here.
# Parameters without a description stay internal: they are not in the schema and the model cannot pass them.
# ---------------------------------------------------------------------

TOOLS: list[dict] = []                    # schemas sent to the model, in declaration order
AVAILABLE_FUNCTIONS: dict = {}            # tool name -> function
TOOL_FRIENDLY_LABELS: dict[str, str] = {} # tool name -> short progress label
_TOOL_SCHEMAS: dict[str, dict] = {}       # tool name -> its JSON-schema "parameters" object
# Parameters whose tool reads more shapes than its schema names, and says in its own words what is wrong with the
# rest: "tool.parameter", or "tool.parameter.field" for a field of the objects in it. The check of a call's
# arguments (agent.calls._parse_tool_args) leaves these to the tool. A tool adds its own, above its definition.
OWN_SHAPES: set[str] = set()
_JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean", dict: "object"}


def _json_type(annotation) -> dict:
    """JSON-schema fragment for a parameter annotation: X | None is treated as X, list[X] as an array of X."""
    origin, args = typing.get_origin(annotation), [a for a in typing.get_args(annotation) if a is not type(None)]
    if origin in (typing.Union, types.UnionType):
        return _json_type(args[0])
    if annotation is list or origin is list:
        return {"type": "array", "items": _json_type(args[0])} if args else {"type": "array"}
    return {"type": _JSON_TYPES[origin or annotation]}


def tool(label: str, **param_docs):
    """Registers the decorated function as a model-callable tool. `label` is the progress text shown while it
    runs; each keyword documents one parameter and exposes it to the model."""
    def register(fn):
        sig, hints = inspect.signature(fn), typing.get_type_hints(fn)
        unknown = set(param_docs) - set(sig.parameters)
        if unknown:
            raise TypeError(f"@tool on {fn.__name__}: no such parameter(s) {sorted(unknown)}")
        params = {
            "type": "object",
            # a plain string documents the parameter; a dict is a complete schema for it (nested structures)
            "properties": {n: d if isinstance(d, dict) else {**_json_type(hints[n]), "description": d}
                           for n, d in param_docs.items()},
            "required": [n for n, p in sig.parameters.items() if n in param_docs and p.default is p.empty],
        }
        description = " ".join(inspect.getdoc(fn).split())
        TOOLS.append({"type": "function", "function": {"name": fn.__name__, "description": description, "parameters": params}})
        _TOOL_SCHEMAS[fn.__name__] = params
        AVAILABLE_FUNCTIONS[fn.__name__] = fn
        TOOL_FRIENDLY_LABELS[fn.__name__] = label
        return fn
    return register
