"""Replay ideal-conversation User turns through the agent, scenario by scenario.

For each tmp/<SCENARIO>.json file, this feeds every User turn (in order) into the
agent on its own thread/session, captures the bot's reply, and writes a side-by-side
transcript (ideal AI turn vs. bot reply) to tmp/bot_runs/<SCENARIO>.json for auditing.

Langfuse: each scenario is one session (session id = thread id). user id = bot-user.

Usage (run with the project venv):
    .venv\\Scripts\\python.exe run_scenarios.py
    .venv\\Scripts\\python.exe run_scenarios.py --only S001
    .venv\\Scripts\\python.exe run_scenarios.py --pattern "tmp/S*.json" --prefix bot-test --start 1

Exit code 0 on success, 1 on error. Progress + a summary go to stdout.
"""

from __future__ import annotations

import argparse
import asyncio
import glob
import json
import os
import sys
import traceback

from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig

from ziro.graph.graph import build_graph
from ziro.graph.state import collect_turn_reply, extract_text
from ziro.core.config import get_langfuse_handler, get_llm
from ziro.memory.checkpointer import get_checkpointer
from ziro.memory.extract import drain_extractions
from ziro.memory.store import get_store
from ziro.tools.bootstrap import build_local_registry, ingest_mcp_tools
from ziro.tools.mcp_client import build_mcp_tools


def _user_turns(conv: list[dict]) -> list[dict]:
    """Return User turns in order; accepts 'User'/'user' speaker labels."""
    out = []
    for t in conv:
        spk = str(t.get("speaker", t.get("role", ""))).lower()
        if spk == "user":
            out.append(t)
    return out


def _ideal_ai_after(conv: list[dict], user_turn_no: int) -> str:
    """The ideal AI text that follows the given user turn number, if any."""
    for t in conv:
        spk = str(t.get("speaker", t.get("role", ""))).lower()
        if spk == "ai" and int(t.get("turn", -1)) == user_turn_no + 1:
            return t.get("text", "")
    return ""


async def run_scenario(graph, langfuse_handler, scenario_path: str, session_id: str,
                       user_id: str, outdir: str) -> dict:
    from ziro.core.paths import resolve_workspace_root

    data = json.load(open(scenario_path, encoding="utf-8"))
    conv = data.get("conversation", [])
    sid = data.get("scenario_id", os.path.basename(scenario_path))

    transcript: list[dict[str, object]] = []
    for ut in _user_turns(conv):
        user_text = ut.get("text", "")
        turn_no = int(ut.get("turn", len(transcript) * 2 + 1))

        config: RunnableConfig = {
            "configurable": {
                "thread_id": session_id,
                "user_id": user_id,
                "workspace": str(resolve_workspace_root()),
            },
        }
        if langfuse_handler:
            config["callbacks"] = [langfuse_handler]
            config["metadata"] = {
                "langfuse_user_id": user_id,
                "langfuse_session_id": session_id,
                "scenario_id": sid,
                "turn": str(turn_no),
            }

        result = await graph.ainvoke(
            {"messages": [HumanMessage(content=user_text)], "turn_notices": [], "steers_delivered": []}, config=config
        )
        blocked = result.get("guardrail_blocked", False)
        reply = (
            extract_text(result["messages"][-1].content)
            if blocked
            else collect_turn_reply(result["messages"])
        )

        transcript.append({
            "turn": turn_no,
            "user": user_text,
            "ideal_ai": _ideal_ai_after(conv, turn_no),
            "bot_reply": reply,
            "guardrail_blocked": blocked,
        })
        print(f"  [{sid}] turn {turn_no} -> {len(reply)} chars"
              + (" [BLOCKED]" if blocked else ""), flush=True)

    os.makedirs(outdir, exist_ok=True)
    out_path = os.path.join(outdir, f"{sid}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({
            "scenario_id": sid,
            "session_id": session_id,
            "user_id": user_id,
            "primary_block": data.get("primary_block"),
            "secondary_block": data.get("secondary_block"),
            "transcript": transcript,
        }, f, ensure_ascii=False, indent=2)
    print(f"  [{sid}] wrote {out_path}", flush=True)
    return {"scenario_id": sid, "session_id": session_id, "turns": len(transcript),
            "out_path": out_path}


async def run(pattern: str, only: str | None, prefix: str, start: int,
              user_id: str, outdir: str) -> list[dict]:
    files = sorted(glob.glob(pattern))
    if only:
        files = [f for f in files if only.lower() in os.path.basename(f).lower()]
    if not files:
        print(f"No scenario files matched: {pattern} (only={only})", file=sys.stderr)
        return []

    langfuse_handler = get_langfuse_handler()
    llm = get_llm()

    summaries = []
    async with get_checkpointer() as checkpointer:
        with get_store() as store:
            registry = build_local_registry(store)
            mcp_tools = await build_mcp_tools()
            ingest_mcp_tools(registry, mcp_tools)
            graph = build_graph(llm, store, checkpointer, registry=registry)

            for i, scenario_path in enumerate(files):
                session_id = f"{prefix}-{start + i}"
                print(f"=== {os.path.basename(scenario_path)} "
                      f"(session={session_id}) ===", flush=True)
                summaries.append(
                    await run_scenario(graph, langfuse_handler, scenario_path,
                                       session_id, user_id, outdir)
                )
            await drain_extractions()  # C4: no extraction task outlives the loop
    return summaries


def main() -> None:
    # F57: the CLI is a host like any SDK embedder. It decides where secret values come from (env,
    # ZIRO_SECRET_STORES sources, the encrypted home store) before anything reads a key.
    from ziro_cli.secrets_store import install as install_secret_store

    install_secret_store()
    p = argparse.ArgumentParser(description="Replay ideal conversations through the agent")
    p.add_argument("--pattern", default="tmp/S*.json",
                   help="Glob of scenario JSONs (default: tmp/S*.json)")
    p.add_argument("--only", default=None,
                   help="Substring filter, e.g. S001 (runs just that scenario)")
    p.add_argument("--prefix", default="bot-test", help="Session id prefix")
    p.add_argument("--start", type=int, default=1, help="Starting session index")
    p.add_argument("--user", default="bot-user", help="User id")
    p.add_argument("--outdir", default="tmp/bot_runs", help="Transcript output dir")
    args = p.parse_args()

    try:
        summaries = asyncio.run(run(args.pattern, args.only, args.prefix,
                                    args.start, args.user, args.outdir))
        print("\nSUMMARY:")
        for s in summaries:
            print(f"  {s['scenario_id']}: {s['turns']} turns -> {s['out_path']} "
                  f"(session {s['session_id']})")
        print(f"\nDone. {len(summaries)} scenario(s).")
    except Exception as exc:
        print("ERROR:", exc, file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
