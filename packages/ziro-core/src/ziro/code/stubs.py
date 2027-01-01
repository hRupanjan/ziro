"""Tool schemas as Python signatures: what a script may call, and what it is checked against (F60).

Every name here can come from an MCP server, so none is copied into a signature as is.
"""
from __future__ import annotations

import builtins
import hashlib
import keyword
import re
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool

HEADER = (
    "from typing import Any, Literal, TypedDict\n\n"
    "class ToolResult(TypedDict):\n    ok: bool\n    text: str\n    data: Any\n\n"
)
"""Goes before the signatures in the ``stubs`` of ``run_script``."""

# a tool called `list` or `Any` would change what the signatures themselves mean
_TAKEN = frozenset(dir(builtins)) | {"Any", "Literal", "TypedDict", "ToolResult"}
_SIMPLE = {"string": "str", "integer": "int", "number": "float", "boolean": "bool", "null": "None"}
_MAX_DEPTH = 8  # a schema may refer to itself


def _python_names(names: Iterable[str], taken: frozenset[str] = frozenset()) -> dict[str, str]:
    """``{name: Python name}``, sorted by name, and the same for any order of ``names``.

    A name Python accepts is kept. Two others that become equal both get a suffix made from
    their own name, so which came first does not matter."""
    ordered = sorted(set(names))
    made: dict[str, str] = {}
    for name in ordered:
        py = re.sub(r"\W", "_", name, flags=re.ASCII) or "_"
        if py[0].isdigit():
            py = "_" + py
        while keyword.iskeyword(py) or py in taken:
            py += "_"
        made[name] = py
    kept = {name for name in ordered if made[name] == name}
    counts: dict[str, int] = {}
    for py in made.values():
        counts[py] = counts.get(py, 0) + 1
    used = set(made.values()) | taken
    for name in ordered:
        if name in kept or counts[made[name]] == 1:
            continue
        digest = hashlib.sha256(name.encode("utf-8", "surrogatepass")).hexdigest()
        size = 6
        while (py := f"{made[name]}_{digest[:size]}") in used:
            size += 1
        used.add(py)
        made[name] = py
    return made


def function_names(offered: Iterable[str], taken: Iterable[str] = ()) -> dict[str, str]:
    """``{bound tool name: function name}``, sorted, so the text built from it is stable. ``taken`` are function
    names that are given out already."""
    return _python_names(offered, _TAKEN | frozenset(taken))


def _schema(tool: BaseTool) -> dict[str, object]:
    """The schema the model gets for a direct call: arguments ziro injects itself are not in it."""
    schema = tool.tool_call_schema
    if isinstance(schema, dict):
        return schema
    from pydantic import BaseModel

    return schema.model_json_schema() if issubclass(schema, BaseModel) else schema.schema()  # a pydantic v1 model


def _properties(schema: Mapping[str, object]) -> dict[str, object]:
    found = schema.get("properties")
    return found if isinstance(found, dict) else {}


def argument_names(tool: BaseTool) -> dict[str, str]:
    """``{argument as code writes it: argument as the tool wants it}`` (``from_`` for ``from``)."""
    return {py: name for name, py in _python_names(_properties(_schema(tool))).items()}


def _py_type(schema: object, root: Mapping[str, object], depth: int = 0) -> str:
    if not isinstance(schema, dict) or depth > _MAX_DEPTH:
        return "Any"
    ref = schema.get("$ref")
    if isinstance(ref, str):
        target: object = root
        for part in ref.removeprefix("#").strip("/").split("/"):
            target = target.get(part) if isinstance(target, dict) else None
        return _py_type(target, root, depth + 1)
    values = [schema["const"]] if "const" in schema else schema.get("enum")
    if isinstance(values, list) and values:
        # typing.Literal takes no floats, lists or objects
        if all(v is None or isinstance(v, (str, int)) for v in values):
            return f"Literal[{', '.join(map(repr, values))}]"
        return "Any"
    kind = schema.get("type")
    options = schema.get("anyOf") or schema.get("oneOf")
    if options is None and isinstance(kind, list):
        options = [{**schema, "type": one} for one in kind]
    if isinstance(options, list) and options:
        parts = list(dict.fromkeys(_py_type(one, root, depth + 1) for one in options))
        return "Any" if "Any" in parts else " | ".join(parts)
    merged = schema.get("allOf")
    if isinstance(merged, list) and len(merged) == 1:
        return _py_type(merged[0], root, depth + 1)
    if kind == "array":
        return f"list[{_py_type(schema.get('items'), root, depth + 1)}]"
    if kind == "object":
        return f"dict[str, {_py_type(schema.get('additionalProperties'), root, depth + 1)}]"
    return _SIMPLE.get(kind, "Any") if isinstance(kind, str) else "Any"


def stub_for(py_name: str, tool: BaseTool) -> str:
    """One line: ``async def grep(*, pattern: str, path: str = ...) -> ToolResult: ...``"""
    try:
        schema = _schema(tool)
    except Exception:  # noqa: BLE001 - pydantic refuses some types; the tool still checks its own arguments
        return f"async def {py_name}(**arguments: Any) -> ToolResult: ..."
    properties = _properties(schema)
    names = _python_names(properties)
    required = schema.get("required")
    needed = required if isinstance(required, list) else []
    arguments = [
        f"{names[name]}: {_py_type(prop, schema)}" + ("" if name in needed else " = ...")
        for name, prop in properties.items()
    ]
    return f"async def {py_name}({', '.join(['*', *arguments] if arguments else [])}) -> ToolResult: ..."
