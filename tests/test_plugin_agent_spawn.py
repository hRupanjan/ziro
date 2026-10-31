import pytest
from langchain_core.tools import tool
from langgraph.store.memory import InMemoryStore

from ziro.core.agent_models import ToolPolicy
from ziro.permissions.models import PermissionPolicy
from ziro.subagents.ceiling import SpawnCeiling
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import SpawnContext, resolve_child_allowed, run_subagent
from ziro.tools.registry import ToolRegistry

HITL = PermissionPolicy(allow=["shell:run_shell"], ask=["shell:*", "fs_write:*"])
CFG = {"configurable": {"thread_id": "p1", "user_id": "u1", "agent_id": "default", "subagent_depth": 0,
                        "plugins_headless": False}}
HEADLESS_CFG = {"configurable": {**CFG["configurable"], "plugins_headless": True}}
NO_KEY_CFG = {"configurable": {k: v for k, v in CFG["configurable"].items() if k != "plugins_headless"}}


def _reg():
    reg = ToolRegistry()

    @tool
    def run_shell(command: str) -> str:
        """Run."""
        return command

    @tool
    def read_shell(handle: str) -> str:
        """Read."""
        return handle

    @tool
    def kill_shell(handle: str) -> str:
        """Kill."""
        return handle

    @tool
    def write_file(path: str) -> str:
        """Write."""
        return path

    @tool
    def read_file(path: str) -> str:
        """Read."""
        return path

    @tool
    def grep(pattern: str) -> str:
        """Grep."""
        return pattern

    for t, ns in ((run_shell, "shell"), (read_shell, "shell"), (kill_shell, "shell"),
                  (write_file, "fs_write"), (read_file, "fs"), (grep, "fs")):
        reg.register(t, ns)
    return reg


def test_inherit_never_exceeds_parent_rights():
    reg = _reg()
    got = resolve_child_allowed(reg, ToolPolicy(core_tools=["fs:*", "shell:*"]), {"fs:read_file"}, inherit=True)
    assert got == {"fs:read_file"}


def test_exclude_removes_companions_too():
    reg = _reg()
    parent = {"shell:run_shell", "shell:read_shell", "shell:kill_shell", "fs:read_file"}
    got = resolve_child_allowed(reg, ToolPolicy(), parent, inherit=True, exclude=["shell:run_shell"])
    assert got == {"fs:read_file"}
    got = resolve_child_allowed(reg, ToolPolicy(core_tools=["fs:*"]), {"fs:read_file", "fs:grep"}, exclude=["fs:grep"])
    assert got == {"fs:read_file"}


class _Graph:
    def __init__(self):
        self.calls = []

    async def ainvoke(self, state, config, **_kw):
        from langchain_core.messages import AIMessage

        self.calls.append((state, config))
        return {"messages": [state["messages"][0], AIMessage(content="ok")]}


@pytest.fixture
def plugin_env(tmp_path, monkeypatch):
    """A trusted plugin fd with agents helper (no tools) and reader (Read, Grep)."""
    from ziro.core import trust
    from ziro.plugins import discovery
    import ziro.state.threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    d = tmp_path / "plugins" / "fd"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "fd"}', encoding="utf-8")
    (d / "agents").mkdir()
    (d / "agents" / "helper.md").write_text("---\nname: helper\nskills: [lint]\n---\nHelp.\n", encoding="utf-8")
    (d / "agents" / "reader.md").write_text("---\nname: reader\ntools: Read, Grep\n---\nRead.\n", encoding="utf-8")
    (d / "skills" / "lint").mkdir(parents=True)
    (d / "skills" / "lint" / "SKILL.md").write_text("---\nname: lint\n---\nLINT RULES\n", encoding="utf-8")
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    trust.record_plugin_trust("local/fd", d)
    return d


def _capture(monkeypatch):
    from ziro.subagents import orchestrator

    seen: dict = {}
    orchestrator.reset_subagent_cache()

    def fake_build(llm, store, cp, *, registry, profile, **k):
        seen.setdefault("allowed", []).append({x.qualified_name for x in registry.all_descriptors()})
        seen["graph"] = _Graph()
        return seen["graph"]

    monkeypatch.setattr(orchestrator, "build_graph", fake_build)
    monkeypatch.setattr("ziro.core.config.get_llm", lambda *a, **k: object())
    return seen


def _ctx(ceiling_policy=HITL):
    from ziro.sources.subagents import default_subagent_library

    return SpawnContext(
        llm=object(), store=InMemoryStore(), checkpointer=None, registry=_reg(),
        parent_core=["shell:run_shell", "fs_write:write_file", "fs:read_file", "fs:grep"],
        subagents=default_subagent_library(),
        ceiling=SpawnCeiling(policy=ceiling_policy, modes_config=None,
                             mutating_globs=("fs_write:*", "shell:*"), agent_id="default"),
    )


async def test_inherit_under_hitl_parent_loses_shell_and_write(plugin_env, monkeypatch):
    seen = _capture(monkeypatch)
    res = await run_subagent("fd:helper", "go", state={}, config=CFG, spawn_ctx=_ctx(), policy=SpawnPolicy())
    assert res.status == "completed"
    assert seen["allowed"][-1] == {"fs:read_file", "fs:grep"}
    assert set(res.withheld) == {"shell:run_shell", "fs_write:write_file"}


async def test_mapped_tools_only(plugin_env, monkeypatch):
    seen = _capture(monkeypatch)
    await run_subagent("fd:reader", "go", state={}, config=CFG,
                       spawn_ctx=_ctx(PermissionPolicy(allow=["shell:run_shell"])), policy=SpawnPolicy())
    assert seen["allowed"][-1] == {"fs:read_file", "fs:grep"}


async def test_headless_plugin_agent_gets_nothing(plugin_env, monkeypatch):
    seen = _capture(monkeypatch)
    await run_subagent("fd:reader", "go", state={}, config=HEADLESS_CFG, spawn_ctx=_ctx(), policy=SpawnPolicy())
    assert seen["allowed"][-1] == set()


async def test_missing_headless_key_means_headless(plugin_env, monkeypatch):
    seen = _capture(monkeypatch)
    await run_subagent("fd:reader", "go", state={}, config=NO_KEY_CFG, spawn_ctx=_ctx(), policy=SpawnPolicy())
    assert seen["allowed"][-1] == set()


async def test_trust_change_rebuilds_child_graph(plugin_env, monkeypatch):
    from ziro.core import trust

    seen = _capture(monkeypatch)
    trust.revoke_plugin_trust("local/fd")
    ctx = _ctx()
    await run_subagent("fd:reader", "go", state={}, config=CFG, spawn_ctx=ctx, policy=SpawnPolicy())
    trust.record_plugin_trust("local/fd", plugin_env)
    await run_subagent("fd:reader", "go", state={}, config=CFG, spawn_ctx=ctx, policy=SpawnPolicy())
    assert seen["allowed"] == [set(), {"fs:read_file", "fs:grep"}]


async def test_preloaded_skills_reach_first_message(plugin_env, monkeypatch):
    seen = _capture(monkeypatch)
    from ziro.sources.skills import default_skill_library

    default_skill_library().refresh(force=True)
    await run_subagent("fd:helper", "THE TASK", state={}, config=CFG, spawn_ctx=_ctx(), policy=SpawnPolicy())
    first = seen["graph"].calls[0][0]["messages"][0].content
    assert first.startswith("Skill 'lint':\nLINT RULES") and first.endswith("THE TASK")


def test_menu_marks_inherited_tools(plugin_env):
    from ziro.subagents.tool import _enumerate_children

    menu = _enumerate_children(SpawnPolicy(), _ctx().subagents)
    assert "fd:helper: Agent from fd plugin [tools: inherited from parent]" in menu


async def test_untrusted_inheriting_agent_gets_nothing(plugin_env, monkeypatch):
    from ziro.core import trust

    seen = _capture(monkeypatch)
    trust.revoke_plugin_trust("local/fd")
    await run_subagent("fd:helper", "go", state={}, config=CFG,
                       spawn_ctx=_ctx(PermissionPolicy(allow=["shell:run_shell"])), policy=SpawnPolicy())
    assert seen["allowed"][-1] == set()


async def test_headless_inheriting_agent_gets_nothing(plugin_env, monkeypatch):
    seen = _capture(monkeypatch)
    await run_subagent("fd:helper", "go", state={}, config=HEADLESS_CFG,
                       spawn_ctx=_ctx(PermissionPolicy(allow=["shell:run_shell"])), policy=SpawnPolicy())
    assert seen["allowed"][-1] == set()


async def test_disallowed_tools_are_excluded_from_the_child(plugin_env, monkeypatch):
    seen = _capture(monkeypatch)
    (plugin_env / "agents" / "helper.md").write_text(
        "---\nname: helper\ndisallowedTools: Bash\n---\nHelp.\n", encoding="utf-8")
    from ziro.core import trust
    from ziro.plugins import discovery

    discovery.reload_registry(native_roots=[plugin_env.parent], claude_code_dir=plugin_env.parent / "no-cc", enabled_state={})
    trust.record_plugin_trust("local/fd", plugin_env)  # the edit drifted the content hash
    await run_subagent("fd:helper", "go", state={}, config=CFG,
                       spawn_ctx=_ctx(PermissionPolicy(allow=["shell:*", "fs_write:*"])), policy=SpawnPolicy())
    assert seen["allowed"][-1] == {"fs:read_file", "fs:grep", "fs_write:write_file"}


async def test_headless_inert_plugin_child_reports_nothing_withheld(plugin_env, monkeypatch):
    seen = _capture(monkeypatch)
    res = await run_subagent("fd:helper", "go", state={}, config=HEADLESS_CFG, spawn_ctx=_ctx(), policy=SpawnPolicy())
    assert seen["allowed"][-1] == set() and res.withheld == []


async def test_trust_hash_runs_off_the_event_loop(plugin_env, monkeypatch):
    import threading

    from ziro.core import trust

    seen = _capture(monkeypatch)
    real, threads = trust.plugin_content_hash, []

    def spy(plugin_dir):
        threads.append(threading.current_thread())
        return real(plugin_dir)

    monkeypatch.setattr(trust, "plugin_content_hash", spy)
    await run_subagent("fd:reader", "go", state={}, config=CFG, spawn_ctx=_ctx(), policy=SpawnPolicy())
    assert seen["allowed"][-1] == {"fs:read_file", "fs:grep"}  # still trusted
    assert threads and all(t is not threading.main_thread() for t in threads)


def test_menu_hashes_each_plugin_tree_once(plugin_env, monkeypatch):
    from ziro.core import trust
    from ziro.subagents.tool import _enumerate_children

    hashes: list[str] = []
    real = trust.plugin_dangerous_allowed
    monkeypatch.setattr(trust, "plugin_dangerous_allowed", lambda *a, **k: hashes.append(a[0]) or real(*a, **k))
    menu = _enumerate_children(SpawnPolicy(), _ctx().subagents)
    plugin_agents = [part for part in menu.split("; ") if part.startswith("fd:")]
    assert len(plugin_agents) >= 2 and hashes == ["local/fd"]
