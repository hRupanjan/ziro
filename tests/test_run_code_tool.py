"""The ``run_code`` tool, the ``code`` setting and ``only`` mode (F60 Task 5), through the real graph.

A scripted model writes the code. It runs in the real interpreter where the ``code`` extra is installed, and in
a small stand-in elsewhere (Windows, no extra), so what surrounds the interpreter is tested everywhere."""
from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
import sys
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import CodeType, SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, tool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from tests.test_code_bridge import Human, _asks, _echo, _returns, _tool
from ziro.code import runtime
from ziro.code.config import CODE_CALLS, DIRECT_ONLY, CodeConfig
from ziro.code.runtime import CodeOutcome, ToolFn
from ziro.compaction.models import CompactionConfig
from ziro.core.agent_models import ToolPolicy
from ziro.graph.approvals import ASK_HUMAN_KEY
from ziro.graph.graph import build_graph
from ziro.graph.interrupts import InterruptRequest, script_code
from ziro.graph.journal import REATTACH_TOOLS
from ziro.graph.nodes import render_system_prompt
from ziro.hooks import HookContext, HookDecision, HookEvent, HookRegistry, HookRunner
from ziro.hooks.guards import shell_loop_guard, verification_loop_guard
from ziro.hooks.models import Hook
from ziro.permissions.models import PermissionPolicy
from ziro.profiles.spec_profile import SpecProfile
from ziro.spec import AgentSpec, ToolConfig
from ziro.tools.registry import ToolRegistry

HAS_EXTRA = importlib.util.find_spec("pydantic_monty") is not None and sys.platform != "win32"
SECRET = "hunter2-hunter2"
META = ["search_tools", "load_tools", "list_tools", "unload_tools"]


async def _stand_in(code: str, functions: Mapping[str, ToolFn], stubs: str, *, started_at: datetime, seed: int) -> CodeOutcome:
    """``run_script`` for a machine without the interpreter: enough for the scripts of this file, and no sandbox."""
    printed: list[str] = []
    tree = ast.parse(code)
    if tree.body and isinstance(last := tree.body[-1], ast.Expr):
        tree.body[-1] = ast.copy_location(ast.Assign([ast.Name("_value", ast.Store())], last.value), last)
    ast.fix_missing_locations(tree)
    space: dict[str, object] = {**functions, "print": lambda *a: printed.append(" ".join(map(str, a)) + "\n")}
    compiled: CodeType = compile(tree, "main.py", "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    try:
        started = eval(compiled, space)  # noqa: S307 - this file's own scripts
        if isinstance(started, Awaitable):
            await started
    except Exception as exc:  # noqa: BLE001
        return CodeOutcome(None, "".join(printed), f"{type(exc).__name__}: {exc}")
    return CodeOutcome(space.get("_value"), "".join(printed), None)


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    if HAS_EXTRA:
        monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
        (tmp_path / "home").mkdir(mode=0o700)
    else:
        monkeypatch.setattr("ziro.code.runtime.unavailable_reason", lambda: None)
        monkeypatch.setattr("ziro.code.runtime.run_script", _stand_in)


class Model:
    """Plays its steps, and keeps what each request held."""

    def __init__(self, *steps: AIMessage | Callable[[list[BaseMessage]], AIMessage]) -> None:
        self.steps = list(steps)
        self.tools: list[BaseTool] = []
        self.uncallable = False
        self.bound: list[list[dict[str, object]]] = []  # per request, as a provider gets them
        self.forbidden: list[bool] = []
        self.requests: list[list[BaseMessage]] = []

    def bind_tools(self, tools: list[BaseTool], **_kw: object) -> Model:
        self.tools, self.uncallable = list(tools), False
        return self

    def bind_tools_uncallable(self, tools: list[BaseTool]) -> Model:
        self.tools, self.uncallable = list(tools), True
        return self

    def with_retry(self, **_kw: object) -> Model:
        return self

    def invoke(self, messages: list[BaseMessage], *_a: object, **_kw: object) -> AIMessage:
        self.bound.append([convert_to_openai_tool(t) for t in self.tools])
        self.forbidden.append(self.uncallable)
        self.requests.append(list(messages))
        step = self.steps.pop(0) if self.steps else AIMessage("done")
        return step if isinstance(step, AIMessage) else step(messages)

    async def ainvoke(self, messages: list[BaseMessage], *_a: object, **_kw: object) -> AIMessage:
        return self.invoke(messages)

    def names(self, i: int = -1) -> list[str]:
        return [str(t["function"]["name"]) for t in self.bound[i]]  # type: ignore[index]

    def described(self, name: str, i: int = -1) -> str:
        return next(str(t["function"]["description"]) for t in self.bound[i]  # type: ignore[index]
                    if t["function"]["name"] == name)  # type: ignore[index]


class Profile(SpecProfile):
    """An agent as ``settings.yaml`` would make it: an ``AgentSpec`` has no ``code`` setting."""

    code = CodeConfig()
    hard: int | None = None

    def load_code_config(self) -> CodeConfig:
        return self.code

    def load_tool_policy(self) -> ToolPolicy:
        return super().load_tool_policy().model_copy(update={"hard_tool_round_budget": self.hard})


def _say(name: str, call_id: str = "c1", **args: object) -> AIMessage:
    return AIMessage("", id=f"ai-{call_id}", tool_calls=[{"name": name, "args": args, "id": call_id}])


def _code(code: str, call_id: str = "c1") -> AIMessage:
    return _say("run_code", call_id, code=code)


@dataclass
class Run:
    model: Model
    state: dict[str, object] = field(default_factory=dict)
    human: Human = field(default_factory=Human)
    graph: object = None

    @property
    def messages(self) -> list[BaseMessage]:
        return list(self.state["messages"])  # type: ignore[call-overload]

    def result(self, call_id: str = "c1") -> ToolMessage:
        return next(m for m in self.messages if isinstance(m, ToolMessage) and m.tool_call_id == call_id)

    def text(self, call_id: str = "c1") -> str:
        return str(self.result(call_id).content)


async def _play(*steps: AIMessage, tools: Mapping[str, BaseTool], core: list[str] | None = None, mode: str = "mixed",
                approvals: str = "call", max_calls: int = 50, policy: PermissionPolicy | None = None,
                human: Human | None = None, hooks: list[Hook] | None = None, queue: bool = True,
                conf: dict[str, object] | None = None, state: dict[str, object] | None = None,
                hard: int | None = None, compaction: CompactionConfig | None = None, prompt: str = "",
                sources: Mapping[str, str] | None = None) -> Run:
    registry = ToolRegistry()
    for qname, made in tools.items():
        registry.register(made, qname.split(":")[0], (sources or {}).get(qname, "local"))  # type: ignore[arg-type]
    names = tuple(tools) if core is None else tuple(core)
    profile = Profile(AgentSpec(
        name="p", system_prompt=prompt, tools=ToolConfig(core=names),
        permissions=policy or PermissionPolicy(dangerous_default_deny=[]),
        compaction=compaction or CompactionConfig(enabled=False)))
    profile.code = CodeConfig(mode=mode, approvals=approvals, max_calls=max_calls)  # type: ignore[arg-type]
    profile.hard = hard
    run = Run(Model(*steps), human=human or Human())
    graph = build_graph(run.model, InMemoryStore(), InMemorySaver(), registry=registry, profile=profile,
                        hook_runner=HookRunner(HookRegistry({}), code_hooks=hooks or []))
    run.graph = graph
    config: RunnableConfig = {"recursion_limit": 60, "configurable": {
        "thread_id": "t", "user_id": "u", "agent_id": "p", **({ASK_HUMAN_KEY: run.human} if queue else {}), **(conf or {})}}
    try:
        run.state = await graph.ainvoke({"messages": [HumanMessage("go")], **(state or {})}, config)
    finally:
        await runtime.close_pool()
    return run


def _reader(ran: list[str] | None = None, name: str = "read_file") -> BaseTool:
    async def call(path: str) -> str:
        if ran is not None:
            ran.append(path)
        if path.startswith("bad"):
            raise ValueError(f"cannot read {path}")
        return f"text of {path}"
    return _tool(call, name)


def _shell(output: Callable[[str], str], ran: list[str] | None = None) -> BaseTool:
    async def call(command: str) -> str:
        if ran is not None:
            ran.append(command)
        return output(command)
    return _tool(call, "run_shell")


def _all_tools() -> dict[str, BaseTool]:
    """Core and loadable tools, with one of each kind the modes treat differently."""
    return {
        "fs:read_file": _reader(), "tasks:update_todo": _returns("todo", "update_todo"),
        "clarify:ask_user_question": _returns("answer", "ask_user_question"),
        "shell:run_shell": _shell(lambda _c: "exit_code=0"),
        "subagent:spawn_subagent": _returns("spawned", "spawn_subagent"), "docs:find": _returns("found", "find")}


CORE = ["fs:read_file", "tasks:update_todo", "clarify:ask_user_question", "shell:run_shell"]


# --- which tools the model gets ----------------------------------------------------------------------------


@pytest.mark.parametrize("why", ["off", "no extra", "no queue"])
async def test_off_binds_exactly_what_today_binds(monkeypatch, why):
    """Names, order and schema bytes; and the same when the extra is missing, with one notice that names the command."""
    steps = [_say("load_tools", names=["docs:find"]), _say("find", "c2")]
    plain = await _play(*steps, tools=_all_tools(), core=CORE, mode="off")
    assert plain.model.names(0) == ["read_file", "update_todo", "ask_user_question", "run_shell", *META]
    assert plain.model.names() == [*plain.model.names(0), "find"] and plain.text("c2") == "found"
    if why == "no extra":
        monkeypatch.setattr("ziro.code.runtime._monty_binary", lambda: None)
        monkeypatch.setattr("ziro.code.runtime.unavailable_reason", runtime.unavailable_reason if HAS_EXTRA else
                            lambda: 'running code needs the optional `code` extra: python -m pip install "ziro[code]"')
    other = await _play(*steps, tools=_all_tools(), core=CORE, mode="off" if why == "off" else "only", queue=why != "no queue")
    assert json.dumps(other.model.bound) == json.dumps(plain.model.bound)
    assert [[(m.type, m.content) for m in r] for r in other.model.requests] == [
        [(m.type, m.content) for m in r] for r in plain.model.requests]
    notices = [n for n in other.state.get("turn_notices") or [] if "code.mode" in n]  # type: ignore[attr-defined]
    assert len(notices) == (0 if why == "off" else 1)
    if why == "no extra":
        assert 'pip install "ziro[code]"' in notices[0] and "only" in notices[0]


async def test_mixed_adds_run_code_and_nothing_else():
    off = await _play(tools=_all_tools(), core=CORE, mode="off")
    mixed = await _play(tools=_all_tools(), core=CORE)
    assert mixed.model.bound[0][:-1] == off.model.bound[0] and mixed.model.names()[-1] == "run_code"
    assert mixed.model.requests[0][0].content == off.model.requests[0][0].content


async def test_only_binds_direct_only_tools_and_run_code():
    run = await _play(tools=_all_tools(), core=CORE, mode="only")
    assert run.model.names() == ["update_todo", "ask_user_question", *META, "run_code"]


async def test_a_loaded_direct_only_tool_is_bound_in_only_mode():
    run = await _play(_say("load_tools", names=["subagent:spawn_subagent"]), _say("spawn_subagent", "c2"),
                      tools=_all_tools(), core=CORE, mode="only")
    assert run.model.names() == [*run.model.names(0), "spawn_subagent"] and run.text("c2") == "spawned"


async def test_only_refuses_a_direct_call_with_the_hint():
    ran: list[str] = []
    run = await _play(_say("read_file", path="a"), tools={"fs:read_file": _reader(ran)}, mode="only")
    assert ran == [] and run.result().status == "error"
    assert "run_code" in run.text() and "await read_file(" in run.text()
    assert "\n" not in run.text()


async def test_loading_a_tool_in_only_mode_keeps_the_bound_list_identical():
    run = await _play(_say("load_tools", names=["docs:find"]), _code("(await find())['text']", "c2"),
                      tools=_all_tools(), core=CORE, mode="only")
    assert run.model.bound[0] == run.model.bound[1] == run.model.bound[2]
    assert "found" in run.text("c2")


async def test_load_reply_has_the_signatures():
    for mode, expected in {"off": False, "mixed": True, "only": True}.items():
        run = await _play(_say("load_tools", names=["docs:find", "fs:read_file", "subagent:spawn_subagent"]),
                          tools=_all_tools(), core=CORE, mode=mode)
        assert ("async def find() -> ToolResult: ..." in run.text()) is expected
        assert "async def read_file" not in run.text()  # a core tool, in the description
        assert "async def spawn_subagent" not in run.text()  # not for code


async def test_signatures_return_after_compaction():
    """Listed while the reply is there, and in one note at the end once it is not. The bound list never moves."""
    line = "async def find() -> ToolResult: ..."
    run = await _play(_say("load_tools", names=["docs:find"]), tools=_all_tools(), core=CORE, mode="only")
    assert sum(line in str(m.content) for m in run.model.requests[-1]) == 1
    later = await _play(tools=_all_tools(), core=CORE, mode="only", state={"active_tools": ["docs:find", "fs:read_file"]})
    tail = str(later.model.requests[0][-1].content)
    assert tail.count(line) == 1 and "async def read_file" not in tail
    assert later.model.bound[0] == run.model.bound[0]
    off = await _play(tools=_all_tools(), core=CORE, mode="off", state={"active_tools": ["docs:find"]})
    assert not any(line in str(m.content) for m in off.model.requests[0])


async def test_description_is_stable_across_turns():
    """Built once, in a fixed order, whatever is loaded meanwhile."""
    loaded = {**_all_tools(), "srv:read-file": _returns("other", "read-file")}
    run = await _play(_say("load_tools", names=["docs:find", "srv:read-file"]), _code("1", "c2"), tools=loaded, core=CORE)
    texts = {run.model.described("run_code", i) for i in range(3)}
    assert len(texts) == 1
    text = texts.pop()
    assert text.index("async def read_file(") < text.index("async def run_shell(")
    assert "async def update_todo" not in text and "async def find" not in text
    again = await _play(tools=dict(reversed(loaded.items())), core=CORE[::-1])
    assert again.model.described("run_code") == text


async def test_the_description_says_what_a_script_needs_to_know():
    run = await _play(tools=_all_tools(), core=CORE, max_calls=7)
    text = run.model.described("run_code")
    assert "7 tool calls" in text and "Use a direct call for a single step" in text and "one child agent per item" not in text
    only = await _play(tools=_all_tools(), core=CORE, mode="only")
    assert "Use a direct call" not in only.model.described("run_code")
    assert "\u2014" not in text and "\u2013" not in text


async def test_a_loaded_tool_never_takes_the_function_name_of_a_core_tool():
    """`read-file` and `read_file` are one name in Python. The description said which tool has it."""
    tools = {"srv:read-file": _returns("the core one", "read-file"), "docs:read_file": _returns("the loaded one", "read_file")}

    def call_it(messages: list[BaseMessage]) -> AIMessage:
        reply = str(messages[-1].content)
        name = reply.split("async def ")[1].split("(")[0]
        assert name != "read_file"
        return _code(f"[(await read_file())['text'], (await {name}())['text']]", "c2")

    run = await _play(_say("load_tools", names=["docs:read_file"]), call_it, tools=tools, core=["srv:read-file"], mode="only")  # type: ignore[arg-type]
    assert "async def read_file(" in run.model.described("run_code")
    assert '["the core one", "the loaded one"]' in run.text("c2")


async def test_a_hosts_own_run_code_is_untouched_when_off():
    from ziro.graph.nodes import bound_tools

    mine = _returns("mine", "run_code")  # not in the registry, as a host's own graph may have it
    assert bound_tools(ToolRegistry(), [mine], [], {}, []) == {"run_code": (None, mine)}


async def test_a_core_tool_called_run_code_keeps_its_name():
    run = await _play(_say("run_code"), tools={"custom:run_code": _returns("mine", "run_code")}, mode="only")
    assert run.text() == "mine" and run.model.names(0) == ["run_code", *META]
    assert any("run_code" in n for n in run.state["turn_notices"])  # type: ignore[attr-defined]


async def test_no_queue_no_tool():
    """A host without the approval queue cannot pause a script, so it gets the tools of today."""
    run = await _play(_code("1"), tools={"fs:read_file": _reader()}, queue=False)
    assert run.model.names(0) == ["read_file", *META] and "not active" in run.text()


# --- the result the model reads ----------------------------------------------------------------------------


async def test_the_value_the_printed_text_and_the_calls():
    run = await _play(_code("r = await read_file(path='a')\nprint('seen')\n{'n': len(r['text']), 'é': [1, None]}"),
                      tools={"fs:read_file": _reader()})
    text = run.text()
    assert '{"n": 9, "é": [1, null]}' in text and "seen" in text
    assert text.index('"n"') < text.index("seen") < text.index("fs:read_file")
    assert run.result().status == "success"


async def test_every_failure_is_listed():
    """40 good calls and 2 refused: whatever the script made of them, the model sees both refusals."""
    code = "for i in range(21):\n    await read_file(path=f'a{i}')\nawait write(text='x')\nfor i in range(19):\n" \
           "    await read_file(path=f'b{i}')\nawait write(text='y')\n'all fine'"
    run = await _play(_code(code), tools={"fs:read_file": _reader(), "fs_write:write": _echo([], "write")},
                      policy=PermissionPolicy(deny=["fs_write:*"]))
    lines = [line for line in run.text().splitlines() if line.startswith("- ")]
    refused = [line for line in lines if "fs_write:write" in line]
    assert len(refused) == 2 and all("not permitted by policy" in line for line in refused)
    assert len([line for line in lines if "fs:read_file" in line]) == 20
    assert "20 more" in run.text() and "42" in run.text()


async def test_failures_stay_when_the_value_fills_the_message():
    code = "await read_file(path='bad1')\nprint('p' * 50_000)\n'v' * 100_000"
    run = await _play(_code(code), tools={"fs:read_file": _reader()},
                      compaction=CompactionConfig(enabled=True, max_tool_message_tokens=500))
    assert "cannot read bad1" in run.text() and "truncated" in run.text()
    assert len(run.text()) < 500 * 4 + 1_000


async def test_script_error_after_two_calls_reports_the_calls():
    run = await _play(_code("await read_file(path='a')\nawait read_file(path='bad')\n[][1]"), tools={"fs:read_file": _reader()})
    assert run.result().status == "error" and "IndexError" in run.text()
    assert '"a"' in run.text() and "cannot read bad" in run.text()
    calls = run.result().additional_kwargs[CODE_CALLS]
    assert [(c["name"], c["ok"]) for c in calls] == [("fs:read_file", True), ("fs:read_file", False)]


async def test_calls_past_the_limit_are_counted():
    run = await _play(_code("[(await read_file(path=str(i)))['ok'] for i in range(5)]"), tools={"fs:read_file": _reader()},
                      max_calls=2)
    assert "[true, true, false, false, false]" in run.text() and "3 more calls were not run" in run.text()


async def test_hook_text_and_diagnostics_reach_the_message(monkeypatch):
    async def after(*_a: object) -> str:
        return "LSP: 1 error in a.py"

    monkeypatch.setattr("ziro.graph.nodes._lsp_after_tool", after)
    hook = Hook(HookEvent.post_tool, fn=lambda _c: HookDecision(context="remember the tests"), matcher="*read_file")
    run = await _play(_code("await read_file(path='a')\n1"), tools={"fs:read_file": _reader()}, hooks=[hook],
                      conf={"lsp_manager": SimpleNamespace()})
    assert "remember the tests" in run.text() and "LSP: 1 error in a.py" in run.text()


async def test_secrets_do_not_reach_the_message(monkeypatch):
    monkeypatch.setattr("ziro.graph.graph.Redactor", lambda _store: lambda text: text.replace(SECRET, "[REDACTED]"))
    tools = {"fs:read_file": _returns(SECRET, "read_file")}
    code = f"half = 'hunter2'\nprint(half + '-' + half)\nawait read_file()\n{{'k': half + '-' + half}}"
    run = await _play(_code(code), tools=tools)
    failed = await _play(_code("half = 'hunter2'\nraise ValueError(half + '-' + half)"), tools=tools)
    for one in (run, failed):
        assert "[REDACTED]" in one.text() and SECRET not in repr(one.result())


@pytest.mark.parametrize("mode", ["mixed", "only"])
async def test_image_read_from_code_reaches_the_model(mode):
    block = {"type": "image", "ziro_media": {"kind": "image", "path": "a.png"}}

    @tool(response_format="content_and_artifact")
    def read_file(path: str) -> tuple[str, dict[str, object]]:
        """Read."""
        return f"image {path}", block

    code = "import asyncio\nlen(await asyncio.gather(*[read_file(path=f'{i}.png') for i in range(12)]))"
    run = await _play(_code(code), tools={"fs:read_file": read_file}, mode=mode)
    follow_up = run.messages[run.messages.index(run.result()) + 1]
    assert isinstance(follow_up, HumanMessage) and isinstance(follow_up.content, list)
    assert follow_up.content[1:] == [block] * 10 and "2 more" in run.text()
    assert run.result().artifact is None  # once in the thread is enough


async def test_nothing_returned_is_said():
    run = await _play(_code("x = 1"), tools={"fs:read_file": _reader()})
    assert "no value" in run.text()


# --- one round, budgets, compaction ------------------------------------------------------------------------


async def test_code_counts_as_one_round():
    many = _code("[(await read_file(path=str(i)))['ok'] for i in range(9)]")
    run = await _play(many, _code("2", "c2"), tools={"fs:read_file": _reader()}, hard=2)
    assert run.model.forbidden == [False, False, True]


async def test_hard_budget_makes_run_code_uncallable():
    run = await _play(_code("1"), _code("2", "c2"), tools={"fs:read_file": _reader()}, mode="only", hard=1)
    assert run.model.forbidden[:2] == [False, True] and run.model.bound[0] == run.model.bound[1]
    assert not any(isinstance(m, ToolMessage) and m.tool_call_id == "c2" for m in run.messages)


@pytest.mark.parametrize("where", ["turn start", "after tools"])
async def test_compaction_budget_uses_the_bound_tools_of_only_mode(monkeypatch, where):
    """The estimate is made in the node and in the edge after the tools; both must see what the model gets."""
    seen: list[int] = []
    count = __import__("ziro.compaction.node", fromlist=["x"]).count_request_tokens

    def spy(system: str, schema_bytes: int, messages: list[BaseMessage], model: str) -> int:
        seen.append(schema_bytes)
        return int(count(system, schema_bytes, messages, model))

    monkeypatch.setattr("ziro.compaction.node.count_request_tokens", spy)
    from ziro.graph.nodes import _schema_bytes

    run = await _play(_code("1"), tools=_all_tools(), core=CORE, mode="only", compaction=CompactionConfig(enabled=True))
    assert seen[0 if where == "turn start" else -1] == _schema_bytes(run.model.tools)
    seen.clear()
    off = await _play(_code("1"), tools=_all_tools(), core=CORE, mode="only", queue=False, compaction=CompactionConfig(enabled=True))
    assert set(seen) == {_schema_bytes(off.model.tools)}


# --- approvals and rules -----------------------------------------------------------------------------------


async def test_run_code_is_allowed_under_ask_everything_and_nested_calls_still_ask():
    ran: list[str] = []
    run = await _play(_code("await read_file(path='a')"), tools={"fs:read_file": _reader(ran)}, policy=_asks("*"))
    assert [r.payload["tool"] for r in run.human.asked] == ["fs:read_file"] and ran == ["a"]
    denied = await _play(_code("await read_file(path='a')"), tools={"fs:read_file": _reader(ran)}, policy=PermissionPolicy(deny=["*"]))
    assert "fs:read_file" in denied.text() and "not permitted" in denied.text() and ran == ["a"]


@pytest.mark.parametrize("rule", ["code:*", "code:run_code", "*:run_code", "code*", "?ode:*"])
async def test_deny_rule_naming_code_blocks_it(rule):
    ran: list[str] = []
    run = await _play(_code("await read_file(path='a')"), tools={"fs:read_file": _reader(ran)}, policy=PermissionPolicy(deny=[rule]))
    assert "not permitted" in run.text() and ran == []


async def test_an_ask_rule_naming_code_shows_the_whole_code():
    code = "x = 1\n" * 400 + "\u202e'end'"
    asked: list[InterruptRequest] = []

    def answer(req: InterruptRequest) -> str:
        asked.append(req)
        return "deny"

    run = await _play(_code(code), tools={"fs:read_file": _reader()}, policy=_asks("code:*"), human=Human(answer))
    assert script_code(asked[0]) == "x = 1\n" * 400 + "\\u202e'end'"
    assert "not approved" in run.text()


async def test_a_script_approval_ends_with_its_script():
    tools = {"custom:echo": _echo([])}
    run = await _play(_code("await echo(text='1')\nawait echo(text='2')"), _code("await echo(text='3')", "c2"),
                      _say("echo", "c3", text="4"), tools=tools, policy=_asks("custom:*"), approvals="script")
    assert [bool(script_code(r)) for r in run.human.asked] == [True, True, False]
    assert run.state["tool_permissions"] == ["custom:echo"]  # from the direct call, the only one that asked for itself


async def test_excluded_tools_are_refused_inside_a_script():
    run = await _play(_code("(await read_file(path='a'))['text']"), tools={"fs:read_file": _reader()}, mode="only",
                      conf={"turn_exclude_tools": ["fs:read_file"]})
    assert "disallowed for this turn" in run.text()
    assert "Not available this turn: read_file" in str(run.model.requests[0][-1].content)


@pytest.mark.parametrize("name", ["code", "code:*", "code:run_code"])
async def test_a_skill_can_exclude_run_code(name):
    ran: list[str] = []
    run = await _play(_code("await read_file(path='a')"), tools={"fs:read_file": _reader(ran)},
                      conf={"turn_exclude_tools": [name]})
    assert "disallowed for this turn" in run.text() and ran == []
    assert "Not available this turn: run_code" in str(run.model.requests[0][-1].content)


# --- the system prompt -------------------------------------------------------------------------------------


async def test_only_prompt_and_load_reply_say_call_from_code():
    run = await _play(_say("load_tools", names=["docs:find"]), tools=_all_tools(), core=CORE, mode="only", prompt="Mine.")
    prompt = str(run.model.requests[0][0].content)
    assert "run_code" in prompt and "from code" in prompt and "become callable this turn" not in prompt
    assert "from run_code" in run.text()
    assert "\u2014" not in prompt


async def test_off_prompt_is_byte_identical():
    prompts = {mode: str((await _play(tools=_all_tools(), core=CORE, mode=mode, prompt="Mine.")).model.requests[0][0].content)
               for mode in ("off", "mixed", "only")}
    assert prompts["off"] == prompts["mixed"] != prompts["only"]
    assert "code" not in prompts["off"].replace("code/", "").split("Available tool namespaces:")[1]
    no_queue = await _play(tools=_all_tools(), core=CORE, mode="only", queue=False, prompt="Mine.")
    assert str(no_queue.model.requests[0][0].content) == prompts["off"]


async def test_side_question_sends_the_prompt_of_the_turn(monkeypatch):
    from ziro.runtime import side

    run = await _play(tools=_all_tools(), core=CORE, mode="only", prompt="Mine.")
    sent: list[str] = []

    class Answer:
        def invoke(self, messages: list[BaseMessage], _cfg: object) -> AIMessage:
            sent.append(str(messages[0].content))
            return AIMessage("ok")

    async def values(*_a: object) -> dict[str, object]:
        return dict(run.state)

    monkeypatch.setattr(side, "latest_values", values)
    profile = Profile(AgentSpec(name="p", system_prompt="Mine.", tools=ToolConfig(core=tuple(CORE))))
    profile.code = CodeConfig(mode="only")
    registry = ToolRegistry()
    for qname, made in _all_tools().items():
        registry.register(made, qname.split(":")[0])
    await side.side_question("t", "why?", prior=[], checkpointer=InMemorySaver(), llm=Answer(), profile=profile,  # type: ignore[arg-type]
                             registry=registry, config={"configurable": {"thread_id": "t"}}, model=None, provider=None)
    assert sent == [run.model.requests[-1][0].content]
    assert sent[0] != render_system_prompt(profile, registry, {}, {})


# --- loop guards -------------------------------------------------------------------------------------------


def _guard(fn: Callable[[HookContext], HookDecision]) -> Hook:
    return Hook(HookEvent.pre_tool, fn=fn, matcher="*run_shell")


FAILS = "exit_code=1\nERROR: file.py:3: AssertionError: no\nFAILED test_a.py::test_x - AssertionError: no"


@pytest.mark.parametrize("guard", [shell_loop_guard, verification_loop_guard])
@pytest.mark.parametrize("where", ["one script", "across rounds", "then a direct call"])
async def test_shell_loop_guard_counts_nested_calls(guard, where):
    ran: list[str] = []
    tools = {"shell:run_shell": _shell(lambda _c: FAILS, ran)}
    loop = "out = []\nfor i in range({0}):\n    out.append((await run_shell(command=f'pytest tests/test_a.py -k x{{i}}'))['text'])\nout[-1]"
    if where == "one script":
        run = await _play(_code(loop.format(12)), tools=tools, hooks=[_guard(guard)])
    elif where == "across rounds":
        run = await _play(*[_code(loop.format(2), f"c{i}") for i in range(1, 7)], tools=tools, hooks=[_guard(guard)])
    else:
        run = await _play(_code(loop.format(8)), _say("run_shell", "c2", command="pytest tests/test_a.py -k x1"), tools=tools,
                          hooks=[_guard(guard)])
        assert "oop guard" in run.text("c2")
    assert 0 < len(ran) < 8
    assert any("oop guard" in str(m.content) for m in run.messages if isinstance(m, ToolMessage))


async def test_a_good_command_in_a_script_ends_the_streak():
    ran: list[str] = []
    tools = {"shell:run_shell": _shell(lambda c: "exit_code=0" if "good" in c else FAILS, ran)}
    code = "for i in range(12):\n    await run_shell(command=f'pytest -k x{i}' if i % 4 else f'good {i}')"
    await _play(_code(code), tools=tools, hooks=[_guard(shell_loop_guard)])
    assert len(ran) == 12


# --- children ----------------------------------------------------------------------------------------------


async def _child(mode: str, parent_mode: str, allowed: set[str]) -> Model:
    """A child as the orchestrator builds it: its own profile, over a view of the parent's registry."""
    registry = ToolRegistry()
    for qname, made in _all_tools().items():
        registry.register(made, qname.split(":")[0])
    model = Model(_code("(await read_file(path='a'))['text']"), _code("await run_shell(command='ls')", "c2"))
    parent = Profile(AgentSpec(name="parent", tools=ToolConfig(core=tuple(CORE))))
    parent.code = CodeConfig(mode=parent_mode)  # type: ignore[arg-type]
    build_graph(Model(), InMemoryStore(), InMemorySaver(), registry=registry, profile=parent)
    child = Profile(AgentSpec(name="child", tools=ToolConfig(core=("fs:read_file", "shell:run_shell")),
                              compaction=CompactionConfig(enabled=False)))
    child.code = CodeConfig(mode=mode)  # type: ignore[arg-type]
    graph = build_graph(model, InMemoryStore(), InMemorySaver(), registry=registry.view(allowed), profile=child,
                        register_interrupt_runner=False)
    try:
        await graph.ainvoke({"messages": [HumanMessage("go")]}, {"configurable": {
            "thread_id": "c", "user_id": "u", "agent_id": "child", "scoped_skills": [], ASK_HUMAN_KEY: Human()}})
    finally:
        await runtime.close_pool()
    return model


async def test_child_code_reaches_only_the_childs_tools():
    model = await _child("only", "only", {"fs:read_file"})
    assert "async def run_shell" not in model.described("run_code") and "async def read_file(" in model.described("run_code")
    results = [str(m.content) for m in model.requests[-1] if isinstance(m, ToolMessage)]
    assert "text of a" in results[0] and "run_shell" in results[1] and "exit_code" not in results[1]


async def test_child_with_code_under_a_parent_without_it():
    """Each agent has its own setting: a child may have code when its parent does not, and the other way round."""
    assert "run_code" in (await _child("mixed", "off", {"fs:read_file"})).names()
    without = await _child("off", "only", {"fs:read_file"})
    assert without.names() == ["read_file", *META]


async def test_a_child_reads_its_setting_from_its_own_folder(monkeypatch, tmp_path):
    from ziro.code.config import load_code_config
    from ziro.core.agent_profiles import get_agent_profile, get_subagent_profile

    folder = Path(tmp_path / "home/agents/tester")
    folder.mkdir(parents=True)
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (folder / "settings.yaml").write_text("code:\n  mode: only\n", encoding="utf-8")
    assert load_code_config(get_subagent_profile("tester")).mode == "only"
    assert load_code_config(get_agent_profile("default")).mode == "off"


# --- stopping ----------------------------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell")
async def test_stop_ends_code_and_running_tools(tmp_path):
    """Stopping the turn ends the script and a shell it started."""
    from ziro.tools.shell import make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    shell = make_shell_tool(ShellConfig(enabled=True, workdir=str(tmp_path), timeout_s=60, background="never"))[0]
    code = "try:\n    await run_shell(command='echo $$ > pid; sleep 1; sleep 50; touch late')\nexcept Exception:\n    pass\n" \
           "await run_shell(command='touch after')"
    turn = asyncio.ensure_future(_play(_code(code), tools={"shell:run_shell": shell}))
    pid = tmp_path / "pid"
    for _ in range(400):
        if pid.exists() and pid.read_text().strip():
            break
        await asyncio.sleep(0.05)
    number = int(pid.read_text())
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    for _ in range(100):
        if not _alive(number):
            break
        await asyncio.sleep(0.05)
    assert not _alive(number) and not (tmp_path / "after").exists()


def _alive(pid: int) -> bool:
    import os

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_a_lost_lease_ends_the_run_and_is_no_result():
    from ziro.graph.approvals import OWNS_KEY
    from ziro.subagents.leases import LeaseLost

    answers = iter([True, True, False])
    with pytest.raises(LeaseLost):
        await _play(_code("await read_file(path='a')\nawait read_file(path='b')"), tools={"fs:read_file": _reader()},
                    conf={OWNS_KEY: lambda: next(answers, False)})


async def test_run_code_runs_again_after_a_crash_and_repeats_no_write():
    ran: list[str] = []
    cut_off = asyncio.Event()

    async def write(text: str) -> str:
        ran.append(text)
        if text == "2" and not cut_off.is_set():
            cut_off.set()
            await asyncio.sleep(60)
        return f"wrote {text}"

    code = "[(await write(text=str(i)))['text'][:7] for i in range(1, 4)]"
    model, config = Model(_code(code)), {"configurable": {"thread_id": "t", "user_id": "u", "agent_id": "p", ASK_HUMAN_KEY: Human()}}
    registry = ToolRegistry()
    registry.register(_tool(write, "write"), "fs_write")
    profile = Profile(AgentSpec(name="p", tools=ToolConfig(core=("fs_write:write",)), compaction=CompactionConfig(enabled=False)))
    profile.code = CodeConfig(mode="only")
    graph = build_graph(model, InMemoryStore(), InMemorySaver(), registry=registry, profile=profile)
    try:
        turn = asyncio.ensure_future(graph.ainvoke({"messages": [HumanMessage("go")]}, config))
        await cut_off.wait()
        turn.cancel()  # leaves the journal as the death of the process does: both calls read as started
        with pytest.raises(asyncio.CancelledError):
            await turn
        state = await graph.ainvoke(None, config)
    finally:
        await runtime.close_pool()
    (result,) = [m for m in state["messages"] if isinstance(m, ToolMessage)]
    assert ran == ["1", "2", "3"] and result.text.startswith('["wrote 1", "This ca", "wrote 3"]')


def test_the_name_is_reserved():
    from ziro.tools.namespaces import is_builtin_namespace

    assert "code:run_code" in REATTACH_TOOLS and is_builtin_namespace("code") and "code:run_code" in DIRECT_ONLY


@pytest.mark.parametrize("mode, inline", [("mixed", False), ("only", True)])
async def test_a_file_reference_is_no_call_of_an_unbound_tool(monkeypatch, tmp_path, mode, inline):
    """`@a.txt` is written into the thread as a read_file call, but not when the model has no such tool."""
    from ziro.fs.models import FsConfig
    from ziro.graph.refs_node import make_expand_refs_node
    from ziro.graph.state import REF_INLINE

    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    monkeypatch.setattr("ziro.fs.tools.WORKSPACE_ROOT", tmp_path)
    node = make_expand_refs_node(["fs:read_file"], FsConfig(), None, None, mode)  # type: ignore[arg-type]
    human = HumanMessage("see @a.txt", additional_kwargs={"ziro_refs": [{"rel": "a.txt", "kind": "text"}]})
    out = await node({"messages": [human]}, {"configurable": {ASK_HUMAN_KEY: Human()}})  # type: ignore[typeddict-item]
    messages = out["messages"]
    assert isinstance(messages, list) and "hello" in str(messages[-1].content)
    assert bool(messages[-1].additional_kwargs.get(REF_INLINE)) is inline


async def test_a_queue_worker_closes_the_interpreter(monkeypatch):
    from ziro.queue.models import QueueConfig
    from ziro.queue.worker import JobRegistry, WorkerPool

    closed: list[str] = []

    async def close() -> None:
        closed.append("closed")

    monkeypatch.setattr("ziro.code.runtime.close_pool", close)
    store = InMemoryStore()
    for end in ("drain", "stop"):
        pool = WorkerPool(QueueConfig(enabled=True), JobRegistry(store), store=store, checkpointer=InMemorySaver())
        await pool.start("u")
        await getattr(pool, end)()
        await pool.stop()
    assert len(closed) >= 2


