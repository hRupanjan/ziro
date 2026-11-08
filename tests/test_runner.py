"""Tests for the F12 shared run-one-turn core (``ziro_cli/cli/runner.py``).

Fully offline: no real LLM, graph, or network. We construct a :class:`TurnRunner`
against a *fake* profile (by monkeypatching ``select_profile``) and assign a STUB
graph to ``runner.graph`` (bypassing ``session()``), so ``run_turn`` /
``print_once`` are exercised deterministically.

Covered contracts:
- no-interrupt turn → ``TurnResult(reply=..., interrupted=False)``;
- interrupt turn → injected renderer called, ``interrupt_log`` recorded, second
  ``ainvoke`` resumed with ``Command(resume=...)``;
- ``TurnResult.to_json()`` exact key set + order (chat_once contract);
- ``ainvoke`` / ``astream`` parity (``on_event=None`` vs a sink);
- bounded interrupt loop (always-interrupt graph terminates);
- ``print_once`` stdin path.
"""

from __future__ import annotations

import sys
import types
from dataclasses import dataclass

import pytest
from langchain_core.messages import AIMessage
from langgraph.types import Command

from ziro.graph.interrupts import (
    InterruptKind,
    InterruptRequest,
    InterruptResponse,
    MAX_INTERRUPT_ROUNDS,
)
from ziro.tools.mcp_models import McpSelector


@pytest.fixture(autouse=True)
def _sandbox_state_files(tmp_path, monkeypatch):
    """F28: run_turn records into the threads index at turn end; point the
    workspace/user roots at a tmp dir so test runs never write the dev
    checkout's real data/threads.json."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()


# The REAL select_profile, captured at import BEFORE any test monkeypatches it.
import ziro.runtime.runner as _runner_mod  # noqa: E402
import ziro.core.agent_profiles as _ap_mod  # noqa: E402
from ziro.core.agent_models import ToolPolicy

_REAL_SELECT_PROFILE = _ap_mod.select_profile


@pytest.fixture(autouse=True)
def _heal_leaked_select_profile():
    """Order-independent guard against a latent pytest anomaly: building a
    TurnRunner inside a test that monkeypatched ``select_profile`` leaves the
    stub bound on ``ziro.runtime.runner``/``ziro.core.agent_profiles`` even after
    ``monkeypatch`` tears down (the helper-based ``_make_runner*`` tests trigger
    it). Restoring the real function at the START of every test heals any leaked
    stub before this test's body runs — so a test relying on the real
    ``select_profile`` (the flavour guard tests) never inherits a prior test's
    fake. Harmless for the helper tests: they re-patch in their own body."""
    _runner_mod.select_profile = _REAL_SELECT_PROFILE
    _ap_mod.select_profile = _REAL_SELECT_PROFILE
    yield


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeAttachConfig:
    pass


@dataclass
class _FakeProfile:
    agent_id: str = "fake"
    model: str | None = None
    enabled: bool = True
    provider: str | None = None

    def load_attachment_config(self):
        return _FakeAttachConfig()

    def load_compaction_config(self):
        return {}

    def load_tool_policy(self):
        return ToolPolicy()

    def load_mcp_config(self):
        return McpSelector()

    def load_fs_config(self):
        from ziro.fs.models import FsConfig

        return FsConfig()


class _FakeInterrupt:
    """Mimics a LangGraph ``Interrupt`` (``.value`` dict + ``.id``)."""

    def __init__(self, value: dict, id: str = "i1") -> None:
        self.value = value
        self.id = id


class _StubGraph:
    """Records ``ainvoke``/``astream`` inputs and returns canned states.

    ``script`` is a list of dicts returned (in order) by successive ``ainvoke``
    calls. ``astream`` yields a single ``("values", final)`` for the first script
    entry (no-interrupt turns only use astream).
    """

    def __init__(self, script: list[dict]) -> None:
        self.script = script
        self.calls: list = []
        self._idx = 0

    async def ainvoke(self, invoke_input, config=None, durability=None):
        self.calls.append(invoke_input)
        result = self.script[min(self._idx, len(self.script) - 1)]
        self._idx += 1
        return result

    async def astream(self, invoke_input, config=None, stream_mode=None, durability=None):
        self.calls.append(invoke_input)
        final = self.script[min(self._idx, len(self.script) - 1)]
        self._idx += 1
        # emit a token, then the final values
        yield "messages", (AIMessage(content="hel"), {})
        yield "values", final


def _make_runner(monkeypatch, *, profile=None):
    """Build a TurnRunner without touching the real profile/graph machinery."""
    import ziro.core.agent_profiles as ap

    prof = profile or _FakeProfile()
    monkeypatch.setattr(ap, "select_profile", lambda agent, interactive: prof)
    # runner.py imports select_profile by name into its module namespace.
    import ziro.runtime.runner as runner_mod

    monkeypatch.setattr(runner_mod, "select_profile", lambda agent, interactive: prof)

    from ziro.runtime.runner import TurnRunner

    r = TurnRunner("u", agent=None, thread_id="t", interactive=False)
    return r


def _intr_request(**kw: object) -> InterruptRequest:
    return InterruptRequest.model_validate({
        "kind": InterruptKind.TOOL_PERMISSION,
        "reason": "Approve tool call: run_shell",
        "payload": {"tool": "run_shell"},
        "options": ["allow", "deny"],
        "default_action": "deny",
        **kw,
    })


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


async def test_run_turn_no_interrupt(monkeypatch):
    r = _make_runner(monkeypatch)
    r.graph = _StubGraph([{"messages": [AIMessage(content="hello")]}])

    def renderer(req):  # should never be called
        raise AssertionError("renderer must not run on a no-interrupt turn")

    res = await r.run_turn(_FakeHuman("hi"), renderer=renderer)

    assert res.reply == "hello"
    assert res.interrupted is False
    assert res.interrupts == []
    assert isinstance(r.graph.calls[0], dict)


async def test_run_turn_interrupt_resumes(monkeypatch):
    r = _make_runner(monkeypatch)
    req = _intr_request()
    r.graph = _StubGraph(
        [
            {"__interrupt__": [_FakeInterrupt(req.model_dump(), id="i1")], "messages": []},
            {"messages": [AIMessage(content="done")]},
        ]
    )

    calls: list = []

    def renderer(req_in):
        calls.append(req_in)
        return InterruptResponse(action="deny", source="auto_deny")

    res = await r.run_turn(_FakeHuman("hi"), renderer=renderer)

    # renderer was invoked
    assert len(calls) == 1
    assert isinstance(calls[0], InterruptRequest)
    # interrupt logged with the required keys
    assert res.interrupted is True
    assert res.interrupts == [
        {
            "kind": "tool_permission",
            "reason": req.reason,
            "action": "deny",
            "source": "auto_deny",
        }
    ]
    # second ainvoke received a Command(resume=...)
    assert isinstance(r.graph.calls[1], Command)
    assert r.graph.calls[1].resume == {"i1": InterruptResponse(action="deny", source="auto_deny").model_dump()}
    assert res.reply == "done"


async def test_run_turn_surfaces_text_bundled_with_tool_call(monkeypatch):
    """Regression: model put the real answer in an AIMessage that also carried a
    tool call, then ended the turn with a thin closer. run_turn must surface the
    answer, not only the closer (the 'content was missing' bug)."""
    from langchain_core.messages import HumanMessage, ToolMessage

    r = _make_runner(monkeypatch)
    r.graph = _StubGraph(
        [
            {
                "messages": [
                    HumanMessage(content="get me the files"),
                    AIMessage(
                        content="Here is the summary of both files ...",
                        tool_calls=[
                            {"name": "update_todo", "args": {}, "id": "c1", "type": "tool_call"}
                        ],
                    ),
                    ToolMessage(content="ok", tool_call_id="c1"),
                    AIMessage(content="All three tasks complete."),
                ]
            }
        ]
    )

    res = await r.run_turn(_FakeHuman("get me the files"), renderer=lambda req: None)

    assert "summary of both files" in res.reply
    assert "All three tasks complete." in res.reply


async def test_run_turn_guardrail_block_surfaces_refusal_only(monkeypatch):
    """A blocked turn keeps the single refusal verbatim (no turn assembly)."""
    r = _make_runner(monkeypatch)
    r.graph = _StubGraph(
        [{"messages": [AIMessage(content="I can't help with that.")], "guardrail_blocked": True}]
    )

    res = await r.run_turn(_FakeHuman("bad"), renderer=lambda req: None)

    assert res.guardrail_blocked is True
    assert res.reply == "I can't help with that."


def test_to_json_exact_keys_and_order():
    from ziro.runtime.runner import TurnResult

    res = TurnResult(thread_id="t", agent_id="a", reply="r")
    keys = list(res.to_json().keys())
    assert keys == [
        "thread_id",
        "agent_id",
        "reply",
        "guardrail_blocked",
        "guardrail_reason",
        "guardrail_category",
        "interrupted",
        "interrupts",
        "recursion_limited",
        "notices",
    ]


async def test_ainvoke_astream_parity(monkeypatch):
    final = {"messages": [AIMessage(content="hello")]}

    # ainvoke path (on_event=None)
    r1 = _make_runner(monkeypatch)
    r1.graph = _StubGraph([final])
    res_ainvoke = await r1.run_turn(_FakeHuman("hi"), renderer=_deny)

    # astream path (sink set)
    r2 = _make_runner(monkeypatch)
    r2.graph = _StubGraph([final])
    events: list = []
    res_astream = await r2.run_turn(
        _FakeHuman("hi"), renderer=_deny, on_event=events.append
    )

    assert res_ainvoke.reply == res_astream.reply == "hello"
    assert res_ainvoke.raw == res_astream.raw
    # the sink saw at least one "state" event
    assert any(e.get("type") == "state" for e in events)


async def test_interrupt_loop_is_bounded(monkeypatch):
    r = _make_runner(monkeypatch)
    req = _intr_request()
    # A graph that ALWAYS interrupts.
    always = {"__interrupt__": [_FakeInterrupt(req.model_dump(), id="i1")], "messages": [AIMessage(content="x")]}
    r.graph = _StubGraph([always])

    res = await r.run_turn(_FakeHuman("hi"), renderer=_deny)

    # Terminated without hanging; bounded by MAX_INTERRUPT_ROUNDS.
    assert res.interrupted is True
    assert len(r.graph.calls) == MAX_INTERRUPT_ROUNDS


async def test_print_once_reads_stdin(monkeypatch):
    """message=None → print_once reads a patched sys.stdin, via a stubbed session."""
    import ziro.runtime.runner as runner_mod

    captured: dict = {}

    @runner_mod.asynccontextmanager
    async def fake_session(self):
        self.graph = _StubGraph([{"messages": [AIMessage(content="echo")]}])
        yield self

    monkeypatch.setattr(runner_mod.TurnRunner, "session", fake_session)
    monkeypatch.setattr(runner_mod, "select_profile", lambda agent, interactive: _FakeProfile())
    monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(read=lambda: "  piped message  "))

    def _capture_human(self, raw_text, attach, *, outside_media=False):
        captured["text"] = raw_text
        captured["outside_media"] = outside_media
        return _FakeHuman(raw_text), []

    monkeypatch.setattr(runner_mod.TurnRunner, "make_human", _capture_human)

    out = await runner_mod.print_once(
        user_id="u", message=None, thread_id="t", agent=None, attach=None
    )

    assert captured["text"] == "piped message"
    assert captured["outside_media"] is False  # piped text is not typed by the user
    assert out["reply"] == "echo"
    assert list(out.keys())[0] == "thread_id"


# ---------------------------------------------------------------------------
# TurnRunner.delete_thread (Batch 2, thread deletion)
# ---------------------------------------------------------------------------


async def test_turn_runner_delete_thread_calls_orchestrator_with_checkpointer(monkeypatch):
    import ziro.memory.checkpointer as cp_mod

    calls: list[tuple[str, object, object]] = []

    async def fake_delete(thread_id, *, checkpointer=None, store=None):
        calls.append((thread_id, checkpointer, store))
        return True

    monkeypatch.setattr(cp_mod, "delete_thread", fake_delete)

    r = _make_runner(monkeypatch)
    sentinel = object()
    r._checkpointer = sentinel  # type: ignore[assignment]

    store = object()
    r._store = store  # type: ignore[assignment]

    ok = await r.delete_thread("some_other_thread")

    assert ok is True
    assert calls == [("some_other_thread", sentinel, store)]
    assert r.thread_id == "t"  # unchanged — not the current thread


async def test_turn_runner_delete_thread_current_thread_mints_fresh(monkeypatch):
    import ziro.memory.checkpointer as cp_mod

    async def fake_delete(thread_id, *, checkpointer=None, store=None):
        return True

    monkeypatch.setattr(cp_mod, "delete_thread", fake_delete)

    r = _make_runner(monkeypatch)
    old = r.thread_id

    ok = await r.delete_thread(old)

    assert ok is True
    assert r.thread_id != old


async def test_turn_runner_delete_thread_missing_entry_returns_false(monkeypatch):
    import ziro.memory.checkpointer as cp_mod

    async def fake_delete(thread_id, *, checkpointer=None, store=None):
        return False

    monkeypatch.setattr(cp_mod, "delete_thread", fake_delete)

    r = _make_runner(monkeypatch)
    old = r.thread_id

    ok = await r.delete_thread("nope")

    assert ok is False
    assert r.thread_id == old  # not the current thread anyway


# ---------------------------------------------------------------------------
# N2: sticky-thread agent switch (Phase B) + flavour-scoped memory (Phase C)
# ---------------------------------------------------------------------------


def test_build_config_carries_flavour_for_memory_keying(monkeypatch):
    """_build_config carries ``flavour`` unconditionally (None when unset) —
    graph nodes key memory on it, falling back to agent_id only when it's
    None. Supersedes the retired N2 agent-pinned memory-key mechanism."""
    r = _make_runner(monkeypatch, profile=_FakeProfile(agent_id="researcher"))
    r.thread_id = "u_researcher_aaaa1111"
    cfg = r._build_config()
    assert cfg["configurable"]["agent_id"] == "researcher"
    assert cfg["configurable"]["flavour"] is None


async def test_switch_agent_keeps_thread_id(monkeypatch):
    """N2: TurnRunner.switch_agent must NOT mint a new thread_id (history is
    kept) — the sticky-thread behavior that lets an agent switch happen
    mid-conversation without losing it."""
    r = _make_runner(monkeypatch, profile=_FakeProfile(agent_id="researcher"))
    r.thread_id = "u_researcher_aaaa1111"
    r._config = r._build_config()
    old_thread = r.thread_id

    new_profile = _FakeProfile(agent_id="default")
    import ziro.core.agent_profiles as ap

    monkeypatch.setattr(ap, "get_agent_profile", lambda aid: new_profile)

    async def fake_rebuild():
        # mirrors the real _rebuild's side effect (_wire_graph rebuilds config)
        # without touching the graph/registry/MCP machinery under test here.
        r._config = r._build_config()

    monkeypatch.setattr(r, "_rebuild", fake_rebuild)

    await r.switch_agent("default")

    assert r.thread_id == old_thread  # kept, not regenerated
    assert r.profile is new_profile  # live agent switched
    assert r._config["configurable"]["agent_id"] == "default"


async def test_switch_agent_keeps_flavour_scoped_memory_key(monkeypatch):
    """flavour-core (Phase C): switching the LIVE agent within an active
    flavour never changes the memory-scope key the config carries (the
    flavour name) — every member agent already shares that one memory."""
    r = _make_runner_with_flavour(monkeypatch, "research")
    r.thread_id = "u_researcher_aaaa1111"
    r._config = r._build_config()
    assert r._config["configurable"]["flavour"] == "research"

    new_profile = _FakeProfile(agent_id="analyst")
    import ziro.core.agent_profiles as ap

    monkeypatch.setattr(ap, "get_agent_profile", lambda aid: new_profile)

    async def fake_rebuild():
        r._config = r._build_config()

    monkeypatch.setattr(r, "_rebuild", fake_rebuild)

    await r.switch_agent("analyst")

    assert r._config["configurable"]["agent_id"] == "analyst"
    assert r._config["configurable"]["flavour"] == "research"  # unchanged


# ---------------------------------------------------------------------------
# flavour-core (Phase B): TurnRunner's flavour param
# ---------------------------------------------------------------------------


def _make_runner_with_flavour(monkeypatch, flavour):
    """Like _make_runner, but threads a flavour param through the constructor."""
    import ziro.core.agent_profiles as ap

    prof = _FakeProfile()
    monkeypatch.setattr(ap, "select_profile", lambda agent, interactive: prof)
    import ziro.runtime.runner as runner_mod

    monkeypatch.setattr(runner_mod, "select_profile", lambda agent, interactive: prof)

    from ziro.runtime.runner import TurnRunner

    return TurnRunner("u", agent=None, thread_id="t", interactive=False, flavour=flavour)


def test_turn_runner_activates_flavour_and_carries_it_in_config(monkeypatch):
    from ziro.core import flavour_runtime as fr

    r = _make_runner_with_flavour(monkeypatch, "research")
    assert r.flavour == "research"
    active = fr.active_flavour()
    assert active is not None and active.name == "research"
    assert r._build_config()["configurable"]["flavour"] == "research"


def test_turn_runner_no_flavour_clears_active_and_config(monkeypatch):
    from ziro.core import flavour_runtime as fr
    from ziro.core.agent_profiles import get_flavour

    fr.set_active_flavour(get_flavour("chat"))  # simulate a leftover from elsewhere
    r = _make_runner_with_flavour(monkeypatch, None)
    assert r.flavour is None
    assert fr.active_flavour() is None  # a None flavour param clears it — authoritative
    assert r._build_config()["configurable"]["flavour"] is None


def test_turn_runner_out_of_flavour_agent_falls_back_to_flavour_default():
    """Defense-in-depth (flavour-core invariant): an explicit --agent outside the
    active flavour must NOT run under the flavour's policy overlay. Building with
    flavour="chat" (members [default]) + agent="researcher" resolves to chat's
    default_agent ("default"), never the out-of-flavour researcher.

    Uses the REAL select_profile (the shipped agents/flavours), so this exercises
    the actual guard, not a fake."""
    from ziro.runtime.runner import TurnRunner

    r = TurnRunner("u", agent="researcher", thread_id="t", interactive=False,
                   flavour="chat")
    assert r.flavour == "chat"
    assert r.profile.agent_id == "default"


def test_turn_runner_in_flavour_agent_is_kept():
    """The guard is a no-op when the requested agent IS a flavour member —
    research lists [researcher, analyst, writer], so --agent analyst
    stays analyst."""
    from ziro.runtime.runner import TurnRunner

    r = TurnRunner("u", agent="analyst", thread_id="t", interactive=False,
                   flavour="research")
    assert r.profile.agent_id == "analyst"


async def test_switch_agent_enforces_flavour_membership(monkeypatch):
    """switch_agent — the LIVE /agent <id> + /thread-resume-onto-a-different-agent
    path — must apply the SAME flavour guard as ChatSession.rebuild_for_agent: with
    research active, switching to an out-of-flavour agent (default) resolves to
    research's default_agent (researcher), never default under research's overlay."""
    r = _make_runner_with_flavour(monkeypatch, "research")  # activates research

    async def fake_rebuild():  # _rebuild is heavy (real graph/registry/MCP)
        pass

    monkeypatch.setattr(r, "_rebuild", fake_rebuild)
    await r.switch_agent("default")  # out-of-flavour
    assert r.profile.agent_id == "researcher"  # corrected to research's default


async def test_switch_agent_keeps_in_flavour_agent(monkeypatch):
    r = _make_runner_with_flavour(monkeypatch, "research")

    async def fake_rebuild():
        pass

    monkeypatch.setattr(r, "_rebuild", fake_rebuild)
    await r.switch_agent("analyst")  # in-flavour → unchanged
    assert r.profile.agent_id == "analyst"


# ---------------------------------------------------------------------------
# Tiny shared helpers
# ---------------------------------------------------------------------------


class _FakeHuman:
    def __init__(self, content: str) -> None:
        self.content = content


def _deny(req):
    return InterruptResponse(action="deny", source="auto_deny")


async def test_recursion_limit_notice_is_persisted(monkeypatch):
    from langgraph.errors import GraphRecursionError

    class _LimitGraph:
        def __init__(self):
            self.updates = []

        async def ainvoke(self, invoke_input, config=None, durability=None):
            raise GraphRecursionError("limit")

        async def aget_state(self, config):
            return types.SimpleNamespace(values={"messages": []})

        async def aupdate_state(self, config, values, as_node=None):
            self.updates.append((values, as_node))

    r = _make_runner(monkeypatch)
    r.graph = _LimitGraph()
    res = await r.run_turn(_FakeHuman("hi"), renderer=lambda req: None)
    assert "step limit" in res.reply
    [(values, as_node)] = r.graph.updates
    assert as_node == "agent" and "step limit" in values["messages"][0].content


async def test_recursion_limit_notice_is_truthful_and_flagged(monkeypatch):
    """The cut-off reply counts the turn's tool rounds and offers "continue";
    it no longer claims the agent was repeating itself (it was cut mid-progress
    in the 20-module probe), and the result is flagged for headless callers."""
    from langchain_core.messages import HumanMessage, ToolMessage
    from langgraph.errors import GraphRecursionError

    def _round(i):
        return [AIMessage(content="", tool_calls=[{"name": "edit_file", "args": {}, "id": f"c{i}"}]),
                ToolMessage("ok", tool_call_id=f"c{i}")]

    history = [HumanMessage("old"), *_round(0), AIMessage("done"),
               HumanMessage("fix all"), *_round(1), *_round(2), *_round(3)]

    class _LimitGraph:
        async def ainvoke(self, invoke_input, config=None, durability=None):
            raise GraphRecursionError("limit")

        async def aget_state(self, config):
            return types.SimpleNamespace(values={"messages": history})

        async def aupdate_state(self, config, values, as_node=None):
            pass

    r = _make_runner(monkeypatch)
    r.graph = _LimitGraph()
    res = await r.run_turn(_FakeHuman("fix all"), renderer=lambda req: None)
    assert "after 3 tool rounds" in res.reply
    assert "continue" in res.reply
    assert "repeating" not in res.reply
    assert res.recursion_limited is True
    assert res.to_json()["recursion_limited"] is True


def test_recursion_limit_precedence(monkeypatch):
    """ZIRO_RECURSION_LIMIT > the agent's tools.recursion_limit > the default."""
    from ziro.runtime.runner import (
        _DEFAULT_FOREGROUND_RECURSION_LIMIT,
        _foreground_recursion_limit,
    )

    class _P:
        def __init__(self, limit):
            self._limit = limit

        def load_tool_policy(self):
            return ToolPolicy(recursion_limit=self._limit)

    monkeypatch.delenv("ZIRO_RECURSION_LIMIT", raising=False)
    assert _foreground_recursion_limit() == _DEFAULT_FOREGROUND_RECURSION_LIMIT
    assert _foreground_recursion_limit(_P(None)) == _DEFAULT_FOREGROUND_RECURSION_LIMIT
    assert _foreground_recursion_limit(_P(400)) == 400
    monkeypatch.setenv("ZIRO_RECURSION_LIMIT", "33")
    assert _foreground_recursion_limit(_P(400)) == 33
