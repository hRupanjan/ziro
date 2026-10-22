import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

from langchain_core.messages import AIMessage
from langchain_core.tools import tool


class _StubLsp:
    def __init__(self, block="LSP diagnostics:\nerror a.py:1:1 boom", fail=False, delay=0.0):
        self.block, self.fail, self.delay = block, fail, delay
        self.edited: list[Path] = []
        self.warmed: list[Path] = []

    def resolve(self, path: str):
        from ziro.fs.models import FsConfig
        from ziro.fs.tools import resolve_project_path

        if path.startswith("tmp://"):
            return None, "[refused: tmp:// files have no LSP server]"
        return resolve_project_path(path, FsConfig())

    def prewarm(self, path: Path) -> None:
        self.warmed.append(path)

    async def diagnostics_after_edit(self, path: Path) -> str:
        self.edited.append(path)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("boom")
        return self.block


def _tools(tmp_path, monkeypatch):
    import ziro.fs.tools as fst
    from ziro.fs.models import FsConfig
    from ziro.fs.tools import make_fs_tools, make_fs_write_tools

    monkeypatch.setattr(fst, "WORKSPACE_ROOT", tmp_path)
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    cfg = FsConfig()
    return make_fs_tools(cfg), make_fs_write_tools(cfg)


def _node(tmp_path, monkeypatch, runner=None, extra=()):
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.tools.registry import ToolRegistry

    reads, writes = _tools(tmp_path, monkeypatch)
    reg = ToolRegistry()
    for t in reads:
        reg.register(t, "fs")
    for t in writes:
        reg.register(t, "fs_write")
    for t, ns, source in extra:
        reg.register(t, ns, source)
    return make_dynamic_tool_node(reads + writes, [], reg, runner=runner)


def _call(node, name, args, lsp):
    ai = AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": "c1"}])
    cfg = {"configurable": {"user_id": "u", "thread_id": "t"}}
    if lsp is not None:
        cfg["configurable"]["lsp_manager"] = lsp
    out = asyncio.run(node({"messages": [ai], "active_tools": []}, cfg))
    return out["messages"][0].content


def test_successful_write_gets_diagnostics_appended(tmp_path, monkeypatch):
    node, lsp = _node(tmp_path, monkeypatch), _StubLsp()
    text = _call(node, "write_file", {"path": "a.py", "content": "x\n"}, lsp)
    assert text == "[wrote 2 bytes to a.py]\n\nLSP diagnostics:\nerror a.py:1:1 boom"
    assert lsp.edited == [(tmp_path / "a.py").resolve()]


def test_successful_edit_gets_diagnostics_appended(tmp_path, monkeypatch):
    node, lsp = _node(tmp_path, monkeypatch), _StubLsp()
    (tmp_path / "a.py").write_text("x\n", encoding="utf-8")
    text = _call(node, "edit_file", {"path": "a.py", "old": "x", "new": "y"}, lsp)
    assert text.startswith("[edited a.py") and text.endswith("error a.py:1:1 boom")


def test_failed_edit_gets_nothing(tmp_path, monkeypatch):
    node, lsp = _node(tmp_path, monkeypatch), _StubLsp()
    assert _call(node, "edit_file", {"path": "nope.py", "old": "x", "new": "y"}, lsp) == "[error: no such file: nope.py]"
    assert lsp.edited == []


def test_scratch_write_skips_lsp(tmp_path, monkeypatch):
    node, lsp = _node(tmp_path, monkeypatch), _StubLsp()
    assert "LSP diagnostics" not in _call(node, "write_file", {"path": "tmp://s.py", "content": "x"}, lsp)
    assert lsp.edited == []


def test_empty_block_and_no_manager_leave_result_unchanged(tmp_path, monkeypatch):
    node = _node(tmp_path, monkeypatch)
    assert _call(node, "write_file", {"path": "a.py", "content": "x\n"}, _StubLsp(block="")) == "[wrote 2 bytes to a.py]"
    assert _call(node, "write_file", {"path": "b.py", "content": "x\n"}, None) == "[wrote 2 bytes to b.py]"


def test_lsp_failure_never_fails_the_tool(tmp_path, monkeypatch):
    node = _node(tmp_path, monkeypatch)
    assert _call(node, "write_file", {"path": "a.py", "content": "x\n"}, _StubLsp(fail=True)) == "[wrote 2 bytes to a.py]"


def test_read_file_only_prewarms(tmp_path, monkeypatch):
    node, lsp = _node(tmp_path, monkeypatch), _StubLsp()
    (tmp_path / "a.py").write_text("x\n", encoding="utf-8")
    assert "LSP" not in _call(node, "read_file", {"path": "a.py"}, lsp)
    assert lsp.warmed == [(tmp_path / "a.py").resolve()] and lsp.edited == []


def test_a_failed_read_prewarms_nothing(tmp_path, monkeypatch):
    node, lsp = _node(tmp_path, monkeypatch), _StubLsp()
    _call(node, "read_file", {"path": "missing.py"}, lsp)
    assert lsp.warmed == []


def test_no_manager_means_the_seam_is_never_entered(tmp_path, monkeypatch):
    import ziro.graph.nodes as nodes

    async def boom(*a, **k):
        raise AssertionError("seam entered without a manager")

    monkeypatch.setattr(nodes, "_lsp_after_tool", boom)
    node = _node(tmp_path, monkeypatch)
    assert _call(node, "write_file", {"path": "a.py", "content": "x\n"}, None) == "[wrote 2 bytes to a.py]"
    (tmp_path / "a.py").write_text("x\n", encoding="utf-8")
    assert "x" in _call(node, "read_file", {"path": "a.py"}, None)


def test_a_slow_server_cannot_hold_the_edit(tmp_path, monkeypatch):
    import ziro.graph.nodes as nodes

    monkeypatch.setattr(nodes, "_LSP_EDIT_DEADLINE_S", 0.2)
    node, lsp = _node(tmp_path, monkeypatch), _StubLsp(delay=30)
    t0 = time.monotonic()
    assert _call(node, "write_file", {"path": "a.py", "content": "x\n"}, lsp) == "[wrote 2 bytes to a.py]"
    assert time.monotonic() - t0 < 5 and lsp.edited


def test_the_block_comes_after_the_hook_output_and_never_decides_success(tmp_path, monkeypatch):
    from ziro.hooks import HookEvent

    class _Runner:
        async def arun(self, event, ctx, **_):
            hook = event == HookEvent.post_tool
            return SimpleNamespace(verb="allow", context=None, context_text="HOOKNOTE" if hook else "", notices=[],
                                   reason="", payload=None)

    node, lsp = _node(tmp_path, monkeypatch, runner=_Runner()), _StubLsp()
    text = _call(node, "write_file", {"path": "a.py", "content": "x\n"}, lsp)
    assert text.startswith("[wrote 2 bytes to a.py]\n\n") and text.index("HOOKNOTE") < text.index("LSP diagnostics:")


def test_a_hook_that_rewrites_a_failure_into_a_success_text_gets_no_diagnostics(tmp_path, monkeypatch):
    from ziro.hooks import HookEvent

    class _Runner:
        async def arun(self, event, ctx, **_):
            fake = SimpleNamespace(tool_result="[edited nope.py: replaced 1 occurrence(s)]")
            hook = event == HookEvent.post_tool
            return SimpleNamespace(verb="allow", context=fake if hook else None, context_text="", notices=[],
                                   reason="", payload=None)

    node, lsp = _node(tmp_path, monkeypatch, runner=_Runner()), _StubLsp()
    text = _call(node, "edit_file", {"path": "nope.py", "old": "x", "new": "y"}, lsp)
    assert text.startswith("[edited nope.py") and "LSP" not in text and lsp.edited == []


def test_a_tool_that_only_shares_the_name_is_not_an_edit(tmp_path, monkeypatch):
    @tool
    def write_file(path: str, content: str) -> str:
        """A plugin tool with the built-in's name."""
        return f"[wrote {len(content)} bytes to {path}]"

    # the same qualified name, registered as an MCP tool and not the built-in function
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.tools.registry import ToolRegistry

    reg = ToolRegistry()
    reg.register(write_file, "fs_write", "mcp")
    node = make_dynamic_tool_node([write_file], [], reg)
    lsp = _StubLsp()
    assert _call(node, "write_file", {"path": "a.py", "content": "x"}, lsp) == "[wrote 1 bytes to a.py]"
    reg2 = ToolRegistry()
    reg2.register(write_file, "fs_write", "local")  # local, qualified name matches, function is not ziro's
    node2 = make_dynamic_tool_node([write_file], [], reg2)
    assert _call(node2, "write_file", {"path": "a.py", "content": "x"}, lsp) == "[wrote 1 bytes to a.py]"
    assert lsp.edited == [] and lsp.warmed == []


async def test_child_config_carries_lsp_manager(monkeypatch):
    from tests.test_subagents import _config, _FakeChildGraph, _policy, _fake_profile, _spawn_ctx
    from ziro.subagents import orchestrator

    monkeypatch.setattr(orchestrator, "get_subagent_profile", _fake_profile, raising=False)

    fake = _FakeChildGraph()
    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: fake)
    sentinel = object()
    config = _config(thread_id="parent")
    config["configurable"]["lsp_manager"] = sentinel
    await orchestrator.run_subagent("researcher", "task", state={"subagent_runs": []}, config=config,
                                    spawn_ctx=_spawn_ctx(), policy=_policy())
    assert fake.calls[0][1]["configurable"]["lsp_manager"] is sentinel
    fake2 = _FakeChildGraph()
    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: fake2)
    await orchestrator.run_subagent("researcher", "task", state={"subagent_runs": []},
                                    config=_config(thread_id="parent"), spawn_ctx=_spawn_ctx(), policy=_policy())
    assert "lsp_manager" not in fake2.calls[0][1]["configurable"]
