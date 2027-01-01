# mypy: ignore-errors
"""Writes tool_stubs.pyi from the schemas of ziro's own tools. Run with the project environment."""

import json
import keyword
import re
import sys
from pathlib import Path
from types import SimpleNamespace

from langgraph.store.memory import InMemoryStore

from ziro.lsp.tools import make_lsp_tools
from ziro.modes.tools import make_mode_tools
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.tool import make_subagent_tools
from ziro.tools.bootstrap import build_local_registry
from ziro.tools.meta_tools import make_meta_tools
from ziro.tools.shell import make_shell_tool
from ziro.tools.shell_models import ShellConfig

HIDDEN = {"state", "tool_call_id", "config", "store", "runtime"}
SIMPLE = {"string": "str", "integer": "int", "number": "float", "boolean": "bool", "null": "None"}
RESULT = (
    "from typing import Any, Literal, TypedDict\n\n"
    "class ToolResult(TypedDict):\n    ok: bool\n    text: str\n    data: Any\n\n"
    "class TaskResult(TypedDict):\n    ok: bool\n    text: str\n    data: Any\n    status: str\n\n"
)
TASK = "async def task(*, agent_id: str, prompt: str, response_format: dict[str, Any] | None = ...) -> TaskResult: ...\n"


def py_type(schema: dict, defs: dict) -> str:
    if "$ref" in schema:
        return py_type(defs.get(schema["$ref"].rsplit("/", 1)[-1], {}), defs)
    if "enum" in schema:
        return f"Literal[{', '.join(map(repr, schema['enum']))}]"
    if "anyOf" in schema:
        return " | ".join(dict.fromkeys(py_type(s, defs) for s in schema["anyOf"]))
    if schema.get("type") == "array":
        return f"list[{py_type(schema.get('items', {}), defs)}]"
    if schema.get("type") == "object":
        return "dict[str, Any]"
    return SIMPLE.get(schema.get("type"), "Any")


def as_list(made) -> list:
    return list(made) if isinstance(made, (list, tuple)) else [made]


def stub(tool) -> str:
    schema = tool.tool_call_schema.model_json_schema() if not isinstance(tool.args_schema, dict) else tool.args_schema
    need = set(schema.get("required", []))
    args = []
    for name, prop in schema.get("properties", {}).items():
        if name in HIDDEN:
            continue
        py = name + "_" if keyword.iskeyword(name) else name
        args.append(f"{py}: {py_type(prop, schema.get('$defs', {}))}" + ("" if name in need else " = ..."))
    fn = re.sub(r"\W", "_", tool.name)
    return f"async def {fn}({'*, ' if args else ''}{', '.join(args)}) -> ToolResult: ...\n"


if __name__ == "__main__":
    registry = build_local_registry(InMemoryStore())
    everything = [
        *registry._tools.values(),
        *as_list(make_shell_tool(ShellConfig(enabled=True))),
        *make_mode_tools(),
        *make_lsp_tools(SimpleNamespace(workspace=Path.cwd(), fs_cfg=None)),
        *make_subagent_tools(SimpleNamespace(), SpawnPolicy(enabled=True, enable_parallel=True)),
        *make_meta_tools(registry),
    ]
    tools = {t.name: t for t in everything}
    lines = [stub(tools[name]) for name in sorted(tools)]
    out = Path(__file__).with_name("tool_stubs.pyi")
    out.write_text(RESULT + TASK + "".join(lines))
    print(len(lines), "tools", out.stat().st_size, "bytes", file=sys.stderr)
