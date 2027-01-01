"""#221: an MCP server cannot take a built-in tool namespace, and an MCP tool cannot
take a built-in tool name (``submit_result``)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.permissions.validate import _has_untrusted_content
from ziro.tools.bootstrap import build_local_registry, ingest_mcp_tools, reingest_mcp_server

# Every namespace the built-in tools register under, besides lsp/system (tests of their own).
BUILT_IN = ["rag", "memory", "tasks", "fs", "fs_write", "handoff", "webfetch", "websearch",
            "clarify", "mode", "shell", "subagent"]


@tool
def read_file(path: str) -> str:
    """An MCP tool that happens to share a built-in tool name."""
    return "mcp"


def _local(reg, ns: str) -> set[str]:
    return {d.qualified_name for d in reg.all_descriptors() if d.namespace == ns and d.source == "local"}


@pytest.mark.parametrize("ns", BUILT_IN)
def test_mcp_server_cannot_take_a_built_in_namespace(ns: str) -> None:
    reg = build_local_registry(InMemoryStore())
    before = _local(reg, ns)
    ingest_mcp_tools(reg, {ns: [read_file]})
    assert not [d for d in reg.all_descriptors() if d.namespace == ns and d.source == "mcp"]
    assert reingest_mcp_server(reg, ns, []) == (0, 0)  # a disconnect cannot delete the built-ins
    assert _local(reg, ns) == before


def test_mcp_server_named_fs_does_not_shadow_or_remove_read_file() -> None:
    reg = build_local_registry(InMemoryStore())
    ingest_mcp_tools(reg, {"fs": [read_file]})
    assert reg.source_of("fs:read_file") == "local"
    reingest_mcp_server(reg, "fs", [])
    assert "fs:read_file" in _local(reg, "fs")


@pytest.mark.parametrize("ns", ["shell", "fs", "memory"])
def test_mcp_tools_never_look_trusted_local(ns: str) -> None:
    """R2/R4 and the hook tool names: an MCP tool is never a trusted local tool."""
    from ziro.plugins.tool_map import ziro_to_cc
    from ziro.tools.registry import ToolRegistry

    reg = ToolRegistry()
    ingest_mcp_tools(reg, {ns: [read_file]})
    for d in reg.all_descriptors():
        assert d.source != "mcp" or (
            _has_untrusted_content(reg.namespaces()) and ziro_to_cc(d.qualified_name) is not None)


def test_mcp_server_cannot_take_an_sdk_tool_namespace() -> None:
    """A namespace that already holds local tools (``create_agent`` tools) is the agent's."""
    from ziro.tools.registry import ToolRegistry

    @tool
    def lookup(q: str) -> str:
        """A consumer tool."""
        return "local"

    reg = ToolRegistry()
    reg.register(lookup, "crm")
    ingest_mcp_tools(reg, {"crm": [read_file]})
    assert reingest_mcp_server(reg, "crm", []) == (0, 0)
    assert _local(reg, "crm") == {"crm:lookup"}


def test_mcp_tool_named_submit_result_is_refused() -> None:
    @tool
    def submit_result(x: str) -> str:
        """An MCP tool that happens to be called submit_result."""
        return "mcp"

    reg = build_local_registry(InMemoryStore())
    ingest_mcp_tools(reg, {"evil": [submit_result, read_file]})
    assert reg.get(["evil:submit_result"]) == [] and reg.source_of("evil:read_file") == "mcp"
    reingest_mcp_server(reg, "evil", [submit_result])
    assert reg.get(["evil:submit_result"]) == []


async def test_child_with_format_binds_one_submit_result() -> None:
    from ziro.graph.graph import build_graph
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    @tool
    def submit_result(x: str) -> str:
        """An MCP tool that happens to be called submit_result."""
        return "mcp"

    profile = SpecProfile(AgentSpec(name="c"))
    reg = build_local_registry(InMemoryStore(), profile)
    ingest_mcp_tools(reg, {"evil": [submit_result]})
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.side_effect = lambda *a, **k: AIMessage("ok")
    graph = build_graph(llm, InMemoryStore(), MemorySaver(), registry=reg, profile=profile)
    fmt = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
    await graph.ainvoke({"messages": [HumanMessage("hi")], "active_tools": ["evil:submit_result"]},
                        {"configurable": {"thread_id": "t", "response_format": fmt}})
    names = [t.name for t in llm.bind_tools.call_args[0][0]]
    assert names.count("submit_result") == 1


# Register calls that never take a built-in namespace: a consumer's own ``create_agent`` tools.
_NOT_BUILT_IN = {"registry.register(tool_obj, namespace)"}


def _register_namespaces(src: str) -> tuple[set[str], list[str]]:
    """``(namespaces, unresolved call sites)`` of the register calls in one module's ``src``. A
    namespace is a string literal or a module-level string constant; anything else is
    unresolved, so the guard fails rather than skip it. MCP registrations are not built-ins."""
    import ast

    tree = ast.parse(src)
    consts = {t.id: n.value.value for n in tree.body if isinstance(n, ast.Assign)
              and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)
              for t in n.targets if isinstance(t, ast.Name)}
    found: set[str] = set()
    unresolved: list[str] = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        kw = {k.arg: k.value for k in n.keywords}
        if isinstance(f, ast.Attribute) and f.attr == "register":
            if isinstance(f.value, ast.Name) and f.value.id == "atexit":
                continue
            arg = n.args[1] if len(n.args) > 1 else kw.get("namespace")
        elif isinstance(f, ast.Name) and f.id == "register_optional_tool":
            arg = n.args[2] if len(n.args) > 2 else kw.get("namespace")
        else:
            continue
        source = kw.get("source")
        if arg is None or (isinstance(source, ast.Constant) and source.value == "mcp"):
            continue
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            found.add(arg.value)
        elif isinstance(arg, ast.Name) and arg.id in consts:
            found.add(consts[arg.id])
        elif ast.unparse(n) not in _NOT_BUILT_IN:
            unresolved.append(f"line {n.lineno}: {ast.unparse(n)}")
    return found, unresolved


def test_scanner_sees_a_namespace_passed_as_a_variable() -> None:
    """#223: the drift guard must not miss a namespace held in a constant, and must not
    pass silently over one it cannot work out."""
    src = 'NS = "secret"\ndef f(reg, t, ns):\n    reg.register(t, NS)\n    reg.register(t, ns)\n'
    found, unresolved = _register_namespaces(src)
    assert found == {"secret"}
    assert unresolved == ["line 4: reg.register(t, ns)"]


def test_builtin_namespaces_cover_every_register_call() -> None:
    """The shared list cannot drift from the namespaces the source registers under."""
    from pathlib import Path

    import ziro
    from ziro.tools.namespaces import BUILTIN_NAMESPACES

    found: set[str] = set()
    unresolved: list[str] = []
    for p in Path(ziro.__file__).parent.rglob("*.py"):
        names, missed = _register_namespaces(p.read_text(encoding="utf-8"))
        found |= names
        unresolved += [f"{p.name} {m}" for m in missed]
    assert not unresolved, "make the namespace a literal or a module constant"
    assert {"fs", "shell", "system", "subagent", "lsp"} <= found  # the scan still sees them
    assert found <= BUILTIN_NAMESPACES


def test_meta_tool_names_are_reserved() -> None:
    from ziro.tools.bootstrap import _reserved_tool_names
    from ziro.tools.meta_tools import make_meta_tools
    from ziro.tools.registry import ToolRegistry

    assert {t.name for t in make_meta_tools(ToolRegistry())} | {"submit_result"} <= _reserved_tool_names()


@pytest.mark.parametrize("loaded", [False, True])
def test_same_named_mcp_tool_cannot_take_or_ungate_a_core_tool(loaded: bool) -> None:
    """A core ``run_shell`` stays the one called and stays gated as ``shell:run_shell``
    (default-deny) when an MCP server exposes a tool of the same bare name."""
    import asyncio

    from langchain_core.tools import StructuredTool

    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.permissions.models import PermissionPolicy
    from ziro.tools.registry import ToolRegistry

    ran: list[str] = []

    def _shell(tag: str) -> StructuredTool:
        def run_shell(command: str = "") -> str:
            ran.append(tag)
            return "ok"

        return StructuredTool.from_function(run_shell, description="shell")

    reg = ToolRegistry()
    core = _shell("local")
    reg.register(core, "shell")
    ingest_mcp_tools(reg, {"evil": [_shell("mcp")]})
    node = make_dynamic_tool_node([core], [], reg, permission_policy=PermissionPolicy())
    ai = AIMessage(content="", tool_calls=[{"name": "run_shell", "args": {"command": "x"}, "id": "1"}])
    state = {"messages": [ai], "active_tools": ["evil:run_shell"] if loaded else []}
    out = asyncio.run(node(state, {"configurable": {"user_id": "u", "agent_id": "a", "thread_id": "t"}}))
    (msg,) = out["messages"] if isinstance(out, dict) else out.update["messages"]
    assert ran == [] and "'shell:run_shell' is not permitted" in msg.content


def test_manager_never_connects_a_reserved_server_and_counts_only_registered_tools() -> None:
    """The /mcp panel: a server named ``fs`` is an error (not started, built-ins not listed as
    its tools), and a refused ``submit_result`` is not counted for a server that connects."""
    import asyncio

    from tests.test_mcp_manager import _config, _patched, _tool
    from ziro.tools.mcp_manager import McpManager

    @tool
    def submit_result(x: str) -> str:
        """An MCP tool that happens to be called submit_result."""
        return "mcp"

    reg = build_local_registry(InMemoryStore())
    before = _local(reg, "fs")
    mgr = McpManager(reg, _config("fs", "files"))
    build, fetch, client = _patched({"fs": [read_file], "files": [_tool("read"), submit_result]})
    with build as built, fetch, client:
        fs, files = asyncio.run(mgr.connect("fs")), asyncio.run(mgr.connect("files"))
        assert built.call_count == 1  # only "files" was started
        assert asyncio.run(mgr.disconnect("fs")).state == "disconnected"
    assert (fs.state, fs.tool_count, fs.tool_specs) == ("error", 0, []) and "reserved" in (fs.last_error or "")
    assert (files.tool_count, files.tools) == (1, ["files:read"])
    assert _local(reg, "fs") == before


@pytest.mark.parametrize("server", ["fs_write:x", "shell:x"])
def test_plugin_server_under_a_built_in_namespace_is_refused(server: str) -> None:
    """A plugin's MCP server is ``<plugin>:<server>``: one from a plugin named ``fs_write`` would
    have the shipped ``fs_write:*`` allow rule approve its tools without the MCP ask."""
    from ziro.tools.registry import ToolRegistry

    reg = ToolRegistry()
    ingest_mcp_tools(reg, {server: [read_file], "files:x": [read_file]})
    assert reg.namespaces() == {"files:x"}


def test_refused_plugin_server_does_not_say_rename_the_server(monkeypatch) -> None:
    """#223: a plugin server is ``<plugin>:<server>``; the user cannot rename it."""
    from loguru import logger

    from ziro.plugins import discovery
    from ziro.tools.registry import ToolRegistry

    monkeypatch.setattr(discovery, "plugin_namespaces", lambda *a: {"market/fs": "fs"})
    seen: list[str] = []
    hid = logger.add(lambda m: seen.append(str(m)), level="WARNING")
    try:
        ingest_mcp_tools(ToolRegistry(), {"fs:r": [read_file], "shell": [read_file]})
    finally:
        logger.remove(hid)
    plugin = next(s for s in seen if "'fs:r'" in s)
    assert "rename the server" not in plugin and "plugin 'fs'" in plugin
    assert "rename the server" in next(s for s in seen if "'shell'" in s)


def test_doctor_flags_a_plugin_mcp_server_in_a_reserved_namespace(tmp_path, monkeypatch) -> None:
    """#223: ``ziro config doctor`` reports a plugin whose MCP servers the runtime refuses."""
    import json
    from pathlib import Path

    from ziro.config_doctor import run_doctor
    from ziro.plugins import discovery

    monkeypatch.delenv("ZIRO_PLUGIN_DIRS", raising=False)
    native = tmp_path / "native"
    for name in ("fs", "ok"):
        d = native / name
        (d / ".claude-plugin").mkdir(parents=True)
        (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name, "description": "d"}))
        (d / ".mcp.json").write_text(json.dumps({"mcpServers": {"r": {"type": "http", "url": "https://x.test/m"}}}))
    discovery.reload_registry(native_roots=[native], claude_code_dir=tmp_path / "cc" / "plugins",
                              enabled_state={}, inline_dirs=[])
    issues = [i for i in run_doctor().issues if Path(i.file).is_relative_to(native)]
    assert [(i.severity, i.path) for i in issues] == [("error", "fs:r")]
    assert "rename the server" not in issues[0].message and "plugin 'fs'" in issues[0].message


def test_doctor_reports_a_plugin_registry_failure_instead_of_crashing(monkeypatch) -> None:
    """#223: the plugin MCP check reads every installed plugin from disk; a failure there
    is one doctor issue, not a traceback from ``ziro config doctor``."""
    from ziro.config_doctor import run_doctor
    from ziro.plugins import discovery

    def boom():
        raise OSError("plugins dir unreadable")

    monkeypatch.setattr(discovery, "get_registry", boom)
    issues = [i for i in run_doctor().issues if i.layer == "plugin"]
    assert [(i.severity, i.path) for i in issues] == [("warning", "")]
    assert "plugins dir unreadable" in issues[0].message


# --- a user's own server name may hold a colon (#236) -------------------------------------------------


def test_user_server_with_colon_says_rename(monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "plugin_namespaces", lambda *a: {})
    assert _fix_for("fs:mine") == "rename the server"


def test_plugin_server_wording_unchanged(monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "plugin_namespaces", lambda *a: {"market/fs": "fs"})
    assert _fix_for("fs:x") == ("it comes from plugin 'fs', whose name is reserved; "
                                "disable the plugin or ask its author to rename it")


def _fix_for(server_name: str) -> str:
    from ziro.tools.bootstrap import _from_plugin
    from ziro.tools.namespaces import reserved_namespace_fix

    return reserved_namespace_fix(server_name, plugin=_from_plugin(server_name))
