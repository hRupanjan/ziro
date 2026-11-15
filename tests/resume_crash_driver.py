"""A real ``TurnRunner`` turn that dies with ``os._exit(1)`` at a named point (F45 4.5 crash tests).

The test process starts ``python tests/resume_crash_driver.py <case>`` in a subprocess, then reopens the
same sqlite DBs and thread with ``runner_for`` and calls ``resume_pending``. Every file the child writes
lives under ``ZIRO_CRASH_DIR``: ``runs.log`` (one line per tool body entry) and ``prompts.jsonl``.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import cast

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool

from ziro.graph.interrupts import InterruptRequest, InterruptResponse
from ziro.permissions.models import PermissionPolicy
from ziro.profiles.spec_profile import SpecProfile
from ziro.runtime.runner import TurnRunner
from ziro.spec import AgentSpec, ToolConfig

THREAD = "crash-relaunch"
PROMPT = "keep this prompt"
CRASH_DIR = "ZIRO_CRASH_DIR"
# case -> (calls of the one round, the prompt the child dies in the 1st/2nd time it is asked)
CASES = {
    "prompt": (["one"], 1),
    "multi": (["first", "second"], 2),
    "tool": (["run"], None),
    "question": (None, 1),
}


def _dir() -> Path:
    return Path(os.environ[CRASH_DIR])


def _log(name: str, line: str) -> None:
    with open(_dir() / name, "a", encoding="utf-8") as stream:
        stream.write(line + "\n")


@tool
def crash_action(label: str) -> str:
    """Record a side effect; die here when the case is ``tool``."""
    _log("runs.log", f"started:{label}")
    if os.environ.get("ZIRO_CRASH_CASE") == "tool":
        os._exit(1)
    return f"result:{label}"


class Model:
    """Round one: the case's tool calls; once a tool result is in, the final reply."""

    def __init__(self, case: str) -> None:
        self.case = case

    def bind_tools(self, *_a, **_k):
        return self

    def with_retry(self, *_a, **_k):
        return self

    def invoke(self, messages, *_a, **_k):
        if any(isinstance(m, ToolMessage) for m in messages):
            return AIMessage("completed")
        labels = CASES[self.case][0]
        if labels is None:
            calls = [("ask_user_question", {"questions": [{
                "header": "detail", "question": "Which detail?", "options": [{"label": "A"}, {"label": "B"}]}]})]
        else:
            calls = [("crash_action", {"label": x}) for x in labels]
        return AIMessage("", id="round", tool_calls=[
            {"name": n, "args": a, "id": f"call-{i}", "type": "tool_call"} for i, (n, a) in enumerate(calls)
        ])

    async def ainvoke(self, messages, *_a, **_k):
        return self.invoke(messages)


def runner_for(case: str) -> TurnRunner:
    asks = ["custom:crash_action"] if case in ("prompt", "multi") else []
    spec = AgentSpec(
        name="resume-test",
        tools=ToolConfig(core=(crash_action, "clarify:ask_user_question")),
        permissions=PermissionPolicy(ask=asks),
    )
    return TurnRunner(
        "user", agent=None, thread_id=THREAD, interactive=False, profile=SpecProfile(spec), llm=cast(BaseChatModel, Model(case))
    )


async def _child(case: str) -> None:
    die_at = CASES[case][1]
    asked = 0

    def render(request: InterruptRequest) -> InterruptResponse:
        nonlocal asked
        asked += 1
        _log("prompts.jsonl", json.dumps({"kind": request.kind.value, "payload": request.payload}))
        if asked == die_at:
            os._exit(1)
        return InterruptResponse(action="allow", source="human")

    runner = runner_for(case)
    async with runner.session():
        await runner.run_turn(HumanMessage(PROMPT), renderer=render)
    sys.exit(3)  # the turn was supposed to die


if __name__ == "__main__":
    os.environ["ZIRO_CRASH_CASE"] = sys.argv[1]
    asyncio.run(_child(sys.argv[1]))
