# packages/ziro-core/src/ziro/graph/refs_node.py
"""``expand_refs``: turn the latest user message's non-media ``@`` refs into a
synthetic ``read_file`` / ``glob_files`` call pair before the model's first
step, so the model sees the files exactly as if it had read them itself (same
confinement, deny, gitignore, size caps, truncation notes).

User-initiated, so no HITL prompt and no tool hooks; a ``deny`` permission
still refuses. An agent without ``fs`` tools gets the same text inlined in a
tagged user-role message (a tool call to an unbound tool breaks Anthropic)."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Collection
from typing import Protocol, TypedDict

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool

from ziro.code.config import CodeMode, turn_mode
from ziro.fs.models import FsConfig
from ziro.graph.state import REF_EXPAND, REF_INLINE, AgentState, is_turn_boundary_human
from ziro.io.attachments import AttachmentConfig
from ziro.io.media import is_media_block
from ziro.permissions.models import PermissionPolicy

class ExpandRefsNode(Protocol):
    # Named params: LangGraph's add_node overloads match on `state` / `config`.
    def __call__(self, state: AgentState, config: RunnableConfig) -> Awaitable[dict[str, object]]: ...


class _Call(TypedDict):
    name: str
    args: dict[str, str]
    id: str
    type: str


def _denied(policy: PermissionPolicy | None, qname: str) -> bool:
    if policy is None:
        return False
    from ziro.permissions.policy import evaluate

    return evaluate(policy, qname, "local", set(), set()).action == "deny"


def _tool_args(ref: dict[str, str]) -> tuple[str, dict[str, str]]:
    if ref["kind"] == "dir":
        return "glob_files", {"pattern": "**/*", "path": ref["rel"]}
    return "read_file", {"path": ref["rel"]}


def make_expand_refs_node(
    core_tools: Collection[str],
    fs_cfg: FsConfig,
    permission_policy: PermissionPolicy | None,
    attach_cfg: AttachmentConfig | None = None,
    code_mode: CodeMode = "off",
) -> ExpandRefsNode:
    """``core_tools``: qualified names the agent node always binds. With the
    thread's ``active_tools`` they decide whether the model was given the tools
    a synthetic call would name."""
    from ziro.fs.tools import make_fs_tools

    fs_tools: dict[str, BaseTool] = {t.name: t for t in make_fs_tools(fs_cfg, attach_cfg)}
    core = frozenset(core_tools)

    async def expand_refs(state: AgentState, config: RunnableConfig) -> dict[str, object]:
        human = next(
            (m for m in reversed(state["messages"])
             if getattr(m, "type", None) == "human" and is_turn_boundary_human(m)),
            None,
        )
        if human is None:
            return {}
        ak = human.additional_kwargs or {}
        if ak.get("ziro_refs_expanded"):
            return {}
        refs: list[dict[str, str]] = list(ak.get("ziro_refs") or [])
        parse_notices: list[str] = list(ak.get("ziro_notices") or [])
        media = [
            str(b["ziro_name"])
            for b in (human.content if isinstance(human.content, list) else [])
            if isinstance(b, dict) and is_media_block(b)
        ]
        if not refs and not parse_notices and not media:
            return {}

        notices: list[str] = []
        calls: list[_Call] = []
        for ref in refs:
            name, args = _tool_args(ref)
            if _denied(permission_policy, f"fs:{name}"):
                notices.append(f"{ref['rel']} not read: {name} is denied for this agent")
                continue
            calls.append({"name": name, "args": args, "id": f"ref_{uuid.uuid4().hex[:12]}",
                          "type": "tool_call"})

        out: list[BaseMessage] = [
            human.model_copy(update={"additional_kwargs": {**ak, "ziro_refs_expanded": True}})
        ]
        results: list[str] = []
        for call in calls:
            res = await fs_tools[call["name"]].ainvoke(dict(call), config)
            results.append(str(res.content if isinstance(res, ToolMessage) else res))
        bound = core | set(state.get("active_tools") or [])
        if turn_mode(code_mode, config["configurable"]) == "only":
            bound = frozenset()  # fs tools are called from code there
        if calls and all(f"fs:{c['name']}" in bound for c in calls):
            out.append(AIMessage(content="", tool_calls=[dict(c) for c in calls],
                         additional_kwargs={REF_EXPAND: True}))
            out += [ToolMessage(r, tool_call_id=c["id"], name=c["name"])
                    for c, r in zip(calls, results)]
        elif calls:
            body = "\n\n".join(f"Contents of @{c['args']['path']}:\n{r}"
                               for c, r in zip(calls, results))
            out.append(HumanMessage(content=body, additional_kwargs={REF_INLINE: True}))

        names = [c["args"]["path"] for c in calls] + media
        head = [f"attached: {', '.join(names)}"] if names else []
        return {
            "messages": out,
            "turn_notices": list(state.get("turn_notices") or []) + head + notices + parse_notices,
        }

    return expand_refs
