"""A real ``TurnRunner`` turn with a spawned child that dies with ``os._exit(1)`` (F45 6.4 crash tests).

Same shape as ``resume_crash_driver``: the test starts ``python tests/recovery_crash_driver.py <case>`` in a
subprocess, then reopens the same sqlite DBs and thread with ``runner_for`` in the test process and calls
``resume_pending``. The parent spawns the ``worker`` child; the child's model calls ``child_action``.
Files under ``ZIRO_CRASH_DIR``: ``runs.log`` (one line per tool body entry), ``prompts.jsonl``.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import cast

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool

from ziro.graph.approvals import consume
from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse
from ziro.permissions.models import PermissionPolicy
from ziro.profiles.spec_profile import SpecProfile
from ziro.runtime.runner import TurnRunner
from ziro.spec import AgentSpec, ToolConfig
from ziro.subagents.models import SpawnPolicy

THREAD = "recovery-relaunch"
PROMPT = "delegate this"
CRASH_DIR = "ZIRO_CRASH_DIR"
# case -> (child tool calls, background spawn, where the process dies, interactive)
#   prompt: the child's 1st permission prompt     tool: inside the child's 2nd call
#   bgprompt: as prompt, for a background child   hold: blocks (until a file exists) in the prompt instead
#   escalate: a foreground child that outlives the spawn timeout (the turn gets its handle), then the process dies
CASES = {
    "escalate": (["slow"], False, "escalate", True),
    "prompt": (["one"], False, "prompt", False),
    "tool": (["first", "second"], False, "tool:second", False),
    "bgprompt": (["one"], True, "prompt", True),
    "hold": (["one"], False, "hold", False),
}


def _dir() -> Path:
    return Path(os.environ[CRASH_DIR])


def _log(name: str, line: str) -> None:
    with open(_dir() / name, "a", encoding="utf-8") as stream:
        stream.write(line + "\n")


@tool
def child_action(label: str) -> str:
    """Record a side effect; die here for the case's call."""
    _log("runs.log", f"started:{label}")
    if label == "slow" and os.environ.get("ZIRO_CRASH_CASE") == "escalate":
        time.sleep(6)  # past the spawn timeout, after the turn got its handle
        os._exit(1)
    if os.environ.get("ZIRO_CRASH_CASE") and CASES[os.environ["ZIRO_CRASH_CASE"]][2] == f"tool:{label}":
        os._exit(1)
    return f"result:{label}"


class _Model:
    def bind_tools(self, *_a, **_k):
        return self

    def with_retry(self, *_a, **_k):
        return self

    async def ainvoke(self, messages, *_a, **_k):
        return self.invoke(messages)


class ParentModel(_Model):
    """Round one: spawn the worker; once its result is in, the final reply."""

    def __init__(self, case: str) -> None:
        self.case = case

    def invoke(self, messages, *_a, **_k):
        if any(isinstance(m, ToolMessage) for m in messages):
            return AIMessage("completed")
        background = CASES[self.case][1]
        return AIMessage("", id="parent-round", tool_calls=[{
            "name": "spawn_subagent", "id": "spawn-1", "type": "tool_call",
            "args": {"agent_id": "worker", "task": "run the action", "background": background}}])


class ChildModel(_Model):
    def invoke(self, messages, *_a, **_k):
        if any(isinstance(m, ToolMessage) for m in messages):
            return AIMessage("child done")
        labels = CASES[os.environ.get("ZIRO_CRASH_CASE", "prompt")][0]
        return AIMessage("", id="child-round", tool_calls=[
            {"name": "child_action", "args": {"label": x}, "id": f"child-call-{i}", "type": "tool_call"}
            for i, x in enumerate(labels)])


def install(patch=None, setenv=None) -> None:
    """The child's model and the interactive extras, for this process.

    Pytest callers pass ``monkeypatch.setattr`` and a restorable ``setenv`` so the fakes do not leak
    into later tests in the same worker; the subprocess ``__main__`` path uses the bare defaults.
    """
    import ziro.core.config as config
    import ziro.plugins.autoupdate as autoupdate
    import ziro.runtime.runner as runner

    async def no_title(*_a, **_k) -> None:
        return None

    patch = patch or (lambda obj, name, value: setattr(obj, name, value))
    patch(config, "get_llm", lambda *_a, **_k: ChildModel())
    patch(autoupdate, "schedule_auto_update", lambda **_k: None)
    patch(runner, "maybe_title_thread", no_title)
    (setenv or os.environ.setdefault)("OPENROUTER_API_KEY", "sk-test")


def runner_for(case: str) -> TurnRunner:
    worker = AgentSpec(
        name="worker", description="does the action", tools=ToolConfig(core=(child_action,)),
        permissions=PermissionPolicy(ask=[] if case == "escalate" else ["custom:child_action"]),
    )
    spec = AgentSpec(
        name="recovery-test",
        tools=ToolConfig(core=(child_action, "subagent:spawn_subagent", "subagent:read_subagent")),
        agents=(worker,),
        subagents=SpawnPolicy(timeout_s=1.0) if case == "escalate" else None,  # only that case needs a short timeout
    )
    return TurnRunner(
        "user", agent=None, thread_id=THREAD, interactive=CASES[case][3], profile=SpecProfile(spec),
        llm=cast(BaseChatModel, ParentModel(case)),
    )


async def _child(case: str) -> None:
    where = CASES[case][2]
    asked = 0

    def render(request: InterruptRequest) -> InterruptResponse:
        nonlocal asked
        asked += 1
        _log("prompts.jsonl", json.dumps({"kind": request.kind.value, "reason": request.reason}))
        if where == "prompt":
            os._exit(1)
        if where == "hold":
            while not (_dir() / "release").exists():
                time.sleep(0.05)
        return InterruptResponse(action="allow", source="human")

    runner = runner_for(case)
    async with runner.session():
        consumer = asyncio.create_task(consume(runner.queue, render))
        while runner.queue.consumers == 0:
            await asyncio.sleep(0)
        await runner.run_turn(HumanMessage(PROMPT), renderer=render)
        if CASES[case][1] or where == "escalate":  # a background child outlives the turn and kills the process
            await asyncio.sleep(30)
        consumer.cancel()
    sys.exit(0 if where == "hold" else 3)  # every other case was supposed to die


if __name__ == "__main__":
    os.environ["ZIRO_CRASH_CASE"] = sys.argv[1]
    install()
    asyncio.run(_child(sys.argv[1]))
