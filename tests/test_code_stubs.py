"""Tool signatures for scripts (F60 Task 3)."""
from __future__ import annotations

import ast
from typing import Annotated, Any, Literal

import pytest
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, InjectedToolCallId, StructuredTool, tool
from langgraph.prebuilt import InjectedState
from pydantic import BaseModel

from ziro.code.stubs import HEADER, argument_names, function_names, stub_for


class Edit(BaseModel):
    old: str


def _mcp(properties: dict[str, Any], required: list[str] | None = None, defs: dict[str, Any] | None = None) -> BaseTool:
    """An MCP tool: its schema is the server's own JSON, not a pydantic model."""

    async def call(**kwargs: Any) -> str:
        return ""

    schema = {"type": "object", "properties": properties, "required": required or [], "$defs": defs or {}}
    return StructuredTool(name="t", description="d", args_schema=schema, coroutine=call)


def _args(stub: str) -> dict[str, str]:
    """Argument name -> annotation, read by Python itself, so a stub that is not valid Python fails."""
    node = ast.parse(HEADER + stub).body[-1]
    assert isinstance(node, ast.AsyncFunctionDef) and not node.args.args
    return {a.arg: ast.unparse(a.annotation) for a in node.args.kwonlyargs if a.annotation is not None}


def test_required_optional_enum_list_and_nested_arguments() -> None:
    @tool
    def sample(
        path: str, mode: Literal["a", "b"], tags: list[str], edits: list[Edit], extra: dict[str, int],
        limit: int | None = None, ratio: float = 1.0, on: bool = False,
    ) -> str:
        """d"""
        return ""

    assert stub_for("sample", sample) == (
        "async def sample(*, path: str, mode: Literal['a', 'b'], tags: list[str], edits: list[dict[str, Any]], "
        "extra: dict[str, int], limit: int | None = ..., ratio: float = ..., on: bool = ...) -> ToolResult: ..."
    )


def test_a_tool_without_arguments() -> None:
    assert stub_for("t", _mcp({})) == "async def t() -> ToolResult: ..."


def test_injected_arguments_are_hidden() -> None:
    @tool
    def sample(
        q: str, state: Annotated[dict, InjectedState], tool_call_id: Annotated[str, InjectedToolCallId],
        config: RunnableConfig,
    ) -> str:
        """d"""
        return ""

    assert _args(stub_for("sample", sample)) == {"q": "str"}
    assert argument_names(sample) == {"q": "q"}


def test_an_mcp_argument_called_state_is_not_hidden() -> None:
    issues = _mcp({"state": {"type": "string"}, "config": {"type": "string"}})
    assert _args(stub_for("t", issues)) == {"state": "str", "config": "str"}


def test_name_that_is_not_an_identifier() -> None:
    names = function_names(["read_file", "mcp-x.get", "2fa", "class", "list", "ToolResult", "é", ""])
    assert names["read_file"] == "read_file"
    assert names["mcp-x.get"] == "mcp_x_get"
    assert names["2fa"] == "_2fa"
    assert names["class"] == "class_"
    assert names["list"] == "list_"  # the signatures use list[...] themselves
    assert names["ToolResult"] == "ToolResult_"
    for name in names.values():
        assert name.isidentifier() and name.isascii()
        _args(stub_for(name, _mcp({})))
    assert len(set(names.values())) == len(names)


def test_two_names_that_become_equal_get_a_stable_suffix() -> None:
    both = function_names(["a-b", "a.b"])
    assert both["a-b"] != both["a.b"] and all(v.startswith("a_b_") for v in both.values())
    assert function_names(["a.b", "a-b"]) == both
    # a name that needed no change keeps it, whatever is loaded beside it
    three = function_names(["a.b", "a_b", "a-b"])
    assert three == {**both, "a_b": "a_b"}
    # not even a name made to equal a suffixed one
    hostile = function_names(["a-b", "a.b", both["a-b"]])
    assert len(set(hostile.values())) == 3 and hostile[both["a-b"]] == both["a-b"]


def test_argument_named_like_a_keyword() -> None:
    mail = _mcp({"from": {"type": "string"}, "max-results": {"type": "integer"}, "to": {"type": "string"}}, ["from"])
    assert _args(stub_for("t", mail)) == {"from_": "str", "max_results": "int", "to": "str"}
    assert argument_names(mail) == {"from_": "from", "max_results": "max-results", "to": "to"}


@pytest.mark.parametrize("schema", [
    {}, True, {"type": "strange"}, {"type": ["string", "strange"]}, {"$ref": "#/$defs/missing"},
    {"$ref": "#/properties/x"}, {"enum": [{"a": 1}]}, {"enum": [1.5]}, {"type": {"a": 1}}, {"anyOf": [{}, {"type": "string"}]},
])
def test_unknown_schema_falls_back_to_any(schema: object) -> None:
    assert _args(stub_for("t", _mcp({"x": schema}))) == {"x": "Any"}


def test_a_schema_pydantic_cannot_write_still_gives_a_signature() -> None:
    class Odd:
        pass

    class Args(BaseModel):
        model_config = {"arbitrary_types_allowed": True}
        x: Odd

    odd = StructuredTool(name="t", description="d", args_schema=Args, func=lambda **_: "")
    assert stub_for("t", odd) == "async def t(**arguments: Any) -> ToolResult: ..."


@pytest.mark.parametrize(("schema", "want"), [
    ({"$ref": "#/$defs/Kind"}, "Literal['x']"),
    ({"allOf": [{"$ref": "#/$defs/Kind"}]}, "Literal['x']"),
    ({"const": 3}, "Literal[3]"),
    ({"type": ["string", "null"]}, "str | None"),
    ({"oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "integer"}}]}, "str | list[int]"),
    ({"enum": ["it's", "a\nb"]}, repr(["it's", "a\nb"]).join(["Literal", ""])),
])
def test_server_schemas(schema: dict[str, Any], want: str) -> None:
    made = _mcp({"x": schema}, defs={"Kind": {"type": "string", "enum": ["x"]}})
    assert _args(stub_for("t", made)) == {"x": want}


def test_order_is_stable() -> None:
    names = ["b", "a", "z-1", "z.1", "c"]
    assert list(function_names(names).items()) == list(function_names(reversed(names)).items())
    assert list(function_names(names)) == sorted(names)
    stub = stub_for("t", _mcp({"b": {"type": "string"}, "a": {"type": "string"}}))
    assert stub == stub_for("t", _mcp({"b": {"type": "string"}, "a": {"type": "string"}}))


def test_every_local_tool_gets_a_valid_signature() -> None:
    from langgraph.store.memory import InMemoryStore

    from ziro.tools.bootstrap import build_local_registry
    from ziro.tools.meta_tools import make_meta_tools

    registry = build_local_registry(InMemoryStore())
    tools = [*registry._tools.values(), *make_meta_tools(registry)]
    names = function_names(t.name for t in tools)
    for t in tools:
        assert not {"state", "tool_call_id", "config", "store", "runtime"} & set(_args(stub_for(names[t.name], t)))
