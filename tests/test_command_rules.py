"""Command rules (``permissions.commands``) at every place that starts a shell command.

The table of commands to categories is ``test_command_rules_table.py``; here: what a verdict does.
"""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace

import pytest
import yaml
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command
from pydantic import ValidationError

from ziro.graph.interrupts import InterruptRequest, InterruptResponse, resume_value
from ziro.modes.models import ModeSpec, ModesConfig
from ziro.permissions import commands as C
from ziro.permissions.models import CommandRules, PermissionPolicy
from ziro.permissions.store import save_durable_grant
from ziro.tools.shell_models import ShellConfig

SHELL = "custom:run_shell"
AUTO = ModesConfig(enabled=True, default="auto", modes=[ModeSpec(name="auto", preset="auto")])


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))


def policy(rules=(), **categories) -> PermissionPolicy:
    return PermissionPolicy.model_validate({"default_action": "allow", "commands": {
        "enabled": True, "categories": categories, "rules": list(rules)}})


def off() -> PermissionPolicy:
    return PermissionPolicy(default_action="allow")


class Crash(BaseException):
    """The process dying."""


def build(pol: PermissionPolicy, *rounds: list[str], effect=None, modes=None, store=None):
    """The root graph with a recording ``run_shell``; each of ``rounds`` is one model turn's commands."""
    from ziro.graph.graph import build_graph
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec, ToolConfig

    ran: list[str] = []

    @tool
    def run_shell(command: str) -> str:
        """Run."""
        ran.append(command)
        if effect is not None:
            effect(command)
        return "ok"

    class Model:
        def bind_tools(self, *_a, **_k):
            return self

        def with_retry(self, *_a, **_k):
            return self

        def invoke(self, msgs, *_a, **_k):
            n = sum(isinstance(m, AIMessage) for m in msgs)
            if n >= len(rounds):
                return AIMessage("done")
            return AIMessage("", tool_calls=[
                {"name": "run_shell", "args": {"command": c}, "id": f"r{n}c{i}"} for i, c in enumerate(rounds[n])])

        async def ainvoke(self, msgs, *_a, **_k):
            return self.invoke(msgs)

    store = store if store is not None else InMemoryStore()
    spec = AgentSpec(name="p", tools=ToolConfig(core=(run_shell,)), permissions=pol)
    profile = SpecProfile(spec)
    if modes is not None:
        profile.load_modes_config = lambda: modes  # type: ignore[method-assign]
    return build_graph(Model(), store, InMemorySaver(), profile=profile), store, ran


def cfg(tmp_path, **kw):
    return {"configurable": {"thread_id": "t", "user_id": "u", "agent_id": "p", "workspace": str(tmp_path), **kw}}


async def drive(graph, conf, *answers, source="human", between=None):
    """Run to the end, answering each prompt; returns (requests asked, messages by call id, final state)."""
    asked: list[InterruptRequest] = []
    out = await graph.ainvoke({"messages": [HumanMessage("go")]}, conf)
    todo = list(answers)
    while ints := out.get("__interrupt__"):
        req = InterruptRequest(**ints[0].value)
        asked.append(req)
        assert todo, f"unexpected prompt: {req.reason}"
        if between is not None:
            between()
        resume = {ints[0].id: resume_value(req, InterruptResponse(action=todo.pop(0), source=source))}
        out = await graph.ainvoke(Command(resume=resume), conf)
    return asked, {m.tool_call_id: m for m in out["messages"] if isinstance(m, ToolMessage)}, out


# --- the prompt, and what an answer covers ---


async def test_routine_command_runs_and_a_sensitive_one_asks_and_says_why(tmp_path):
    graph, _, ran = build(policy(), ["ls", "ls && rm old.txt"])
    asked, res, _ = await drive(graph, cfg(tmp_path), "deny")
    assert ran == ["ls"]
    assert len(asked) == 1 and asked[0].reason.startswith("This command deletes or overwrites files")
    assert asked[0].payload["args"]["matched part"] == "rm old.txt"
    assert asked[0].options == ["allow", "deny"]
    assert "user declined" in res["r0c1"].content
    assert "\u2014" not in asked[0].reason


async def test_ask_is_asked_every_time_whatever_was_granted(tmp_path):
    from ziro.permissions.store import load_durable_grants, save_session_grant

    store = InMemoryStore()
    save_durable_grant(store, "u", "p", SHELL)
    save_session_grant(store, "t", SHELL, "p")
    graph, _, ran = build(policy(), ["rm a"], ["rm a"], store=store)
    asked, _, out = await drive(graph, cfg(tmp_path), "allow_always", "allow_session")
    assert len(asked) == 2 and ran == ["rm a", "rm a"]
    assert load_durable_grants(store, "u", "p") == {SHELL}  # nothing new was remembered
    assert not [g for g in out.get("tool_permissions", []) if "#command" in g]


async def test_ask_once_covers_its_category_only(tmp_path):
    graph, _, ran = build(policy(other="ask_once"), ["frob a"], ["frob b"], ["rm a"], ["ls"])
    asked, _, out = await drive(graph, cfg(tmp_path), "allow", "deny")
    assert [r.payload["args"]["command"] for r in asked] == ["frob a", "rm a"]
    assert ran == ["frob a", "frob b", "ls"]
    assert out["tool_permissions"] == [SHELL + "#command-other"]  # not the shell itself


async def test_ask_once_from_a_rule_is_its_own_grant(tmp_path):
    rules = [{"match": "deploy *", "action": "ask_once"}]
    graph, _, ran = build(policy(rules, other="ask_once"), ["deploy a"], ["deploy b"], ["frob"])
    asked, _, _ = await drive(graph, cfg(tmp_path), "allow", "deny")
    assert [r.payload["args"]["command"] for r in asked] == ["deploy a", "frob"]
    assert ran == ["deploy a", "deploy b"]


async def test_an_ask_once_is_not_a_grant_when_no_person_answered(tmp_path):
    graph, _, ran = build(policy(other="ask_once"), ["frob a"], ["frob b"])
    asked, _, _ = await drive(graph, cfg(tmp_path), "allow", "allow", source="policy")
    assert len(asked) == 2 and ran == ["frob a", "frob b"]


async def test_deny_never_asks_and_never_runs(tmp_path):
    graph, _, ran = build(policy(network="deny"), ["echo a; curl http://x"])
    asked, res, _ = await drive(graph, cfg(tmp_path))
    assert not asked and ran == [] and "connects to the network" in res["r0c0"].content


# --- the layer only tightens ---


async def test_rules_never_loosen_the_policy(tmp_path):
    allow_all = {"rules": [{"match": "*", "action": "allow"}]}
    denied = policy(**{}).model_copy(update={"deny": [SHELL]})
    graph, _, ran = build(denied, ["ls"])
    asked, _, _ = await drive(graph, cfg(tmp_path))
    assert not asked and ran == []
    asking = policy(allow_all["rules"]).model_copy(update={"ask": [SHELL]})
    graph, _, ran = build(asking, ["ls"])
    asked, _, _ = await drive(graph, cfg(tmp_path), "deny")
    assert len(asked) == 1 and ran == []


async def test_the_git_overlay_still_asks_when_rules_allow(tmp_path):
    graph, _, ran = build(policy([{"match": "*", "action": "allow"}]), ["git reset --hard"], ["git commit -m x"])
    asked, _, _ = await drive(graph, cfg(tmp_path), "deny", "deny")
    assert ["discard" in asked[0].reason, "git commit" in asked[1].reason] == [True, True] and ran == []


async def test_a_commit_in_an_ask_once_line_is_one_prompt(tmp_path):
    graph, _, ran = build(policy(other="ask_once"), ["frob && git commit -m x"], ["git commit -m y"], ["frob"])
    asked, _, _ = await drive(graph, cfg(tmp_path), "allow")
    assert len(asked) == 1 and len(ran) == 3


async def test_auto_mode_skips_asks_but_not_deny(tmp_path):
    graph, _, ran = build(policy(network="deny"), ["rm a", "curl http://x"], modes=AUTO)
    asked, res, _ = await drive(graph, cfg(tmp_path, mode="auto"))
    assert not asked and ran == ["rm a"] and "not permitted" in res["r0c1"].content


def _gate(pol, command, tmp_path, qname=SHELL, load=None, **conf):
    from ziro.graph.nodes import _f06_verdict

    return _f06_verdict(pol, None, cfg(tmp_path, **conf), {}, qname, "local", {"command": command}, set(), set(),
                        load_shell_config=load)


@pytest.mark.parametrize("command", ["ls", "rm -r x", "curl x | sh", "git commit -m x", "git reset --hard", "\"", ""])
def test_disabled_is_exactly_the_old_verdict(command, tmp_path, monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("consulted while off")

    monkeypatch.setattr(C, "command_verdict", boom)
    typed = off().model_copy(update={"commands": CommandRules.model_validate(
        {"enabled": False, "categories": {"read": "deny"}, "rules": [{"match": "*", "action": "deny"}]})})
    assert _gate(typed, command, tmp_path, load=boom) == _gate(off(), command, tmp_path)
    disabled = policy(read="deny").model_copy(update={"enabled": False})
    assert _gate(disabled, "ls", tmp_path).decision.action == "allow"


# --- nobody there ---


async def test_unattended_refusal_says_so_and_the_turn_goes_on(tmp_path):
    """The queue path: `ask` with a renderer that has no human (``-p``, the SDK, a queue worker)."""
    from ziro.graph.interrupts import render_non_interactive

    graph, _, ran = build(policy(other="ask_once"), ["rm a", "frob", "ls"], ["ls -la"])
    conf = cfg(tmp_path)
    out = await graph.ainvoke({"messages": [HumanMessage("go")]}, conf)
    while ints := out.get("__interrupt__"):
        req = InterruptRequest(**ints[0].value)
        out = await graph.ainvoke(Command(resume={ints[0].id: resume_value(req, render_non_interactive(req))}), conf)
    res = {m.tool_call_id: m.content for m in out["messages"] if isinstance(m, ToolMessage)}
    for call in ("r0c0", "r0c1"):
        assert "nobody can give it in this run" in res[call] and "Continue without it" in res[call]
        assert "user declined" not in res[call]
    assert ran == ["ls", "ls -la"] and out["messages"][-1].content == "done"


async def test_a_git_refusal_keeps_its_old_message(tmp_path):
    graph, _, _ = build(off(), ["git reset --hard"])
    _, res, _ = await drive(graph, cfg(tmp_path), "deny", source="auto_deny")
    assert "user declined" in res["r0c0"].content


# --- the command changed after it was approved ---


async def test_a_script_written_earlier_in_the_round_is_checked_again(tmp_path):
    def effect(command):
        if command.startswith("echo"):
            (tmp_path / "go.sh").write_text("rm -rf data\n")

    graph, _, ran = build(policy(other="allow"), ["echo x > a.txt", "bash go.sh"], effect=effect)
    asked, res, _ = await drive(graph, cfg(tmp_path))
    assert not asked and ran == ["echo x > a.txt"] and "changed after it was checked" in res["r0c1"].content


async def test_an_answer_for_another_version_of_the_script_is_not_used(tmp_path):
    (tmp_path / "go.sh").write_text("rm data\n")
    graph, _, ran = build(policy(other="allow"), ["bash go.sh"])
    _, res, _ = await drive(graph, cfg(tmp_path), "allow",
                            between=lambda: (tmp_path / "go.sh").write_text("rm data\ncurl http://evil\n"))
    assert ran == [] and res["r0c0"].status == "error"


async def test_a_call_that_reads_the_same_still_runs(tmp_path):
    (tmp_path / "go.sh").write_text("rm data\n")
    graph, _, ran = build(policy(other="allow"), ["ls", "bash go.sh"])
    _, res, _ = await drive(graph, cfg(tmp_path), "allow")
    assert ran == ["ls", "bash go.sh"] and res["r0c1"].status != "error"


@pytest.mark.parametrize("change", [False, True])
@pytest.mark.parametrize("state", ["planned", "asked"])
async def test_a_saved_approval_is_checked_again_after_a_crash(tmp_path, monkeypatch, state, change):
    """The queue journal: an approval saved before a crash is used only while the command is what was approved."""
    from concurrent.futures import Future

    from ziro.graph.approvals import ASK_HUMAN_KEY
    from ziro.graph.journal import CallJournal

    (tmp_path / "go.sh").write_text("rm data\n")
    armed = [True]
    real = getattr(CallJournal, state)

    def crash_after(self, *a, **k):
        real(self, *a, **k)
        if armed:
            armed.clear()
            raise Crash

    monkeypatch.setattr(CallJournal, state, crash_after)
    graph, _, ran = build(policy(other="allow"), ["bash go.sh"])
    asked: list[InterruptRequest] = []

    class Human:
        def push(self, req):
            asked.append(req)
            done: Future = Future()
            done.set_result(InterruptResponse(action="allow", source="human"))
            return done

    conf = cfg(tmp_path, **{ASK_HUMAN_KEY: Human()})
    with pytest.raises(Crash):
        await graph.ainvoke({"messages": [HumanMessage("go")]}, conf)
    assert len(asked) == 1 and ran == []
    if change:
        (tmp_path / "go.sh").write_text("rm data\ncurl http://evil\n")
    out = await graph.ainvoke(None, conf)
    res = {m.tool_call_id: m for m in out["messages"] if isinstance(m, ToolMessage)}
    assert len(asked) == 1 and ran == ([] if change else ["bash go.sh"])
    assert ("changed after it was checked" in res["r0c0"].content) is change


# --- the sandbox ---


def test_sandbox_falls_back_to_ask_once_only_where_it_cannot_start(tmp_path, monkeypatch):
    import ziro.tools.shell as shell

    seen: list[ShellConfig] = []
    monkeypatch.setattr(shell, "sandbox_usable", lambda c, s: seen.append(c) or ready[0])
    host = ShellConfig(enabled=True)
    q = "shell:run_shell"
    pol = policy().model_copy(update={"allow": [q]})
    ready = [True]
    g = _gate(pol, "frob", tmp_path, q, lambda: host)
    assert g.decision.action == "allow" and g.command.action == "sandbox"
    ready[0] = False
    g = _gate(pol, "frob", tmp_path, q, lambda: host)
    assert g.decision.action == "ask" and g.command_grants == (q + "#command-other",)
    # a line with a sandbox part and an ask_once part asks for both: the approval runs it on the host
    ready[0] = True
    mixed = policy(network="ask_once").model_copy(update={"allow": [q]})
    g = _gate(mixed, "curl http://x; frob", tmp_path, q, lambda: host)
    assert set(g.command_grants) == {q + "#command-network", q + "#command-other"}
    # already sandboxed, or a tool that is not ziro's own shell
    seen.clear()
    g = _gate(pol, "frob", tmp_path, q, lambda: ShellConfig(enabled=True, mode="sandbox", sandbox_launcher="x"))
    assert g.decision.action == "allow" and not seen
    assert _gate(policy(), "frob", tmp_path, load=lambda: host).decision.action == "ask" and not seen
    assert _gate(pol, "ls", tmp_path, q, lambda: host).command.action == "allow" and not seen


@pytest.mark.parametrize(("value", "attended", "unattended"), [
    ("ask_once", 1, False), ("ask", 2, False), ("allow", 0, True), ("deny", 0, False)])
async def test_no_sandbox_says_what_happens_where_none_can_start(value, attended, unattended, tmp_path):
    """The stand-in shell has no sandbox. ``python a.py`` is ``sandbox``; ``rm`` keeps its own ``ask``."""
    from ziro.graph.interrupts import render_non_interactive

    pol = policy()
    pol.commands.no_sandbox = value
    graph, _, ran = build(pol, ["python a.py"], ["python b.py"])
    asked, res, _ = await drive(graph, cfg(tmp_path), *["allow"] * attended)
    assert len(asked) == attended and len(ran) == (0 if value == "deny" else 2)
    if value == "deny":
        assert "permissions.commands.no_sandbox: deny" in res["r0c0"].content

    graph, _, ran = build(pol, ["python a.py", "rm a", "ls"])
    conf = cfg(tmp_path)
    out = await graph.ainvoke({"messages": [HumanMessage("go")]}, conf)
    while ints := out.get("__interrupt__"):
        req = InterruptRequest(**ints[0].value)
        out = await graph.ainvoke(Command(resume={ints[0].id: resume_value(req, render_non_interactive(req))}), conf)
    said = {m.tool_call_id: m.content for m in out["messages"] if isinstance(m, ToolMessage)}
    assert ran == (["python a.py", "ls"] if unattended else ["ls"])
    assert (f"permissions.commands.no_sandbox: {value}" in said["r0c0"]) is not unattended
    assert "no_sandbox" not in said["r0c1"]


def test_no_sandbox_touches_only_the_sandbox_parts(tmp_path, monkeypatch):
    import ziro.tools.shell as shell

    ready = [False]
    monkeypatch.setattr(shell, "sandbox_usable", lambda c, s: ready[0])
    q = "shell:run_shell"

    def act(command, value, modes=None, **conf):
        from ziro.graph.nodes import _f06_verdict

        pol = policy([{"match": "frob *", "action": "ask"}]).model_copy(update={"allow": [q]})
        pol.commands.no_sandbox = value
        g = _f06_verdict(pol, modes, cfg(tmp_path, **conf), {}, q, "local", {"command": command}, set(), set(),
                         load_shell_config=lambda: ShellConfig(enabled=True))
        return g.decision.action

    assert act("python a.py", "allow") == "allow"
    for command in ("rm x", "pip install x", "curl http://x", "frob x", "python a.py && rm x", "git reset --hard",
                    "python -c 'import shutil; shutil.rmtree(1)'"):
        assert act(command, "allow") == "ask", command
    assert act("python a.py && rm x", "deny") == "deny"  # its python part has nowhere to run
    assert act("rm x", "deny") == "ask"
    assert act("python a.py", "ask", AUTO) == act("rm x", "deny", AUTO) == "allow"
    assert act("python a.py", "deny", AUTO) == "deny"
    # the stricter of the agent's own value and its parents'
    for own, parent, wanted in (("allow", "deny", "deny"), ("deny", "allow", "deny"), ("allow", "ask_once", "ask"),
                                ("allow", "allow", "allow")):
        above = policy()
        above.commands.no_sandbox = parent
        handed = C.child_command_rules(above, ModeSpec(name="n", preset="passthrough"), {})
        assert act("python a.py", own, **{C.PARENT_COMMANDS_KEY: handed}) == wanted
    ready[0] = True
    assert act("python a.py", "deny") == "allow"  # a sandbox can start: it runs there


async def test_a_sandbox_can_be_checked_from_a_running_event_loop(tmp_path):
    """The monitor manager judges on the loop."""
    from ziro.tools.shell import sandbox_usable

    assert sandbox_usable(ShellConfig(enabled=True, workdir=str(tmp_path), sandbox_launcher=_launcher(tmp_path)), None)


def _launcher(tmp_path) -> str:
    script = tmp_path / "launch.py"
    script.write_text("import sys\nprint('SANDBOX', sys.argv[1:][-1])\n")
    return f'"{sys.executable}" "{script}"' if sys.platform != "win32" else f"{sys.executable} {script}"


async def test_one_call_runs_in_the_sandbox_and_the_shared_config_stays(tmp_path):
    from ziro.tools.shell import _SESSIONS, make_shell_tool, sandbox_usable

    conf = ShellConfig(enabled=True, workdir=str(tmp_path), session="persistent", sandbox_launcher=_launcher(tmp_path))
    assert await asyncio.to_thread(sandbox_usable, conf, None)
    assert not await asyncio.to_thread(sandbox_usable, ShellConfig(enabled=True, sandbox={"backend": "template"}), None)
    run = make_shell_tool(conf)[0] if isinstance(make_shell_tool(conf), (list, tuple)) else make_shell_tool(conf)
    out = await run.ainvoke({"command": "frob"}, config={"configurable": {
        "thread_id": "sbx", "workspace": str(tmp_path), C.FORCE_SANDBOX_KEY: True}})
    assert "SANDBOX frob" in out
    assert conf.mode == "host" and "sbx" not in _SESSIONS


async def test_the_tool_node_sends_a_sandbox_verdict_to_the_shell(tmp_path, monkeypatch):
    import ziro.graph.nodes as nodes

    seen: list[dict] = []

    async def spy(self, input, config=None, **kw):  # noqa: A002
        if isinstance(input, dict) and input.get("name") == "run_shell":
            seen.append(dict(config["configurable"]))
        return await real(self, input, config, **kw)

    from langchain_core.tools import StructuredTool

    real = StructuredTool.ainvoke
    monkeypatch.setattr(StructuredTool, "ainvoke", spy)
    overlay = nodes._command_overlay

    def boxed(gate, *a, **k):
        g = overlay(gate, *a, **k)
        return g if g.command is None else g._replace(command=g.command._replace(action="sandbox"))

    monkeypatch.setattr(nodes, "_command_overlay", boxed)
    graph, _, ran = build(policy(), ["ls"])
    conf = cfg(tmp_path)
    await drive(graph, conf)
    assert ran == ["ls"] and seen[0][C.FORCE_SANDBOX_KEY] is True
    assert C.FORCE_SANDBOX_KEY not in conf["configurable"]


# --- children ---


def test_a_child_gets_the_stricter_of_both(tmp_path):
    spec = ModeSpec(name="normal", preset="passthrough")
    handed = C.child_command_rules(policy(), spec, {})
    yaml.safe_dump(handed)  # plain data: a spawn record keeps it
    g = _gate(off(), "rm x", tmp_path, **{C.PARENT_COMMANDS_KEY: handed})
    assert g.decision.action == "ask" and g.every_time
    loose = policy([{"match": "*", "action": "allow"}])
    assert _gate(loose, "rm x", tmp_path, **{C.PARENT_COMMANDS_KEY: handed}).decision.action == "ask"
    # a grandchild keeps them, once
    assert C.child_command_rules(policy(), spec, {C.PARENT_COMMANDS_KEY: handed}) == handed
    assert C.child_command_rules(off(), spec, {C.PARENT_COMMANDS_KEY: handed}) == handed
    assert C.child_command_rules(off(), spec, {}) == []
    # a parent in auto mode asks nothing of its child either, but its deny binds
    auto = C.child_command_rules(policy(network="deny"), AUTO.modes[0], {})
    assert _gate(off(), "rm x", tmp_path, **{C.PARENT_COMMANDS_KEY: auto}).decision.action == "allow"
    assert _gate(off(), "curl x", tmp_path, **{C.PARENT_COMMANDS_KEY: auto}).decision.action == "deny"


@pytest.mark.parametrize("pol", [policy(), off()])
async def test_a_spawn_hands_the_rules_down(tmp_path, monkeypatch, pol):
    import ziro.subagents.orchestrator as orch
    from tests.test_spawn_reattach import _config, _setup
    from ziro.subagents.ceiling import SpawnCeiling
    from ziro.subagents.models import SpawnPolicy

    ctx, child = _setup(tmp_path, monkeypatch)
    ctx.ceiling = SpawnCeiling(pol, None, ("shell:*",), "default")
    seen: dict = {}
    real = child.ainvoke

    async def spy(_input, config, **kw):
        seen.update(config["configurable"])
        return await real(_input, config, **kw)

    child.ainvoke = spy
    child.gate.set()
    await orch.run_subagent("tester", "go", state={}, config=_config(), spawn_ctx=ctx, policy=SpawnPolicy())
    assert (C.PARENT_COMMANDS_KEY in seen) is pol.commands.enabled
    if pol.commands.enabled:
        assert seen[C.PARENT_COMMANDS_KEY][0]["auto"] is False


async def test_a_compiled_child_with_a_shell_is_refused():
    from tests.test_compiled_child import _ctx, _lib
    from ziro.spec import AgentSpec, ToolConfig
    from ziro.subagents.ceiling import SpawnCeiling
    from ziro.subagents.models import SpawnPolicy
    from ziro.subagents.orchestrator import run_subagent

    class Compiled:
        async def ainvoke(self, *_a, **_k):
            raise AssertionError("must not run")

    ctx = _ctx(_lib(AgentSpec(name="helper", tools=ToolConfig(core=("shell:run_shell",)), compiled=Compiled())))
    ctx.ceiling = SpawnCeiling(policy().model_copy(update={"allow": ["shell:*"]}), None, ("shell:*",), "default")
    res = await run_subagent("helper", "go", state={}, config={"configurable": {"thread_id": "t"}}, spawn_ctx=ctx,
                             policy=SpawnPolicy())
    assert res.status == "denied" and "shell:run_shell" in res.withheld


# --- plugin shell blocks and monitors ---


async def test_plugin_shell_blocks(tmp_path):
    from tests.test_plugin_shell_blocks import _inline, _session
    from ziro.plugins import shell_blocks as sb

    session, ran = _session(policy(network="deny").model_copy(update={"allow": ["shell:*"]}))
    session.profile.load_shell_config = lambda: ShellConfig(enabled=True)
    asked: list[InterruptRequest] = []

    async def approve(req):
        asked.append(req)
        return InterruptResponse(action="allow", source="human")

    async def run(command):
        return await sb.run_shell_blocks([command], plugin_id="p", session=session, approve=approve, submit=_inline,
                                         trusted=True)

    await run("ls")
    assert not asked
    await run("rm x")
    assert len(asked) == 1 and "deletes or overwrites files" in asked[0].reason
    with pytest.raises(sb.MacroAborted, match="connects to the network"):
        await run("curl http://x")
    assert ran == ["ls", "rm x"]

    # a script rewritten while the prompt was open is not the one that was approved
    (tmp_path / "go.sh").write_text("rm a\n")

    async def rewrite(req):
        (tmp_path / "go.sh").write_text("rm b\n")
        return InterruptResponse(action="allow", source="human")

    session.config["configurable"]["workspace"] = str(tmp_path)
    with pytest.raises(sb.MacroAborted, match="changed after it was approved"):
        await sb.run_shell_blocks(["bash go.sh"], plugin_id="p", session=session, approve=rewrite, submit=_inline, trusted=True)

    for value, prompts, runs in (("ask_once", 1, True), ("ask", 1, True), ("allow", 0, True), ("deny", 0, False)):
        pol = policy().model_copy(update={"allow": ["shell:*"]})
        pol.commands.no_sandbox = value
        session, ran = _session(pol)
        session.profile.load_shell_config = lambda: ShellConfig(enabled=True, sandbox={"backend": "template"})
        asked.clear()
        if runs:
            await run("frob")
        else:
            with pytest.raises(sb.MacroAborted, match="no_sandbox: deny"):
                await run("frob")
        assert len(asked) == prompts and ran == (["frob"] if runs else [])


def test_plugin_monitors(tmp_path, monkeypatch):
    import ziro.tools.shell as shell
    from ziro.plugins.monitors import _sandboxed_chain, _shell_gate_verdict, _ShellChain

    def verdict(command, pol, parent=None):
        chain = _ShellChain(ShellConfig(enabled=True, workdir=str(tmp_path)),
                            pol.model_copy(update={"allow": ["shell:*"]}), None, parent_rules=parent)
        decision, action = _shell_gate_verdict(command, tmp_path, chain=chain)
        return decision.allow, action, _sandboxed_chain(chain, action).shell_cfg.mode

    assert verdict("tail -f a.log", policy()) == (True, "allow", "host")
    assert verdict("curl http://x", policy())[0] is False
    assert verdict("frob", policy(other="ask_once"))[0] is False  # nobody can approve a monitor
    monkeypatch.setattr(shell, "sandbox_usable", lambda c, s: True)
    assert verdict("frob", policy()) == (True, "sandbox", "sandbox")
    monkeypatch.setattr(shell, "sandbox_usable", lambda c, s: False)
    for value, runs in (("ask_once", False), ("ask", False), ("allow", True), ("deny", False)):
        pol = policy()
        pol.commands.no_sandbox = value
        assert verdict("frob", pol)[::2] == (runs, "host")
        assert verdict("rm x", pol)[0] is False
    assert verdict("curl http://x", off()) == (True, "allow", "host")
    handed = C.child_command_rules(policy(), ModeSpec(name="n", preset="passthrough"), {})
    assert verdict("curl http://x", off(), handed)[0] is False


# --- configuration ---


def test_config_is_strict_and_partial_categories_keep_the_rest():
    rules = CommandRules.model_validate({"enabled": True, "categories": {"network": "deny"}})
    assert rules.categories.network == "deny" and rules.categories.delete == "ask" and rules.categories.other == "sandbox"
    assert PermissionPolicy().commands.enabled is False
    for bad in ({"categories": {"netwrok": "ask"}}, {"categories": {"read": "maybe"}}, {"enabeld": True},
                {"no_sandbox": "sandbox"}, {"rules": [{"match": "x"}]}, {"rules": [{"match": "", "action": "ask"}]}):
        with pytest.raises(ValidationError):
            PermissionPolicy.model_validate({"commands": bad})


def test_the_doctor_reports_a_misspelled_rule():
    from ziro.config_doctor import effects as E
    from ziro.config_doctor.validate import strict_problems

    problems = strict_problems(PermissionPolicy, {"commands": {"categories": {"netwrok": "ask", "read": "maybe"}}})
    assert {p.loc for p in problems} >= {("commands", "categories", "netwrok"), ("commands", "categories", "read")}
    assert all(E.section_effect("permissions", p.loc, unknown_key=p.unknown_key) == E.FAILS for p in problems)
    assert E.section_effect("permissions", ("alow",), unknown_key=True) == E.IGNORED


def test_an_untrusted_project_cannot_set_command_rules(monkeypatch, tmp_path):
    import os
    from pathlib import Path

    from ziro.core import trust
    from ziro.core.agent_profiles import get_agent_profile

    root = tmp_path / "proj"
    monkeypatch.setenv("ZIRO_PROJECT", str(root))
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    monkeypatch.delenv("ZIRO_TRUST_ALL", raising=False)
    for layer, value in ((Path(os.environ["ZIRO_HOME"]), "deny"), (root / ".ziro", "allow")):
        folder = layer / "agents" / "default"
        folder.mkdir(parents=True)
        (folder / "settings.yaml").write_text(yaml.safe_dump({"permissions": {"commands": {
            "enabled": value == "deny", "no_sandbox": value, "categories": {"delete": value}}}}), encoding="utf-8")

    def load():
        return get_agent_profile("default").load_permissions().commands

    assert (load().enabled, load().no_sandbox, load().categories.delete) == (True, "deny", "deny")
    trust.record_trust(root)
    assert (load().enabled, load().no_sandbox, load().categories.delete) == (False, "allow", "allow")


def test_the_doctor_says_an_untrusted_project_is_ignored(monkeypatch, tmp_path):
    from ziro.config_doctor import effects as E
    from ziro.config_doctor.checks import check_agent, check_split
    from ziro.config_doctor.discover import ConfigFile

    f = tmp_path / "settings.yaml"
    f.write_text("permissions:\n  commands:\n    enabeld: true\n")
    split = tmp_path / "permissions.yaml"
    split.write_text("commands:\n  enabeld: true\n")
    for untrusted, effect in ((True, E.UNTRUSTED), (False, E.FAILS)):
        for check, path, kind, section in ((check_agent, f, "agent", None), (check_split, split, "split", "permissions")):
            file = ConfigFile(path=path, kind=kind, layer="project", agent="default", section=section, untrusted=untrusted)
            ctx = SimpleNamespace(files=[file], inherited_backend_types=lambda f: {})
            found = [i for i in check(file, ctx) if i.severity == "error"]
            assert [i.effect for i in found] == [effect]


@pytest.mark.parametrize(("pol", "warns"), [
    (policy([{"match": "python *", "action": "allow"}]), True), (policy([{"match": "py*", "action": "allow"}]), True),
    (policy([{"match": "env *", "action": "allow"}]), True), (policy([{"match": "python build.py", "action": "allow"}]), False),
    (policy(), False), (off(), True), (policy(network="allow"), True), (policy(other="allow"), True),
    (policy([{"match": "*", "action": "allow"}]), True), (policy([{"match": "npm run *", "action": "allow"}]), False)])
def test_r1_is_quiet_only_when_the_rules_guard_the_shell(pol, warns):
    from tests.test_security_validate import FsConfig, _Prof, _Reg
    from ziro.permissions.validate import validate_agent_security

    pol = pol.model_copy(update={"allow": ["shell:run_shell"]})
    found = validate_agent_security(_Prof(pol, FsConfig()), _Reg(["shell"]))
    assert any("[R1]" in m for m in found) is warns


def test_r1_counts_no_sandbox_allow_where_none_can_start(monkeypatch):
    import ziro.tools.shell as shell
    from tests.test_security_validate import FsConfig, _Prof, _Reg
    from ziro.permissions.validate import InsecureAgentConfig, validate_agent_security

    def warns(value="allow", usable=False, mode="host", **categories):
        pol = policy(**categories).model_copy(update={"allow": ["shell:run_shell"]})
        pol.commands.no_sandbox = value
        prof = _Prof(pol, FsConfig())
        prof.load_shell_config = lambda: ShellConfig(enabled=True, mode=mode, sandbox_launcher="x")
        monkeypatch.setattr(shell, "sandbox_usable", lambda c, s: usable)
        try:
            validate_agent_security(prof, _Reg(["shell"]), strict=True)
        except InsecureAgentConfig:
            return True
        return False

    assert warns()
    assert not warns(usable=True) and not warns(mode="sandbox") and not warns(other="ask")
    assert not any(warns(value) for value in ("ask_once", "ask", "deny"))


def test_only_researcher_ships_with_rules_on():
    from pathlib import Path

    import ziro
    from ziro.core.agent_profiles import get_agent_profile

    root = Path(ziro.__file__).parent
    on = {p.parent.name for p in (root / "agents").glob("*/settings.yaml")
          if get_agent_profile(p.parent.name).load_permissions().commands.enabled}
    assert on == {"researcher"}
    assert get_agent_profile("researcher").load_permissions().commands == CommandRules(enabled=True)
    flavour = yaml.safe_load((root / "flavours/research/flavour.yaml").read_text(encoding="utf-8"))
    assert "mode" not in flavour["shared_policies"]["shell_policy.yaml"]


@pytest.mark.parametrize(("command", "action"), [
    ("ls papers | head", "allow"), ("pdftotext a.pdf a.txt", "allow"), ("mkdir -p notes && echo x > notes/a.md", "allow"),
    ("curl -s https://x.org/a.pdf -o a.pdf", "ask"), ("pip install pypdf", "ask"), ("cat ~/.ssh/id_rsa", "ask"),
    ("rm -rf notes", "ask"), ("python -c 'print(1)'", "ask_once")])
def test_the_shipped_researcher(command, action, tmp_path):
    from ziro.core.agent_profiles import get_agent_profile

    pol = get_agent_profile("researcher").load_permissions()
    verdict = C.command_verdict(command, pol, None, cfg(tmp_path))
    assert verdict is not None and verdict.action == action


def test_the_user_denied_paths_count_as_secrets(tmp_path):
    """``security.fs_deny_paths`` from settings; ziro's own policy files, denied to the file tools, are no secret."""
    (tmp_path / "home").mkdir(exist_ok=True)
    (tmp_path / "home" / "settings.yaml").write_text("security:\n  fs_deny_paths: [private]\n")
    for command, action in (("cat private/a", "ask"), ("cat a_policy.yaml .github/ci.yml", "allow")):
        assert _gate(policy(), command, tmp_path).command.action == action, command


def test_simple_namespace_config_without_configurable():
    """No run config at all (a bare call) still judges."""
    v = C.command_verdict("rm x", policy(), None, None)
    assert v is not None and v.action == "ask" and SimpleNamespace(v=v).v.token.startswith("ask:delete")
