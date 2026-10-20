import json
import sys
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import StructuredTool

from ziro.hooks import HookRegistry, HookRunner
from ziro.hooks import registry as hook_registry
from ziro.hooks.models import HookEvent, HooksConfig, hook_context
from ziro.hooks.registry import thread_hooks


@pytest.fixture(autouse=True)
def _clean_store():
    hook_registry._THREAD_HOOKS.clear()
    hook_registry._THREAD_SKILLS.clear()


def _skill_plugin(root, script, event="UserPromptSubmit"):
    d = root / "sk"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "sk"}', encoding="utf-8")
    (d / "skills" / "lint").mkdir(parents=True)
    fm = {event: [{"hooks": [{"type": "command", "command": sys.executable, "args": [str(script)],
                              "once": True}]}]}
    (d / "skills" / "lint" / "SKILL.md").write_text(
        "---\nname: lint\ndescription: d\nhooks: " + json.dumps(fm) + "\n---\nbody\n", encoding="utf-8")
    return d


def _setup(tmp_path, monkeypatch, trusted=True, event="UserPromptSubmit", **runner_kw):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    from ziro.core import trust
    from ziro.plugins import discovery
    script = tmp_path / "h.py"
    script.write_text("print('skill context')\n", encoding="utf-8")
    d = _skill_plugin(tmp_path / "plugins", script, event)
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "none", enabled_state={})
    pid = next(p.id for p in discovery.get_registry().plugins())
    if trusted:
        trust.record_plugin_trust(pid, d)
    runner = HookRunner(HookRegistry.from_config(HooksConfig()), **{"top_level": True, **runner_kw})
    cfg = {"thread_id": "ts1", "plugin_active_ids": [pid]}
    return runner, cfg


def test_first_load_registers_once_hook(tmp_path, monkeypatch):
    runner, cfg = _setup(tmp_path, monkeypatch)
    assert runner.register_skill_hooks(cfg, skill_id="lint") == 1
    assert runner.register_skill_hooks(cfg, skill_id="lint") == 0
    out = runner.run(HookEvent.pre_turn, hook_context(HookEvent.pre_turn, {"configurable": cfg}))
    assert out.context_text == "skill context" and thread_hooks("ts1") == []


def test_hash_command_tag_registers(tmp_path, monkeypatch):
    runner, cfg = _setup(tmp_path, monkeypatch)
    assert runner.register_skill_hooks(cfg, command_name="sk:lint") == 1


def test_skill_hooks_inert_when_untrusted(tmp_path, monkeypatch):
    runner, cfg = _setup(tmp_path, monkeypatch, trusted=False)
    assert runner.register_skill_hooks(cfg, skill_id="lint") == 0
    assert thread_hooks("ts1") == []


def test_skill_hooks_inert_under_strict_and_headless(tmp_path, monkeypatch):
    runner, cfg = _setup(tmp_path, monkeypatch)
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert runner.register_skill_hooks(cfg, skill_id="lint") == 0
    monkeypatch.delenv("ZIRO_STRICT_SECURITY")
    headless = HookRunner(HookRegistry.from_config(HooksConfig()), top_level=True, headless=True)
    assert headless.register_skill_hooks(cfg, skill_id="lint") == 0
    assert thread_hooks("ts1") == []


def test_child_runner_never_registers(tmp_path, monkeypatch):
    _, cfg = _setup(tmp_path, monkeypatch)
    child = HookRunner(HookRegistry.from_config(HooksConfig()), top_level=False)
    assert child.register_skill_hooks(cfg, skill_id="lint") == 0


def test_inactive_plugin_registers_nothing(tmp_path, monkeypatch):
    runner, cfg = _setup(tmp_path, monkeypatch)
    assert runner.register_skill_hooks({**cfg, "plugin_active_ids": []}, skill_id="lint") == 0


def test_unknown_skill_and_missing_thread_register_nothing(tmp_path, monkeypatch):
    runner, cfg = _setup(tmp_path, monkeypatch)
    assert runner.register_skill_hooks(cfg, skill_id="nope") == 0
    assert runner.register_skill_hooks(cfg) == 0
    assert runner.register_skill_hooks({"plugin_active_ids": cfg["plugin_active_ids"]}, skill_id="lint") == 0


def test_no_leakage_across_threads(tmp_path, monkeypatch):
    runner, cfg = _setup(tmp_path, monkeypatch)
    assert runner.register_skill_hooks(cfg, skill_id="lint") == 1
    other = {**cfg, "thread_id": "ts2"}
    assert thread_hooks("ts2") == []
    out = runner.run(HookEvent.pre_turn, hook_context(HookEvent.pre_turn, {"configurable": other}))
    assert out.context_text == "" and len(thread_hooks("ts1")) == 1
    assert runner.register_skill_hooks(other, skill_id="lint") == 1  # a second thread registers its own copy


def test_registered_hook_run_goes_through_runner_rules(tmp_path, monkeypatch):
    """A skill's Stop hook is not honored on pre_turn, and a headless runner never runs a registered hook."""
    runner, cfg = _setup(tmp_path, monkeypatch, event="Stop")
    assert runner.register_skill_hooks(cfg, skill_id="lint") == 1
    pre = runner.run(HookEvent.pre_turn, hook_context(HookEvent.pre_turn, {"configurable": cfg}))
    assert pre.context_text == ""
    headless = HookRunner(HookRegistry.from_config(HooksConfig()), top_level=True, headless=True)
    ended = headless.run(HookEvent.post_turn, hook_context(HookEvent.post_turn, {"configurable": cfg}))
    assert ended.context_text == "" and len(thread_hooks("ts1")) == 1


async def test_tool_node_registers_after_load_skill_ref(tmp_path, monkeypatch):
    from ziro.graph.nodes import make_dynamic_tool_node

    runner, cfg = _setup(tmp_path, monkeypatch)
    seen = []
    runner.register_skill_hooks = lambda conf, **kw: seen.append((dict(conf), kw)) or 1  # type: ignore[method-assign]
    ok = StructuredTool.from_function(lambda skill_name="", filename="": "ref text", name="load_skill_ref", description="d")
    reg = MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: "rag:load_skill_ref", source_of=lambda q: "local")
    node = make_dynamic_tool_node([ok], [], reg, runner=runner)
    state = {"messages": [AIMessage("", tool_calls=[{"name": "load_skill_ref", "args": {"skill_name": "lint", "filename": "a.md"},
                                                     "id": "1"}])], "active_tools": []}
    await node(state, {"configurable": cfg})
    assert seen == [(cfg, {"skill_id": "lint"})]


async def test_tool_node_skips_registration_when_the_call_raises(tmp_path, monkeypatch):
    from ziro.graph.nodes import make_dynamic_tool_node

    runner, cfg = _setup(tmp_path, monkeypatch)
    seen = []
    runner.register_skill_hooks = lambda conf, **kw: seen.append(kw) or 1  # type: ignore[method-assign]

    def boom(skill_name: str = "", filename: str = "") -> str:
        raise RuntimeError("kaput")

    bad = StructuredTool.from_function(boom, name="load_skill_ref", description="d")
    reg = MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: "rag:load_skill_ref", source_of=lambda q: "local")
    node = make_dynamic_tool_node([bad], [], reg, runner=runner)
    state = {"messages": [AIMessage("", tool_calls=[{"name": "load_skill_ref", "args": {"skill_name": "lint"}, "id": "1"}])],
             "active_tools": []}
    await node(state, {"configurable": cfg})
    assert seen == []


def _turn(cfg, msgs):
    from ziro.context.types import TurnContext

    return TurnContext(config={"configurable": cfg}, profile=MagicMock(agent_id="a"), user_message="hi",
                       todos=[], messages=tuple(msgs))


async def test_provider_registers_from_hash_tag_before_pre_turn(tmp_path, monkeypatch):
    from ziro.context.providers import HooksContextProvider

    runner, cfg = _setup(tmp_path, monkeypatch)
    tagged = HumanMessage("run it", additional_kwargs={"ziro_plugin_command": "sk:lint"})
    snap = await HooksContextProvider(runner).snapshot(_turn(cfg, [tagged]))
    assert snap is not None and "skill context" in snap.text
    assert thread_hooks("ts1") == []  # once: removed after its first success


async def test_provider_ignores_stale_tag_and_untagged_turn(tmp_path, monkeypatch):
    from ziro.context.providers import HooksContextProvider

    runner, cfg = _setup(tmp_path, monkeypatch)
    old = HumanMessage("run it", additional_kwargs={"ziro_plugin_command": "sk:lint"})
    msgs = [old, AIMessage("done"), HumanMessage("plain follow up")]
    assert await HooksContextProvider(runner).snapshot(_turn(cfg, msgs)) is None
    assert thread_hooks("ts1") == []


async def test_provider_never_registers_when_untrusted(tmp_path, monkeypatch):
    from ziro.context.providers import HooksContextProvider

    runner, cfg = _setup(tmp_path, monkeypatch, trusted=False)
    tagged = HumanMessage("run it", additional_kwargs={"ziro_plugin_command": "sk:lint"})
    assert await HooksContextProvider(runner).snapshot(_turn(cfg, [tagged])) is None
    assert thread_hooks("ts1") == []


def test_specs_builder_refuses_headless_and_inactive_on_its_own(tmp_path, monkeypatch):
    from ziro.plugins.discovery import plugin_skill_hook_specs

    _, cfg = _setup(tmp_path, monkeypatch)
    active = set(cfg["plugin_active_ids"])
    found = plugin_skill_hook_specs(skill_id="lint", active_ids=active, headless=False)
    assert found is not None and len(found[1]) == 1 and found[1][0].plugin_id in active
    assert plugin_skill_hook_specs(skill_id="lint", active_ids=active, headless=True) is None
    assert plugin_skill_hook_specs(skill_id="lint", active_ids=set(), headless=False) is None
