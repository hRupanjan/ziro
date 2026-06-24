"""Single-shot agent invocation — designed for programmatic / LLM-driven use.

Usage:
    python -m app.cli.chat_once --user <USER_ID> --message <MESSAGE>
    python -m app.cli.chat_once --user <USER_ID> --thread <THREAD_ID> --message <MESSAGE>

Exits with code 0 on success, 1 on error.
Stdout: one JSON line:
    {
        "thread_id": "...",
        "reply": "...",
        "guardrail_blocked": false,
        "guardrail_reason": null,
        "guardrail_category": null
    }
Stderr: logs / errors (do not parse).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid

from langchain_core.runnables import RunnableConfig
from langgraph.types import Command

from app.graph.graph import build_graph
from app.graph.interrupts import (
    MAX_INTERRUPT_ROUNDS,
    InterruptRequest,
    render_non_interactive,
)
from app.graph.state import extract_text
from app.io.attachments import build_human_message, parse_attachments
from app.core.agent_profiles import select_profile
from app.core.config import OPENROUTER_MODEL, get_agent_llm, get_langfuse_handler
from app.memory.checkpointer import get_checkpointer
from app.memory.store import get_store
from app.tools.bootstrap import build_local_registry, ingest_mcp_tools
from app.tools.mcp_client import build_mcp_tools


async def run(
    user_id: str,
    message: str,
    thread_id: str | None,
    agent: str | None = None,
    attach: list[str] | None = None,
) -> dict:
    # F14: share the SAME command registry the interactive loop uses so the two
    # entry points cannot drift. Single-shot honours the session-control prefixes
    # (`/agent`, `/model`, `/thread`) that map to flags; interactive-only commands
    # (`/help`, `/img`, `/clear`, `/save`, `/quit`) are reported as unsupported.
    from app.commands.builtins import register_builtins
    from app.commands.registry import CommandRegistry

    _cmd_registry = CommandRegistry()
    register_builtins(_cmd_registry)
    model_override: str | None = None
    if message.startswith("/"):
        name, _, rest = message[1:].partition(" ")
        cmd = _cmd_registry.get(name.strip().lower())
        if cmd is None:
            return {"error": f"unknown command: /{name}", "thread_id": thread_id}
        if cmd.interactive_only or cmd.name in ("help", "clear", "save", "quit"):
            return {
                "error": f"/{cmd.name} is interactive-only (not supported in single-shot)",
                "thread_id": thread_id,
            }
        # Session-control prefixes apply to THIS message, then the rest runs.
        if cmd.name == "agent":
            override, _, rest = rest.partition(" ")
            agent = override.strip() or agent
        elif cmd.name == "thread":
            override, _, rest = rest.partition(" ")
            thread_id = override.strip() or thread_id
        elif cmd.name == "model":
            override, _, rest = rest.partition(" ")
            model_override = override.strip() or None
        message = rest.strip()

    profile = select_profile(agent, interactive=False)
    thread_id = thread_id or f"{user_id}_{profile.agent_id}_{uuid.uuid4().hex[:8]}"
    langfuse_handler = get_langfuse_handler()

    config: RunnableConfig = {
        "configurable": {
            "thread_id": thread_id,
            "user_id": user_id,
            "agent_id": profile.agent_id,
        },
    }
    if langfuse_handler:
        config["callbacks"] = [langfuse_handler]
        config["metadata"] = {
            "langfuse_user_id": user_id,
            "langfuse_session_id": thread_id,
        }

    if model_override:
        # /model prefix: build the override llm with the correct output budget.
        from app.compaction.window import resolve_output_budget
        from app.core.config import get_llm

        max_out = resolve_output_budget(model_override, profile.load_compaction_config())
        llm = get_llm(model_override, max_tokens=max_out)
    else:
        llm = get_agent_llm(profile)

    async with get_checkpointer() as checkpointer:
        with get_store() as store:
            registry = build_local_registry(store, profile=profile)
            mcp_tools = await build_mcp_tools(profile.load_mcp_config())
            ingest_mcp_tools(registry, mcp_tools)

            # F09: register spawn_subagent (+ siblings) in a second pass, late-binding
            # a SpawnContext that can reach the shared deps the orchestrator needs.
            from app.subagents.orchestrator import SpawnContext
            from app.tools.bootstrap import register_subagent_tools
            spawn_ctx = SpawnContext(
                llm=llm, store=store, checkpointer=checkpointer, registry=registry,
                parent_core=list(profile.load_tool_policy().get("core_tools", [])),
            )
            register_subagent_tools(registry, spawn_ctx, profile)

            graph = build_graph(llm, store, checkpointer, registry=registry, profile=profile)

            # F04: build the (possibly multimodal) human turn from text + attachments.
            clean_text, inline_paths = parse_attachments(message)
            paths = (attach or []) + inline_paths
            active_model = model_override or profile.model or OPENROUTER_MODEL
            human = build_human_message(
                clean_text, paths, active_model, profile.load_attachment_config()
            )
            # F02: non-interactive resume loop — no human is present, so each interrupt
            # (HITL — plan 06/07) is resolved by the fail-closed default (permission
            # → deny, handoff → __queue__) via render_non_interactive. The loop is
            # bounded by MAX_INTERRUPT_ROUNDS so a node that re-interrupts on a
            # denied action can never hang automation; the JSON surfaces every
            # auto-resolved interrupt so the caller knows a human follow-up is owed.
            invoke_input: "dict | Command" = {"messages": [human]}
            interrupt_log: list[dict] = []
            result: dict = {}
            for _ in range(MAX_INTERRUPT_ROUNDS):
                result = await graph.ainvoke(invoke_input, config=config)
                interrupts = result.get("__interrupt__")
                if not interrupts:
                    break
                resume_map = {}
                for intr in interrupts:
                    req = InterruptRequest(**intr.value)
                    resp = render_non_interactive(req)
                    interrupt_log.append(
                        {
                            "kind": req.kind.value,
                            "reason": req.reason,
                            "action": resp.action,
                            "source": resp.source,
                        }
                    )
                    resume_map[intr.id] = resp.model_dump()
                invoke_input = Command(resume=resume_map)

    last = result["messages"][-1]
    return {
        "thread_id": thread_id,
        "agent_id": profile.agent_id,
        "reply": extract_text(last.content),
        "guardrail_blocked": result.get("guardrail_blocked", False),
        "guardrail_reason": result.get("guardrail_reason") or None,
        "guardrail_category": result.get("guardrail_category") or None,
        # HITL (F02): additive keys — existing parsers ignore them.
        "interrupted": bool(interrupt_log),  # were any interrupts auto-resolved?
        "interrupts": interrupt_log,         # [{kind, reason, action, source}, ...]
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="DeepAgent — single-shot LLM-operable invocation"
    )
    parser.add_argument("--user", required=True, help="User ID (scopes long-term memory)")
    parser.add_argument("--thread", default=None, help="Thread ID to resume a previous session")
    parser.add_argument("--message", required=True, help="Message to send to the agent")
    parser.add_argument(
        "--agent",
        default=None,
        help="Agent ID to run (multi-agent mode). Defaults to the manifest default.",
    )
    parser.add_argument(
        "--attach",
        action="append",
        default=None,
        help="Path to an image to attach to the message (repeatable).",
    )
    args = parser.parse_args()

    try:
        output = asyncio.run(
            run(
                user_id=args.user,
                message=args.message,
                thread_id=args.thread,
                agent=args.agent,
                attach=args.attach,
            )
        )
        print(json.dumps(output, ensure_ascii=False))
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
