import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

from langchain_core.messages import AIMessage
from langchain_core.tools import tool

import ziro.graph.nodes as _nodes
from tests.lsp_support import _lsp_isolated_home, fake_spec, read_log  # noqa: F401


class _StubLsp:
    def __init__(self, block="LSP diagnostics:\nerror a.py:1:1 boom", fail=False, delay=0.0):
        self.block, self.fail, self.delay = block, fail, delay
        self.edited: list[Path] = []
        self.warmed: list[Path] = []

    def handles(self, path: str) -> bool:
        return True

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
    text = _call(node, "write_file", {"path": "a.py", "content": "x\n"}, _StubLsp(fail=True))
    assert text == f"[wrote 2 bytes to a.py]\n\n{_nodes._LSP_UNAVAILABLE}"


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
    assert _call(node, "write_file", {"path": "a.py", "content": "x\n"}, lsp) == f"[wrote 2 bytes to a.py]\n\n{nodes._LSP_UNAVAILABLE}"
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


async def test_child_config_carries_lsp_manager_only_when_its_own_tools_include_lsp(monkeypatch):
    from tests.test_subagents import _config, _FakeChildGraph, _policy, _fake_profile, _spawn_ctx
    from ziro.subagents import orchestrator

    monkeypatch.setattr(orchestrator, "get_subagent_profile", _fake_profile, raising=False)
    sentinel = object()

    async def run(allowed, manager=sentinel):
        fake = _FakeChildGraph()
        monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: fake)
        monkeypatch.setattr(orchestrator, "resolve_child_allowed", lambda *a, **k: allowed)
        config = _config(thread_id="parent")
        if manager is not None:
            config["configurable"]["lsp_manager"] = manager
        await orchestrator.run_subagent("researcher", "task", state={"subagent_runs": []}, config=config,
                                        spawn_ctx=_spawn_ctx(), policy=_policy())
        return fake.calls[0][1]["configurable"]

    assert (await run({"fs:read_file", "lsp:hover"}))["lsp_manager"] is sentinel
    assert "lsp_manager" not in await run({"fs:read_file", "fs_write:write_file"})  # no lsp:* tool: no plugin server
    assert "lsp_manager" not in await run({"lsp:hover"}, manager=None)


def _round(node, calls, lsp, **conf):
    ai = AIMessage(content="", tool_calls=[{"name": n, "args": a, "id": f"c{i}"} for i, (n, a) in enumerate(calls)])
    cfg = {"configurable": {"user_id": "u", "thread_id": "t", "lsp_manager": lsp, **conf}}
    return [m.content for m in asyncio.run(node({"messages": [ai], "active_tools": []}, cfg))["messages"]]


def _writes(n):
    return [("write_file", {"path": f"f{i}.py", "content": "x\n"}) for i in range(n)]


def test_one_lsp_budget_per_round_and_the_hint_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(_nodes, "_LSP_EDIT_DEADLINE_S", 0.3)
    node, lsp = _node(tmp_path, monkeypatch), _StubLsp(delay=30)
    t0 = time.monotonic()
    texts = _round(node, _writes(4), lsp)
    assert time.monotonic() - t0 < 1.2  # was 4 x the deadline
    assert len(lsp.edited) == 1  # the others skipped the seam once the budget was spent
    assert all(t.endswith(_nodes._LSP_UNAVAILABLE) and t.startswith("[wrote 2 bytes") for t in texts)


def test_the_circuit_breaker_skips_the_next_rounds_until_it_expires(tmp_path, monkeypatch):
    monkeypatch.setattr(_nodes, "_LSP_EDIT_DEADLINE_S", 0.2)
    node, lsp = _node(tmp_path, monkeypatch), _StubLsp(delay=30)
    _round(node, _writes(1), lsp)
    t0 = time.monotonic()
    for _ in range(10):
        assert _round(node, _writes(1), lsp)[0].endswith(_nodes._LSP_UNAVAILABLE)
    assert len(lsp.edited) == 1 and time.monotonic() - t0 < 2
    _nodes._LSP_BREAKERS[lsp].until = 0.0  # the backoff is over: the server is asked again
    lsp.delay = 0
    assert _round(node, _writes(1), lsp)[0].endswith("boom") and len(lsp.edited) == 2
    assert _nodes._LSP_BREAKERS[lsp].hits == 0


def test_a_file_no_server_owns_costs_nothing_and_gets_no_hint(tmp_path, monkeypatch):
    lsp = _StubLsp(delay=30)
    lsp.handles = lambda path: False  # type: ignore[method-assign]
    assert _round(_node(tmp_path, monkeypatch), _writes(1), lsp) == ["[wrote 2 bytes to f0.py]"]
    assert lsp.edited == [] and lsp.warmed == []


def test_the_block_is_capped_by_the_tool_message_budget(tmp_path, monkeypatch):
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.tools.registry import ToolRegistry

    big = "LSP diagnostics:\n" + "error a.py:1:1 " + "boom " * 2000
    _, writes = _tools(tmp_path, monkeypatch)
    lsp = _StubLsp(block=big)
    assert len(_round(_node(tmp_path, monkeypatch), _writes(1), lsp)[0]) > 5000  # no cap configured: whole
    reg = ToolRegistry()
    for t in writes:
        reg.register(t, "fs_write")
    capped = make_dynamic_tool_node(writes, [], reg, max_tool_message_tokens=200)
    text = _round(capped, _writes(1), lsp)[0]
    assert len(text) < 1200 and "truncated" in text


def _real_manager(tmp_path, monkeypatch, mode):
    from ziro.lsp import server as server_mod
    from ziro.lsp.manager import LspManager

    monkeypatch.setattr(server_mod, "verify_spec_at_spawn", lambda spec, *, headless=False, **_: None)
    manager = LspManager(workspace=tmp_path.resolve())
    manager.configure([fake_spec(tmp_path, mode=mode)])
    return manager


def test_real_manager_cold_server_holds_a_round_for_one_budget_only(tmp_path, monkeypatch):
    monkeypatch.setattr(_nodes, "_LSP_EDIT_DEADLINE_S", 1.0)
    node, manager = _node(tmp_path, monkeypatch), _real_manager(tmp_path, monkeypatch, "slow_initialize")  # 5 s init
    try:
        t0 = time.monotonic()
        texts = _round(node, _writes(4), manager)
        assert time.monotonic() - t0 < 2.5  # one budget, not 4 x
        assert all(t.endswith(_nodes._LSP_UNAVAILABLE) for t in texts)
        deadline = time.monotonic() + 10  # the prewarm the seam queued finishes the start
        while [s.state for s in manager.status()] != ["running"] and time.monotonic() < deadline:
            time.sleep(0.1)
        _nodes._LSP_BREAKERS[manager].until = 0.0
        text = _round(node, [("write_file", {"path": "e.py", "content": "x = FAKE_ERROR\n"})], manager)[0]
        assert "fake_error found" in text and "language server" in text  # node + real manager + fake server, joined
        assert [m["method"] for m in read_log(tmp_path) if m.get("method") == "textDocument/didOpen"] == [
            "textDocument/didOpen"]
    finally:
        manager.shutdown()


def test_real_manager_never_initializing_server_over_20_edits_costs_one_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(_nodes, "_LSP_EDIT_DEADLINE_S", 0.5)
    node, manager = _node(tmp_path, monkeypatch), _real_manager(tmp_path, monkeypatch, "hang_initialize")
    try:
        t0 = time.monotonic()
        for i in range(20):
            text = _round(node, [("write_file", {"path": f"f{i}.py", "content": "x\n"})], manager)[0]
            assert text.endswith(_nodes._LSP_UNAVAILABLE)
        assert time.monotonic() - t0 < 4  # 20 x 0.5 s without the breaker
    finally:
        manager.shutdown()


def test_real_manager_withheld_file_is_never_sent_to_the_server(tmp_path, monkeypatch):
    node, manager = _node(tmp_path, monkeypatch), _real_manager(tmp_path, monkeypatch, "")
    (tmp_path / ".gitignore").write_text("secret.py\n", encoding="utf-8")
    try:
        text = _round(node, [("write_file", {"path": "secret.py", "content": "KEY = 1\n"})], manager)[0]
        assert text.startswith("[wrote ") and "KEY" not in str(read_log(tmp_path))
    finally:
        manager.shutdown()


# ---- fix batch 8 (code review) ----

def test_a_successful_read_does_not_reset_the_circuit_breaker(tmp_path, monkeypatch):
    # a read only warms the server (it succeeds whether or not the server answers): it must not zero the hits,
    # or the documented doubling backoff never happens for an agent that reads between edits
    monkeypatch.setattr(_nodes, "_LSP_EDIT_DEADLINE_S", 0.2)
    node, lsp = _node(tmp_path, monkeypatch), _StubLsp(delay=30)
    (tmp_path / "a.py").write_text("x\n", encoding="utf-8")
    _round(node, _writes(1), lsp)
    breaker = _nodes._LSP_BREAKERS[lsp]
    assert breaker.hits == 1
    breaker.until = 0.0  # the backoff is over
    _call(node, "read_file", {"path": "a.py"}, lsp)
    assert breaker.hits == 1 and lsp.warmed
    breaker.until = 0.0
    assert _round(node, _writes(1), lsp)[0].endswith(_nodes._LSP_UNAVAILABLE)
    assert breaker.hits == 2 and breaker.until - time.monotonic() > 30.0  # doubled, not restarted at 30 s


def test_the_unavailable_line_is_the_one_the_manager_builds():
    from ziro.lsp.format import unavailable_hint

    assert _nodes._LSP_UNAVAILABLE == unavailable_hint("the language server did not answer in time")
