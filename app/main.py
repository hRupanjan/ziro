import argparse
import asyncio
import uuid

from langchain_core.runnables import RunnableConfig
from langgraph.types import Command
from rich.console import Console
from rich.markdown import Markdown

from app.graph.graph import build_graph
from app.graph.interrupts import InterruptRequest, render_interactive
from app.graph.state import extract_text
from app.io.attachments import build_human_message, parse_attachments
from app.core.agent_profiles import select_profile
from app.core.config import OPENROUTER_MODEL, get_agent_llm, get_langfuse_handler
from app.memory.checkpointer import get_checkpointer
from app.memory.store import get_store
from app.tools.bootstrap import build_local_registry, ingest_mcp_tools
from app.tools.mcp_client import build_mcp_tools


async def chat(
    user_id: str,
    thread_id: str | None = None,
    agent: str | None = None,
    attach: list[str] | None = None,
) -> None:
    profile = select_profile(agent, interactive=True)
    thread_id = thread_id or f"{user_id}_{profile.agent_id}_{uuid.uuid4().hex[:8]}"
    langfuse_handler = get_langfuse_handler()
    console = Console()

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

    llm = get_agent_llm(profile)
    attach_cfg = profile.load_attachment_config()
    active_model = profile.model or OPENROUTER_MODEL  # same precedence as get_agent_llm

    async with get_checkpointer() as checkpointer:
        with get_store() as store:
            # Build unified registry: local tools + MCP tools (graceful on server failure).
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

            print(
                f"DeepAgent | agent={profile.agent_id} | model={profile.model or 'env default'} "
                f"| user={user_id} | session={thread_id}"
            )
            print(
                f"Resume:  python -m app.main --user {user_id} "
                f"--agent {profile.agent_id} --thread {thread_id}"
            )
            if attach_cfg.enabled:
                print(
                    "Images: type  /img <path>  anywhere in your message  "
                    "(e.g. /img C:\\screenshot.png what's in this?)\n"
                    "        or start with  --attach <path>  for the first turn only."
                )
            print("Type 'exit' to quit.\n")

            while True:
                try:
                    user_input = console.input("[bold green]You:[/bold green] ").strip()
                except (EOFError, KeyboardInterrupt):
                    print("\nGoodbye.")
                    break

                if user_input.lower() in ("exit", "quit"):
                    print("Goodbye.")
                    break

                # F04: build the (possibly multimodal) human turn from text + attachments.
                clean_text, inline_paths = parse_attachments(user_input)
                paths = (attach or []) + inline_paths
                attach = None  # one-shot --attach applies to the first turn only
                # Allow a line that is only attachments (text empty, paths present).
                if not clean_text and not paths:
                    continue

                human = build_human_message(clean_text, paths, active_model, attach_cfg)
                # Show which images were actually attached so the user has confirmation.
                if paths and isinstance(human.content, list):
                    img_count = sum(1 for b in human.content if isinstance(b, dict) and b.get("type") == "image_url")
                    if img_count:
                        console.print(f"[dim]  ↳ {img_count} image(s) attached[/dim]")
                # F02: interrupt-aware resume loop — a node may call interrupt() and
                # pause the graph (HITL — plan 06/07). Catch __interrupt__ BEFORE
                # rendering the tail so a pause is never mistaken for a blank agent
                # turn, render each request, and resume the SAME thread with
                # Command(resume=...).
                invoke_input: "dict | Command" = {"messages": [human]}
                while True:
                    result = await graph.ainvoke(invoke_input, config=config)
                    interrupts = result.get("__interrupt__")
                    if not interrupts:
                        break
                    resume_map = {}
                    for intr in interrupts:
                        req = InterruptRequest(**intr.value)
                        resp = render_interactive(req, console)
                        resume_map[intr.id] = resp.model_dump()
                    invoke_input = Command(resume=resume_map)

                last_message = result["messages"][-1]
                console.print("\n[bold cyan]Agent:[/bold cyan]")
                console.print(Markdown(extract_text(last_message.content)))
                console.print()


def main() -> None:
    parser = argparse.ArgumentParser(description="DeepAgent — LangGraph conversational agent")
    parser.add_argument("--user", required=True, help="User ID (scopes long-term memory)")
    parser.add_argument("--thread", default=None, help="Thread ID to resume a previous session")
    parser.add_argument(
        "--agent",
        default=None,
        help="Agent ID to run. Omit to pick interactively (multi-agent mode).",
    )
    parser.add_argument(
        "--attach",
        action="append",
        default=None,
        help="Path to an image to attach to the FIRST message (repeatable).",
    )
    args = parser.parse_args()
    try:
        asyncio.run(
            chat(
                user_id=args.user,
                thread_id=args.thread,
                agent=args.agent,
                attach=args.attach,
            )
        )
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
