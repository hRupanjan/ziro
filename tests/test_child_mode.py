"""F45 phase 4.2: a child's permission mode (spec 8.1)."""

from __future__ import annotations

import pytest
from langchain_core.runnables import RunnableConfig

from ziro.permissions.mode import apply_mode, child_mode_token, resolve_spec
from ziro.permissions.models import PermissionPolicy
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import run_subagent

from tests.test_spawn_ceiling import _FakeChildGraph, _ceil, _isolate_threads_index, ctx  # noqa: F401

MUT = ("fs_write:*", "shell:*")
ASKING = PermissionPolicy(allow=["shell:run_shell"], ask=["shell:*", "fs_write:*"])  # as a HITL-gated parent


def _child_cfg(parent: str = "passthrough", own: str | None = None, *, untrusted: bool = False) -> dict:
    conf: dict = {"scoped_skills": [], "parent_mode": parent}
    if own is not None:
        conf["child_mode"] = own
    if untrusted:
        conf["child_mode_untrusted"] = True
    return {"configurable": conf}


def _verdict(config: dict, qname: str, policy: PermissionPolicy = ASKING, source: str = "local") -> str:
    return apply_mode(policy, resolve_spec(config, None), qname, source, set(), set(), MUT).action


@pytest.mark.parametrize("value,token", [
    ("default", "passthrough"), ("manual", "passthrough"), ("plan", "readonly"), ("dontAsk", "dont_ask"),
    ("acceptEdits", "accept_edits"), ("auto", "auto"),
])
def test_mode_table(value, token):
    assert child_mode_token("confirm", value) == token
    assert resolve_spec(_child_cfg("confirm", value), None).preset in ("passthrough", "readonly", "accept_edits", "auto")


def test_mode_table_effects():
    assert _verdict(_child_cfg(own="default"), "fs_write:write_file") == "ask"
    assert _verdict(_child_cfg(own="manual"), "shell:run_shell") == "ask"
    # acceptEdits: writes pass, shell stays gated; an explicit deny and a non-local tool stay as they were
    assert _verdict(_child_cfg(own="acceptEdits"), "fs_write:write_file") == "allow"
    assert _verdict(_child_cfg(own="acceptEdits"), "shell:run_shell") == "ask"
    assert _verdict(_child_cfg(own="acceptEdits"), "fs_write:write_file", PermissionPolicy(deny=["fs_write:*"])) == "deny"
    assert _verdict(_child_cfg(own="acceptEdits"), "fs_write:write_file", source="mcp") == "ask"
    # dontAsk: an ask resolves to deny, an allow stays an allow
    assert _verdict(_child_cfg(own="dontAsk"), "shell:run_shell") == "deny"
    assert _verdict(_child_cfg(own="dontAsk"), "fs:read_file", PermissionPolicy(allow=["fs:read_file"])) == "allow"
    assert _verdict(_child_cfg(own="auto"), "shell:run_shell") == "allow"


def test_child_plan_mode_stays_readonly():
    cfg = _child_cfg(own="plan")
    assert resolve_spec(cfg, None).preset == "readonly"
    assert _verdict(cfg, "fs_write:write_file", PermissionPolicy(allow=["fs_write:*"])) == "deny"
    d = apply_mode(PermissionPolicy(), resolve_spec(cfg, None), "shell:run_shell", "local", set(), set(), MUT)
    assert "exit_plan_mode" not in d.reason  # a child has no such tool (#260)
    assert _verdict(cfg, "fs:read_file", PermissionPolicy(allow=["fs:read_file"])) == "allow"


@pytest.mark.parametrize("own", [None, "default", "acceptEdits", "auto", "dontAsk"])
def test_parent_plan_pins_child(own):
    assert child_mode_token("readonly", own) == "readonly"
    assert resolve_spec(_child_cfg("readonly", own), None).preset == "readonly"


def test_parent_auto_gives_child_auto():
    assert child_mode_token("auto", "plan") == "auto"
    assert child_mode_token("auto", None) == "auto"


def test_a_child_with_no_value_inherits_the_parent():
    assert child_mode_token("confirm", None) == "confirm"
    assert child_mode_token("accept_edits", None) == "accept_edits"
    assert resolve_spec(_child_cfg("passthrough"), None).preset == "passthrough"
    assert resolve_spec({"configurable": {"scoped_skills": []}}, None).preset == "passthrough"  # an older child: no keys


def test_bypass_ignored():
    assert child_mode_token("passthrough", "bypassPermissions") == "passthrough"
    assert child_mode_token("confirm", "bypassPermissions") == "confirm"
    assert _verdict(_child_cfg(own="bypassPermissions"), "shell:run_shell") == "ask"


def test_untrusted_only_stricter():
    assert child_mode_token("passthrough", "auto", trusted=False) == "passthrough"
    assert child_mode_token("passthrough", "acceptEdits", trusted=False) == "passthrough"
    assert child_mode_token("accept_edits", "default", trusted=False) == "passthrough"  # stricter than the parent
    assert child_mode_token("accept_edits", "auto", trusted=False) == "accept_edits"
    assert child_mode_token("dont_ask", "default", trusted=False) == "dont_ask"
    assert child_mode_token("passthrough", "dontAsk", trusted=False) == "dont_ask"
    assert child_mode_token("passthrough", "plan", trusted=False) == "readonly"
    assert child_mode_token("passthrough", "auto", trusted=True) == "auto"
    assert resolve_spec(_child_cfg("passthrough", "auto", untrusted=True), None).preset == "passthrough"


async def test_ceiling_still_limits_accept_edits_child(monkeypatch, tmp_path):
    """The child's own mode never widens what a HITL-gated parent's ceiling withholds."""
    from ziro.sources import MappingSource, SubagentLibrary
    from ziro.subagents import orchestrator
    from tests.test_spawn_ceiling import CHILD_MD

    seen: list = []
    confs: list = []

    class Recording(_FakeChildGraph):
        async def ainvoke(self, state, config, **kw):
            confs.append(config["configurable"])
            return await super().ainvoke(state, config, **kw)

    monkeypatch.setattr(orchestrator, "get_child_graph", lambda a, r, **kw: seen.append(set(r)) or Recording())
    lib = SubagentLibrary([MappingSource({"agents/shelly.agent.md": CHILD_MD.replace(
        "name: shelly\n", "name: shelly\npermissionMode: acceptEdits\n")})])
    cfg = {"configurable": {"thread_id": "t", "user_id": "u1", "agent_id": "default"}}
    res = await run_subagent("shelly", "go", state={}, config=cfg, spawn_ctx=ctx(_ceil(), lib), policy=SpawnPolicy())
    assert res.withheld == ["fs_write:write_file", "shell:run_shell"]
    assert not {"fs_write:write_file", "shell:run_shell"} & seen[-1]
    assert confs[-1]["child_mode"] == "acceptEdits" and confs[-1]["parent_mode"] == "passthrough"
    assert resolve_spec({"configurable": confs[-1]}, None).preset == "accept_edits"


async def test_child_config_carries_the_parent_mode(monkeypatch):
    from ziro.modes.models import ModeSpec, ModesConfig
    from ziro.sources import MappingSource, SubagentLibrary
    from ziro.subagents import orchestrator
    from tests.test_spawn_ceiling import CHILD_MD

    confs: list = []

    class Recording(_FakeChildGraph):
        async def ainvoke(self, state, config, **kw):
            confs.append(config["configurable"])
            return await super().ainvoke(state, config, **kw)

    monkeypatch.setattr(orchestrator, "get_child_graph", lambda a, r, **kw: Recording())
    modes = ModesConfig(enabled=True, modes=[ModeSpec(name="plan", preset="readonly", plan_gate=True)])
    cfg = {"configurable": {"thread_id": "t", "user_id": "u1", "agent_id": "default", "mode": "plan"}}
    lib = SubagentLibrary([MappingSource({"agents/shelly.agent.md": CHILD_MD})])
    await run_subagent("shelly", "go", state={}, config=cfg, spawn_ctx=ctx(_ceil(modes=modes), lib), policy=SpawnPolicy())
    assert confs[-1]["parent_mode"] == "readonly" and "child_mode" not in confs[-1]
    assert resolve_spec({"configurable": confs[-1]}, None).preset == "readonly"


# --- fix round 1: a child inherits the parent's RESOLVED mode, rules included -------------------------------


def _custom_parent():
    from ziro.modes.models import ModeSpec, ModesConfig

    return ModesConfig(enabled=True, modes=[ModeSpec(
        name="careful", preset="passthrough", deny=["mcp:billing_refund"], ask=["fs:read_file"], plan_gate=True,
        allow=["shell:run_shell"])])


async def _run_child(monkeypatch, cfg_extra: dict, md_extra: str = "", modes=None) -> dict:
    from ziro.sources import MappingSource, SubagentLibrary
    from ziro.subagents import orchestrator
    from tests.test_spawn_ceiling import CHILD_MD

    confs: list = []

    class Recording(_FakeChildGraph):
        async def ainvoke(self, state, config, **kw):
            confs.append(config["configurable"])
            return await super().ainvoke(state, config, **kw)

    monkeypatch.setattr(orchestrator, "get_child_graph", lambda a, r, **kw: Recording())
    lib = SubagentLibrary([MappingSource({"agents/shelly.agent.md": CHILD_MD.replace(
        "name: shelly\n", "name: shelly\n" + md_extra)})])
    cfg: RunnableConfig = {"configurable": {
        "thread_id": "t", "user_id": "u1", "agent_id": "default", "mode": "careful", **cfg_extra}}
    await run_subagent("shelly", "go", state={}, config=cfg, spawn_ctx=ctx(_ceil(modes=modes or _custom_parent()), lib),
                       policy=SpawnPolicy())
    return confs[-1]


async def test_child_inherits_the_parents_custom_mode_rules(monkeypatch):
    conf = await _run_child(monkeypatch, {})
    spec = resolve_spec({"configurable": conf}, None)
    assert spec.preset == "passthrough" and spec.deny == ["mcp:billing_refund"] and spec.ask == ["fs:read_file"]
    assert spec.allow == ["shell:run_shell"] and not spec.plan_gate  # a child has no exit_plan_mode
    assert _verdict({"configurable": conf}, "mcp:billing_refund", PermissionPolicy(allow=["mcp:*"]), "mcp") == "deny"
    assert _verdict({"configurable": conf}, "fs:read_file", PermissionPolicy(allow=["fs:*"])) == "ask"


async def test_the_parents_deny_and_ask_still_bind_a_child_with_its_own_mode(monkeypatch):
    conf = await _run_child(monkeypatch, {}, "permissionMode: acceptEdits\n")
    spec = resolve_spec({"configurable": conf}, None)
    assert spec.preset == "accept_edits" and spec.deny == ["mcp:billing_refund"] and spec.ask == ["fs:read_file"]
    assert spec.allow == []  # the parent's allow list is its own mode's, not the child's
    assert _verdict({"configurable": conf}, "mcp:billing_refund", PermissionPolicy(allow=["mcp:*"]), "mcp") == "deny"


async def test_a_grandchild_inherits_the_rules_through_its_parent_child(monkeypatch):
    conf = await _run_child(monkeypatch, {})
    # the child, as a parent: its resolved spec is what a grandchild inherits
    from ziro.permissions.mode import child_mode_keys

    grand = child_mode_keys(resolve_spec({"configurable": conf}, None), None, untrusted=False)
    assert _verdict({"configurable": {"scoped_skills": [], **grand}}, "mcp:billing_refund",
                    PermissionPolicy(allow=["mcp:*"]), "mcp") == "deny"
