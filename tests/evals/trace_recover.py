"""Recover a normalized Trajectory from a completed TUI run.

Layer 2 of the harness. `normalize_messages` is a pure function over a
LangChain message list; `recover_trajectory` is the thin I/O wrapper that reads
that list back from the durable checkpointer by thread id."""

from __future__ import annotations

import re

from cascade import Trajectory
from ziro.code.config import CODE_CALLS, RUN_CODE
from ziro.graph.state import is_synthetic_human
from ziro.memory.checkpointer import get_checkpointer

# A tool arg pointing into a skill dir (running skills/pdf/scripts/x.py). Only
# path-like args count: free text (write_file content, a grep pattern) that
# merely mentions skills/<id>/ is not use of the skill.
_SKILL_PATH = re.compile(r"\bskills[/\\]+([\w-]+)[/\\]")
_PATH_ARGS = ("path", "command", "cwd")
# Discovery, not action: their args are queries and names, not the work done.
_NOT_ACTIONS = {"search_skills", "search_tools", "load_skill_ref", "load_tools"}
# What search_skills returns: full SKILL.md bodies (frontmatter first) plus an
# "Available references for 'id'" footer per matched skill.
_SURFACED = re.compile(r"(?m)^---\s*\nname:\s*([\w-]+)|Available references for '([\w-]+)'")
# load_skill_ref's decline strings (ziro/rag/retriever.py). A call that got one
# of these did not use the skill: seen live, load_skill_ref(skill_name="memory")
# fumbling a memory recall where no such skill exists.
_LOAD_FAILED = re.compile(r"Invalid |Skill '|File '.*' not found in skill|Error reading file:")


def normalize_messages(messages: list) -> Trajectory:
    tool_names: list[str] = []
    final_reply = ""
    used: set[str] = set()
    surfaced: set[str] = set()
    # ToolMessage.name is not always set (seen None live), so find a
    # search_skills result by the id of the call that produced it.
    search_ids: set[str] = set()
    loads: dict[str, str] = {}  # load_skill_ref call id -> skill_name
    actions: list[str] = []
    for m in messages:
        calls = getattr(m, "tool_calls", None) or []
        for c in calls:
            name = c.get("name") if isinstance(c, dict) else getattr(c, "name", None)
            args = (c.get("args") if isinstance(c, dict) else getattr(c, "args", None)) or {}
            if name == RUN_CODE:
                continue  # the calls its script made count instead, so all `code` arms are scored alike
            if name:
                tool_names.append(name)
            call_id = c.get("id") if isinstance(c, dict) else getattr(c, "id", None)
            if name == "search_skills" and call_id:
                search_ids.add(call_id)
            if name == "load_skill_ref" and args.get("skill_name") and call_id:
                loads[call_id] = args["skill_name"]
            for key in _PATH_ARGS:
                if isinstance(args.get(key), str):
                    used.update(_SKILL_PATH.findall(args[key]))
            if name not in _NOT_ACTIONS:
                actions.extend(v for v in args.values() if isinstance(v, str))
        for made in (getattr(m, "additional_kwargs", None) or {}).get(CODE_CALLS) or []:
            name = made["name"].rpartition(":")[2]  # goldens have the names the model is offered
            tool_names.append(name)
            # shortcut: the saved arguments are cut at 200 characters, use the journal when a golden needs more
            used.update(_SKILL_PATH.findall(made["args"]) if name == "run_shell" else ())
            actions.append(made["args"])
        content = getattr(m, "content", None)
        tcid = getattr(m, "tool_call_id", None) if getattr(m, "type", None) == "tool" else None
        if tcid in search_ids:
            surfaced.update(a or b for a, b in _SURFACED.findall(str(content)))
        elif tcid in loads and not _LOAD_FAILED.match(str(content)):
            used.add(loads[tcid])
        if (
            isinstance(content, str)
            and content.strip()
            and not calls
            and getattr(m, "type", None) == "ai"
        ):
            final_reply = content
    return Trajectory(tool_names, final_reply, used, surfaced, "\n".join(actions))


def split_turns(messages: list) -> list[list]:
    """Split a thread's messages into per-turn slices on HumanMessage boundaries.

    Each user message opens a turn; its slice runs to the next user message.
    Graph-injected user-role messages (a tool's media re-attached, a re-prompt nudge)
    stay in the current turn. Messages before the first HumanMessage (system
    preamble) join the first turn."""
    turns: list[list] = []
    seen_human = False
    for m in messages:
        if getattr(m, "type", None) == "human" and not is_synthetic_human(m):
            if seen_human:
                # Subsequent human messages open new turns
                turns.append([m])
            else:
                # First human message joins with any preamble
                if not turns:
                    turns.append([m])
                else:
                    turns[-1].append(m)
                seen_human = True
        else:
            if not turns:
                turns.append([m])
            else:
                turns[-1].append(m)
    return turns


async def recover_trajectory(thread_id: str) -> Trajectory | None:
    async with get_checkpointer() as cp:
        snap = await cp.aget({"configurable": {"thread_id": thread_id}})
    if not snap:
        return None
    values = snap.get("channel_values", {})
    if "messages" not in values:
        raise KeyError(
            f"no 'messages' channel in checkpoint for {thread_id}; "
            f"keys were {sorted(values)}"
        )
    return normalize_messages(values["messages"])


async def recover_turns(thread_id: str) -> list[Trajectory] | None:
    async with get_checkpointer() as cp:
        snap = await cp.aget({"configurable": {"thread_id": thread_id}})
    if not snap:
        return None
    values = snap.get("channel_values", {})
    if "messages" not in values:
        raise KeyError(
            f"no 'messages' channel in checkpoint for {thread_id}; "
            f"keys were {sorted(values)}"
        )
    return [normalize_messages(s) for s in split_turns(values["messages"])]
