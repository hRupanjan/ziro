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
    ok = StructuredTool.from_function(lambda skill_name="", filename="": ("ref text", {"skills_loaded": ["lint"]}),
                                      name="load_skill_ref", description="d", response_format="content_and_artifact")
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


# --- review fix batch 8: success-only registration, every read path, local tools only ---

_LINT_MD = "---\nname: lint\ndescription: lint code\n---\nlint body\n"
_MAP = {"skills/lint/SKILL.md": _LINT_MD, "skills/lint/references/a.md": "ref a",
        "skills/other/SKILL.md": "---\nname: other\ndescription: other\n---\nx\n"}


class _PluginOrigin:
    """A MappingSource whose skills claim a plugin owner, so the inactive-plugin refusal can fire."""

    def __init__(self):
        from ziro.sources import MappingSource

        self._m = MappingSource(_MAP, id="plug")
        self.id = self._m.id

    def skill_origin(self, skill_id):
        return "plugin", "sk"

    def files(self, prefix):
        return self._m.files(prefix)

    def read(self, path):
        return self._m.read(path)

    def version(self):
        return self._m.version()


def _lib(plugin=False, scope=None):
    from ziro.sources import MappingSource, SkillLibrary

    lib = SkillLibrary([_PluginOrigin() if plugin else MappingSource(_MAP)])
    return lib.scoped(scope) if scope else lib


async def _run_skill_tool(tmp_path, monkeypatch, name, args, *, lib=None, state=None, source="local", cfg_extra=None):
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.rag.retriever import make_load_skill_tool, make_skill_tools

    runner, cfg = _setup(tmp_path, monkeypatch)
    seen = []
    runner.register_skill_hooks = lambda conf, **kw: seen.append(kw) or 1  # type: ignore[method-assign]
    tools = [*make_skill_tools(), make_load_skill_tool()]
    reg = MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: f"rag:{n}", source_of=lambda q: source)
    node = make_dynamic_tool_node(tools, [], reg, runner=runner)
    msg = AIMessage("", tool_calls=[{"name": name, "args": args, "id": "1"}])
    conf = {"configurable": {**cfg, "skill_library": lib or _lib(), **(cfg_extra or {})}}
    await node({"messages": [msg], "active_tools": [], **(state or {})}, conf)
    return seen


@pytest.mark.parametrize("name,args", [
    ("load_skill_ref", {"skill_name": "lint", "filename": "a.md"}),
    ("load_skill", {"skill_id": "lint"}),
    ("search_skills", {"query": "lint code"}),
])
async def test_every_skill_read_path_registers_on_success(tmp_path, monkeypatch, name, args):
    seen = await _run_skill_tool(tmp_path, monkeypatch, name, args)
    assert seen and all(kw == {"skill_id": "lint"} for kw in seen)


def _pin(*ids):
    return {"context": {"skills": {"version": "v", "text": "t", "ids": list(ids)}}}


@pytest.mark.parametrize("name,args,kw", [
    ("load_skill_ref", {"skill_name": "lint", "filename": "a.md"}, {"state": _pin("other")}),  # pinned away
    ("load_skill_ref", {"skill_name": "lint", "filename": "a.md"}, {"lib": _lib(scope=["other"])}),  # out of scope
    ("load_skill_ref", {"skill_name": "lint", "filename": "a.md"}, {"lib": _lib(plugin=True), "cfg_extra": {"plugin_active_ids": []}}),
    ("load_skill_ref", {"skill_name": "../x", "filename": "a.md"}, {}),  # invalid name
    ("load_skill_ref", {"skill_name": "lint", "filename": "a.exe"}, {}),  # disallowed extension
    ("load_skill_ref", {"skill_name": "lint", "filename": "missing.md"}, {}),  # not found
    ("load_skill", {"skill_id": "lint"}, {"state": _pin("other")}),
    ("load_skill", {"skill_id": "lint"}, {"lib": _lib(plugin=True), "cfg_extra": {"plugin_active_ids": []}}),
    ("load_skill", {"skill_id": "nope"}, {}),  # unknown
    ("search_skills", {"query": "lint code"}, {"state": _pin("other")}),
])
async def test_refused_or_failed_skill_read_registers_nothing(tmp_path, monkeypatch, name, args, kw):
    assert await _run_skill_tool(tmp_path, monkeypatch, name, args, **kw) == []


async def test_mcp_tool_with_a_skill_tool_name_registers_nothing(tmp_path, monkeypatch):
    seen = await _run_skill_tool(tmp_path, monkeypatch, "load_skill_ref",
                                 {"skill_name": "lint", "filename": "a.md"}, source="mcp")
    assert seen == []


def test_failed_add_does_not_mark_the_skill_registered(tmp_path, monkeypatch):
    from ziro.hooks import runner as runner_mod

    runner, cfg = _setup(tmp_path, monkeypatch)
    real = runner_mod.add_thread_hooks
    monkeypatch.setattr(runner_mod, "add_thread_hooks", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert runner.register_skill_hooks(cfg, skill_id="lint") == 0
    monkeypatch.setattr(runner_mod, "add_thread_hooks", real)
    assert runner.register_skill_hooks(cfg, skill_id="lint") == 1  # the key was not burned


def _stay_hook(runner, cfg):
    """Register the (non-once) skill hook and return a pre_turn run."""
    assert runner.register_skill_hooks(cfg, skill_id="lint") == 1
    return lambda: runner.run(HookEvent.pre_turn, hook_context(HookEvent.pre_turn, {"configurable": cfg})).context_text


def test_registered_skill_hooks_stop_firing_under_strict_security(tmp_path, monkeypatch):
    runner, cfg = _setup(tmp_path, monkeypatch)
    fire = _stay_hook(runner, cfg)
    assert fire() == "skill context"  # control: it does fire while trusted
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert fire() == ""


def test_registered_skill_hooks_stop_firing_when_the_plugin_tree_changes(tmp_path, monkeypatch):
    runner, cfg = _setup(tmp_path, monkeypatch)
    fire = _stay_hook(runner, cfg)
    (tmp_path / "plugins" / "sk" / "skills" / "lint" / "extra.md").write_text("tampered", encoding="utf-8")
    assert fire() == ""


def test_same_id_segment_resolves_by_full_plugin_id(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro.plugins import discovery

    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    script = tmp_path / "h.py"
    script.write_text("print('x')\n", encoding="utf-8")
    cc = tmp_path / "cc"
    installed = {}
    for mk in ("mk1", "mk2"):
        d = cc / "plugins" / mk
        (d / ".claude-plugin").mkdir(parents=True)
        (d / ".claude-plugin" / "plugin.json").write_text('{"name": "tool"}', encoding="utf-8")
        (d / "skills" / "lint").mkdir(parents=True)
        fm = {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": sys.executable,
                                               "args": [str(script), mk]}]}]}
        (d / "skills" / "lint" / "SKILL.md").write_text(
            "---\nname: lint\ndescription: d\nhooks: " + json.dumps(fm) + "\n---\nb\n", encoding="utf-8")
        installed[f"tool@{mk}"] = [{"scope": "user", "installPath": str(d)}]
    (cc / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": installed}), encoding="utf-8")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[], claude_code_dir=cc, enabled_state={}, skills_dirs=[])
    plugins = {p.id: p for p in discovery.get_registry().plugins()}
    assert sorted(plugins) == ["mk1/tool", "mk2/tool"]
    for pid, p in plugins.items():
        trust.record_plugin_trust(pid, discovery._plugin_dir(p), p.trust_entry, expected_hash=None)
    ids = set(plugins)
    for pid in sorted(ids, reverse=True):  # the later plugin must win when named, not the first
        found = discovery.plugin_skill_hook_specs(command_name="tool:lint", plugin_id=pid, active_ids=ids, headless=False)
        assert found is not None and found[0].startswith(f"{pid}:") and found[1][0].plugin_id == pid


async def test_provider_hash_tag_scopes_to_the_tagged_plugin_id(tmp_path, monkeypatch):
    from ziro.context.providers import HooksContextProvider

    runner, cfg = _setup(tmp_path, monkeypatch)
    other = HumanMessage("run it", additional_kwargs={"ziro_plugin_command": "sk:lint", "ziro_plugin_id": "elsewhere/sk"})
    assert await HooksContextProvider(runner).snapshot(_turn(cfg, [other])) is None
    assert thread_hooks("ts1") == []
