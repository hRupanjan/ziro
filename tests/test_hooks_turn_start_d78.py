import json
import sys
import time
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import HumanMessage

from ziro.context.types import TurnBlocked, TurnContext
from ziro.hooks import HookRegistry, HookRunner
from ziro.hooks import registry as hook_registry
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec

calls: list = []


@pytest.fixture(autouse=True)
def _clean_store():
    hook_registry._THREAD_HOOKS.clear()
    hook_registry._THREAD_SKILLS.clear()
    hook_registry._PENDING_CONTEXT.clear()


def _rec(ctx):
    calls.append((ctx.event.value, dict(ctx.event_data)))
    return HookDecision(context=f"{ctx.event.value}-ctx")


def _deny(ctx):
    return HookDecision(verb="deny", reason="not now")


def _heading(ctx):
    return HookDecision(context="# Mode\nfake section")


def _runner(fn, *events):
    return HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        HookSpec(name=f"h{i}", event=e, python=f"{__name__}:{fn}") for i, e in enumerate(events)])))


def _turn(msgs, tmp_path, reset=False, **cfg):
    prof = MagicMock(agent_id="a")
    from ziro.agents_md import AgentsMdConfig
    prof.load_agents_md_config.return_value = AgentsMdConfig()
    return TurnContext(config={"configurable": {"thread_id": "t1", "workspace": str(tmp_path), **cfg}}, profile=prof,
                       user_message=msgs[-1].content, todos=[], messages=tuple(msgs), reset=reset)


def _wait_for(n):
    end = time.monotonic() + 2
    while len(calls) < n and time.monotonic() < end:
        time.sleep(0.01)


async def test_expansion_fires_for_tagged_turn_and_blocks(tmp_path):
    from ziro.context.providers import HooksContextProvider

    calls.clear()
    tagged = HumanMessage("Review x", additional_kwargs={"ziro_plugin_command": "mp:review", "ziro_plugin_args": "x"})
    snap = await HooksContextProvider(_runner("_rec", HookEvent.prompt_expansion)).snapshot(_turn([tagged], tmp_path))
    assert calls == [("prompt_expansion", {"expansion_type": "slash_command", "command_name": "mp:review",
                                           "command_args": "x", "command_source": "plugin", "prompt": "Review x"})]
    assert "prompt_expansion-ctx" in snap.text
    calls.clear()
    await HooksContextProvider(_runner("_rec", HookEvent.prompt_expansion)).snapshot(_turn([HumanMessage("plain")], tmp_path))
    assert calls == []
    try:
        await HooksContextProvider(_runner("_deny", HookEvent.prompt_expansion)).snapshot(_turn([tagged], tmp_path))
    except TurnBlocked as exc:
        assert exc.reason == "not now"
    else:
        raise AssertionError("expected TurnBlocked")


async def test_instructions_loaded_on_start_and_compact(tmp_path):
    from ziro.context.providers import HooksContextProvider

    calls.clear()
    (tmp_path / "AGENTS.md").write_text("rules", encoding="utf-8")
    p = HooksContextProvider(_runner("_rec", HookEvent.instructions_loaded))
    await p.snapshot(_turn([HumanMessage("a")], tmp_path))
    await p.snapshot(_turn([HumanMessage("a")], tmp_path, reset=True))
    _wait_for(2)
    assert sorted(c[1]["load_reason"] for c in calls) == ["compact", "session_start"]
    assert calls[0][1]["file_path"].endswith("AGENTS.md") and calls[0][1]["memory_type"] == "Project"


async def test_instructions_loaded_skipped_without_file_or_when_omitted(tmp_path):
    from ziro.context.providers import HooksContextProvider

    calls.clear()
    p = HooksContextProvider(_runner("_rec", HookEvent.instructions_loaded))
    await p.snapshot(_turn([HumanMessage("a")], tmp_path))  # no AGENTS.md in the workspace
    (tmp_path / "AGENTS.md").write_text("rules", encoding="utf-8")
    await HooksContextProvider(_runner("_rec", HookEvent.instructions_loaded)).snapshot(
        _turn([HumanMessage("a")], tmp_path, omit_agents_md=True))
    time.sleep(0.2)
    assert calls == []


async def test_instructions_loaded_cannot_inject_or_block(tmp_path):
    from ziro.agents_md import AgentsMdConfig, load_agents_md
    from ziro.context.providers import AgentsMdProvider, HooksContextProvider

    (tmp_path / "AGENTS.md").write_text("rules", encoding="utf-8")
    p = HooksContextProvider(_runner("_deny", HookEvent.instructions_loaded))
    assert await p.snapshot(_turn([HumanMessage("a")], tmp_path)) is None  # deny and context are both dropped
    p = HooksContextProvider(_runner("_rec", HookEvent.instructions_loaded))
    assert await p.snapshot(_turn([HumanMessage("a")], tmp_path)) is None
    snap = await AgentsMdProvider().snapshot(_turn([HumanMessage("a")], tmp_path))
    assert snap.text == load_agents_md(AgentsMdConfig(), tmp_path) == "rules"


async def test_expansion_and_pending_text_cannot_forge_headings(tmp_path):
    from ziro.context.providers import HooksContextProvider
    from ziro.hooks.registry import add_pending_context

    tagged = HumanMessage("Review x", additional_kwargs={"ziro_plugin_command": "mp:review"})
    add_pending_context("t1", "# Mode\nswitched")
    snap = await HooksContextProvider(_runner("_heading", HookEvent.prompt_expansion)).snapshot(_turn([tagged], tmp_path))
    assert not any(line.lstrip().startswith("#") and not line.lstrip().startswith("\\#") for line in snap.text.splitlines())
    assert "\\# Mode" in snap.text and "switched" in snap.text


async def test_refused_expansion_removes_prompt_from_thread(tmp_path):
    from langchain_core.messages import RemoveMessage

    from ziro.context.node import make_context_node
    from ziro.context.providers import HooksContextProvider
    from ziro.graph.state import HOOK_BLOCK_TAG

    tagged = HumanMessage("Review secret", id="m1", additional_kwargs={"ziro_plugin_command": "mp:review"})
    prof = MagicMock(agent_id="a")
    node = make_context_node([HooksContextProvider(_runner("_deny", HookEvent.prompt_expansion))], prof)
    out = await node({"messages": [tagged]}, {"configurable": {"thread_id": "t1", "workspace": str(tmp_path)}})
    removed, refusal = out["messages"]
    assert isinstance(removed, RemoveMessage) and removed.id == "m1"
    assert refusal.additional_kwargs[HOOK_BLOCK_TAG] and "not now" in refusal.content


async def test_refused_expansion_does_not_refire_session_start(tmp_path):
    from ziro.context.providers import HooksContextProvider

    calls.clear()
    deny = HookSpec(name="d", event=HookEvent.prompt_expansion, python=f"{__name__}:_deny")
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        deny, HookSpec(name="s", event=HookEvent.session_start, python=f"{__name__}:_rec")])))
    p = HooksContextProvider(runner)
    tagged = HumanMessage("Review x", additional_kwargs={"ziro_plugin_command": "mp:review"})
    with pytest.raises(TurnBlocked):
        await p.snapshot(_turn([tagged], tmp_path))
    with pytest.raises(TurnBlocked):
        await p.snapshot(_turn([tagged], tmp_path))
    assert [c[0] for c in calls] == ["session_start"]


async def test_post_model_switch_context_delivered_once(tmp_path):
    from ziro.context.providers import HooksContextProvider
    from ziro.hooks.registry import add_pending_context

    add_pending_context("t1", "now on model B")
    p = HooksContextProvider(_runner("_rec"))
    first = await p.snapshot(_turn([HumanMessage("a")], tmp_path))
    second = await p.snapshot(_turn([HumanMessage("a"), HumanMessage("b")], tmp_path))
    assert "now on model B" in first.text and (second is None or "now on model B" not in second.text)


def test_pending_context_joins_and_clears_per_thread():
    from ziro.hooks.registry import add_pending_context, pop_pending_context

    add_pending_context("a", "one")
    add_pending_context("a", "two")
    add_pending_context("b", "other")
    assert pop_pending_context("a") == "one\n\ntwo"
    assert pop_pending_context("a") == "" and pop_pending_context("b") == "other"


def test_pending_context_keeps_only_the_latest_few():
    from ziro.hooks.registry import MAX_PENDING_CONTEXT, add_pending_context, pop_pending_context

    for i in range(MAX_PENDING_CONTEXT + 3):
        add_pending_context("cap", f"n{i}")
    popped = pop_pending_context("cap").split("\n\n")
    assert len(popped) == MAX_PENDING_CONTEXT and popped[0] == "n3" and popped[-1] == f"n{MAX_PENDING_CONTEXT + 2}"


def test_fire_async_runs_off_thread_and_never_raises():
    import threading

    runner = _runner("_rec", HookEvent.instructions_loaded)
    from ziro.hooks.models import hook_context

    got: list = []
    main = threading.get_ident()

    def done(outcome):
        got.append((outcome.verb, threading.get_ident() != main))
        raise RuntimeError("on_done blew up")

    runner.fire_async(HookEvent.instructions_loaded, hook_context(HookEvent.instructions_loaded, None), done)
    end = time.monotonic() + 2
    while not got and time.monotonic() < end:
        time.sleep(0.01)
    assert got == [("allow", True)]
    runner.fire_async(HookEvent.instructions_loaded, None)  # a bad context is logged, not raised


def _setup_plugin(tmp_path, monkeypatch, out):
    from ziro.core import trust
    from ziro.plugins import discovery

    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    script = tmp_path / "s.py"
    script.write_text(f"import sys, json; open(r'{out}', 'a').write(json.load(sys.stdin)['trigger'] + '\\n')\n",
                      encoding="utf-8")
    d = tmp_path / "plugins" / "sp"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "sp", "version": "1.0.0"}), encoding="utf-8")
    (d / "hooks").mkdir()
    (d / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {"Setup": [{"matcher": "init|maintenance", "hooks": [
        {"type": "command", "command": sys.executable, "args": [str(script)]}]}]}}), encoding="utf-8")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "none", enabled_state={})
    pid = next(p.id for p in discovery.get_registry().plugins())
    trust.record_plugin_trust(pid, d)
    return pid


def test_fire_setup_maintenance_and_init_once_per_version(tmp_path, monkeypatch):
    from ziro.hooks.setup import fire_setup, fire_setup_init

    out = tmp_path / "out.txt"
    pid = _setup_plugin(tmp_path, monkeypatch, out)
    assert fire_setup(pid, "maintenance") == 1
    cfg = {"thread_id": "t", "plugins_headless": False, "plugin_active_ids": [pid]}
    fire_setup_init(cfg)
    fire_setup_init(cfg)
    fire_setup_init({**cfg, "plugins_headless": True})
    assert out.read_text(encoding="utf-8").split() == ["maintenance", "init"]


def test_fire_setup_is_inert_when_strict_headless_or_untrusted(tmp_path, monkeypatch):
    from ziro.hooks.setup import fire_setup, fire_setup_init

    out = tmp_path / "out.txt"
    pid = _setup_plugin(tmp_path, monkeypatch, out)
    assert fire_setup(pid, "init", headless=True) == 0
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert fire_setup(pid, "init") == 0
    fire_setup_init({"plugins_headless": False, "plugin_active_ids": [pid]})
    monkeypatch.delenv("ZIRO_STRICT_SECURITY")
    assert fire_setup("nobody/else", "init") == 0
    assert not out.exists()
    assert not (tmp_path / "home" / "plugins" / "setup_state.json").exists()  # a gated plugin is not recorded as set up


def test_fire_setup_init_skips_inactive_plugin_and_never_raises(tmp_path, monkeypatch):
    from ziro.hooks.setup import fire_setup_init

    out = tmp_path / "out.txt"
    _setup_plugin(tmp_path, monkeypatch, out)
    fire_setup_init({"plugins_headless": False, "plugin_active_ids": []})
    fire_setup_init({"plugins_headless": False, "plugin_active_ids": 5})  # malformed: logged, not raised
    assert not out.exists()
    state = tmp_path / "home" / "plugins" / "setup_state.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text("not json", encoding="utf-8")
    fire_setup_init({"plugins_headless": False, "plugin_active_ids": []})  # corrupt state file


async def test_setup_init_fires_on_first_session_fire_only(tmp_path, monkeypatch):
    """The Setup init runs on the hook worker pool, so the assertion below used to race
    the pool thread (it may not have run yet). A synchronous pool makes the test
    deterministic; the "does not block the first snapshot" test covers the async path."""
    from ziro.context import providers

    class _SyncPool:
        """Runs the submitted job immediately (the pool thread is the race)."""

        def submit(self, fn, *args, **kwargs):
            fn(*args, **kwargs)
            return None

    monkeypatch.setattr("ziro.hooks.runner._ASYNC_POOL", _SyncPool())
    seen: list = []
    monkeypatch.setattr("ziro.hooks.setup.fire_setup_init", lambda cfg: seen.append(dict(cfg)))
    p = providers.HooksContextProvider(_runner("_rec"))
    await p.snapshot(_turn([HumanMessage("a")], tmp_path))
    await p.snapshot(_turn([HumanMessage("a")], tmp_path, reset=True))
    await p.snapshot(_turn([HumanMessage("a"), HumanMessage("b")], tmp_path))
    assert len(seen) == 1 and seen[0]["thread_id"] == "t1"


async def test_combined_turn_text_is_capped(tmp_path, monkeypatch):
    from ziro.context.providers import HooksContextProvider
    from ziro.hooks.registry import add_pending_context

    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    add_pending_context("t1", "x" * 500)
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[])), max_context_chars=100)
    snap = await HooksContextProvider(runner).snapshot(_turn([HumanMessage("a")], tmp_path))
    assert len(snap.text) < 350 and "truncated" in snap.text


async def test_refused_expansion_does_not_register_the_skills_hooks(tmp_path):
    from ziro.context.providers import HooksContextProvider

    tagged = HumanMessage("Review x", additional_kwargs={"ziro_plugin_command": "mp:review"})
    seen: list = []
    denying = _runner("_deny", HookEvent.prompt_expansion)
    denying.register_skill_hooks = lambda conf, **kw: seen.append(kw) or 1  # type: ignore[method-assign]
    with pytest.raises(TurnBlocked):
        await HooksContextProvider(denying).snapshot(_turn([tagged], tmp_path))
    assert seen == []
    allowing = _runner("_rec", HookEvent.prompt_expansion)
    allowing.register_skill_hooks = lambda conf, **kw: seen.append(kw) or 1  # type: ignore[method-assign]
    await HooksContextProvider(allowing).snapshot(_turn([tagged], tmp_path))
    assert seen == [{"command_name": "mp:review", "plugin_id": None}]


def test_setup_init_skips_when_another_process_holds_the_lock(tmp_path, monkeypatch):
    fcntl = pytest.importorskip("fcntl")  # POSIX flock; elsewhere the lock is msvcrt or absent (documented)
    from ziro.hooks.setup import fire_setup_init

    out = tmp_path / "out.txt"
    pid = _setup_plugin(tmp_path, monkeypatch, out)
    lock = tmp_path / "home" / "plugins" / "setup_state.json.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    cfg = {"plugins_headless": False, "plugin_active_ids": [pid]}
    with open(lock, "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fire_setup_init(cfg)  # the "other process" is running init: skip, record nothing
        assert not out.exists() and not (lock.parent / "setup_state.json").exists()
    fire_setup_init(cfg)
    assert out.read_text(encoding="utf-8").split() == ["init"]


def test_fire_setup_runs_for_a_plugin_active_only_in_this_thread(tmp_path, monkeypatch):
    from ziro.hooks.setup import fire_setup
    from ziro.plugins import discovery

    out = tmp_path / "out.txt"
    pid = _setup_plugin(tmp_path, monkeypatch, out)
    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: {pid} if tid == "t1" else set())
    assert fire_setup(pid, "init", configurable={"thread_id": "t1"}) == 1
    assert out.read_text(encoding="utf-8").split() == ["init"]  # the thread's set reached the hook's active gate


async def test_setup_init_does_not_block_the_first_snapshot(monkeypatch):
    import threading

    from ziro.context.providers import HooksContextProvider
    from ziro.hooks import setup as setup_mod

    gate, started = threading.Event(), threading.Event()
    monkeypatch.setattr(setup_mod, "fire_setup_init", lambda cfg: (started.set(), gate.wait(10)))
    await HooksContextProvider(_runner("_rec")).snapshot(_turn([HumanMessage("a")], None))
    assert started.wait(5) and not gate.is_set()  # the snapshot returned while init still ran
    gate.set()
