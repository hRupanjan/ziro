"""Single-shot agent invocation — designed for programmatic / LLM-driven use.

Usage:
    python -m ziro_cli.cli.chat_once --user <USER_ID> --message <MESSAGE>
    python -m ziro_cli.cli.chat_once --user <USER_ID> --thread <THREAD_ID> --message <MESSAGE>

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

from ziro.core.agent_profiles import select_profile
from ziro.memory.checkpointer import get_checkpointer
from ziro.memory.store import get_store


def _resolve_headless_flavour(flag: str | None, user_id: str) -> str | None:
    """Headless flavour resolution — never prompts: --flavour flag > the
    user's remembered last_flavour > the sole configured flavour (if exactly
    one exists). ``None`` otherwise (no flavour scoping — today's behavior)."""
    if flag:
        return flag
    from ziro.state.users import last_flavour

    resolved = last_flavour(user_id)
    if resolved:
        return resolved
    try:
        from ziro.core.agent_profiles import list_flavour_names

        names = list_flavour_names()
    except Exception:  # noqa: BLE001 — a broken flavour layer must not kill headless
        return None
    return names[0] if len(names) == 1 else None


async def run(
    user_id: str,
    message: str,
    thread_id: str | None,
    agent: str | None = None,
    attach: list[str] | None = None,
    flavour: str | None = None,
    mode: str | None = None,
) -> dict:
    # F14: share the SAME command registry the interactive loop uses so the two
    # entry points cannot drift. Single-shot honours the session-control prefixes
    # (`/agent`, `/model`, `/thread`) that map to flags; interactive-only commands
    # (`/help`, `/clear`, `/save`, `/quit`) are reported as unsupported. Images and other
    # media are attached inline with `@path` references (or `--attach`); `/img` is gone.
    from ziro_cli.commands.builtins import register_builtins
    from ziro_cli.commands.registry import CommandRegistry

    _cmd_registry = CommandRegistry()
    register_builtins(_cmd_registry)
    model_override: str | None = None
    effort_override: str | None = None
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
        elif cmd.name == "think":  # F15: pin the effort for this single turn
            override, _, rest = rest.partition(" ")
            effort_override = override.strip().lower() or None
        message = rest.strip()

    # F12: the setup + interrupt-aware turn now lives in the shared core
    # (ziro_cli/cli/runner.py). chat_once keeps its prefix preprocessing + submit/status
    # surface but delegates the actual turn so there is one copy of the loop and the
    # JSON contract (TurnResult.to_json) cannot drift from the TUI / -p paths.
    from ziro.runtime.runner import print_once

    return await print_once(
        user_id=user_id, message=message, thread_id=thread_id,
        agent=agent, attach=attach, model=model_override,
        reasoning_effort=effort_override, mode=mode, flavour=flavour,
    )


async def submit(
    user_id: str,
    message: str,
    agent: str | None,
    thread_id: str | None,
    flavour: str | None = None,
) -> dict:
    """F13 level (b): enqueue a background job, run it to completion in this
    invocation, and return the terminal job JSON. The worker queue must be enabled
    in the agent's ``queue_policy.yaml`` (default OFF). ``flavour`` (flavour-core,
    resolved by the caller) is stored on the job so the worker scopes its build to
    the same flavour a foreground turn would."""
    from ziro.queue.worker import JobRegistry, WorkerPool
    from ziro.core.paths import resolve_workspace_root

    profile = select_profile(agent, interactive=False)
    qcfg = profile.load_queue_config()
    if not qcfg.enabled:
        return {"error": "worker queue disabled (queue_policy.yaml enabled:false)"}
    async with get_checkpointer() as checkpointer:
        with get_store() as store:
            reg = JobRegistry(store)
            pool = WorkerPool(qcfg, reg, store=store, checkpointer=checkpointer)
            await pool.start(user_id, reserve=1, keep_thread=thread_id)  # recovers orphans + spins up workers
            job = await pool.submit(
                user_id=user_id, agent_id=profile.agent_id,
                message=message, thread_id=thread_id, flavour=flavour,
                workspace=str(resolve_workspace_root()),
            )
            await pool.drain()  # run to completion (single-shot CLI)
            job = reg.get(user_id, job.job_id) or job  # re-read terminal status
    return job.model_dump()


async def status(user_id: str, job_id: str) -> dict:
    """F13 level (b): poll a job (or list all of a user's jobs) — store-only, so it
    works in a different process / after a restart (the persistence guarantee)."""
    from ziro.queue.worker import JobRegistry

    with get_store() as store:
        reg = JobRegistry(store)
        if job_id == "all":
            return {"jobs": [j.model_dump() for j in reg.list(user_id)]}
        job = reg.get(user_id, job_id)
        return job.model_dump() if job else {"error": f"no such job '{job_id}'"}


def main() -> None:
    # F57: the CLI is a host like any SDK embedder. It decides where secret values come from (env,
    # ZIRO_SECRET_STORES sources, the encrypted home store) before anything reads a key.
    from ziro_cli.secrets_store import install as install_secret_store
    from ziro_cli.usage_store import install as install_usage_store

    install_secret_store()
    install_usage_store()
    # Harden stdio to UTF-8: the JSON/reply we print below can carry non-latin
    # glyphs (e.g. "✓"), and Windows' default cp1252 stdout raises
    # UnicodeEncodeError on them. backslashreplace is a belt-and-braces fallback
    # for any stream that still can't encode a char. (Kept local — no textual dep.)
    for _name in ("stdout", "stderr"):
        _stream = getattr(sys, _name, None)
        if _stream is None:
            continue
        try:
            _stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        except Exception:  # noqa: BLE001 — non-reconfigurable stream (piped, already utf-8)
            pass

    parser = argparse.ArgumentParser(
        description="Ziro: single-shot LLM-operable invocation"
    )
    parser.add_argument("--user", default=None,
                        help="User ID (scopes long-term memory). Omit: last-used user.")
    parser.add_argument("--thread", default=None, help="Thread ID to resume a previous session")
    parser.add_argument("--message", default=None, help="Message to send to the agent")
    parser.add_argument(
        "--agent",
        default=None,
        help="Agent ID to run (multi-agent mode). Defaults to the manifest default.",
    )
    parser.add_argument(
        "--attach",
        action="append",
        default=None,
        help="Path to a media file to attach (repeatable; may be outside the project).",
    )
    # F13 Chat Queue (level b) — background worker queue surface.
    parser.add_argument(
        "--submit",
        action="store_true",
        help="Enqueue --message as a background job; run it to completion, print the job JSON.",
    )
    parser.add_argument(
        "--status",
        default=None,
        help="Poll a job by id (JSON), or 'all' to list this user's jobs. Store-only.",
    )
    parser.add_argument(
        "--flavour", default=None,
        help="Flavour to scope this turn to. Omit: the user's last_flavour, or "
             "the sole configured flavour.",
    )
    parser.add_argument(
        "--mode", default="",
        help="Execution mode to run this turn in (agent-defined; Spec B). "
             "Empty = the agent's default / the thread's stored mode.",
    )
    parser.add_argument(
        "--fork-session", action="store_true",
        help="With --thread <id>: run on a copy of that thread, forked at its latest reply. "
             "The original is kept.",
    )
    args = parser.parse_args()
    if args.fork_session and not args.thread:
        parser.error("--fork-session requires --thread <id>")

    from ziro.state.env_store import load_env_layers
    from ziro.state.users import last_user

    load_env_layers()
    user_id = args.user or last_user()
    if not user_id:
        print("error: no user configured. Run 'ziro' once interactively "
              "or pass --user", file=sys.stderr)
        raise SystemExit(1)

    # F28 headless contract (same as main.py's -p branch): a missing key fails
    # fast and clean — no wizard, no half-built engine, no raw traceback.
    from ziro.core.config import missing_provider_key

    if key_env := missing_provider_key(args.agent):
        print(f"error: {key_env} is not configured. Run 'ziro' "
              "(or 'ziro setup') to set it", file=sys.stderr)
        raise SystemExit(1)

    from ziro_cli.main import _fork_session_or_exit, _install_lsp_process_hooks, _route_autoupdate_logging

    if args.fork_session and args.status is None:  # run and submit paths
        args.thread = _fork_session_or_exit(args.thread)

    _route_autoupdate_logging()  # a language server's log lines never reach this run's stderr
    _install_lsp_process_hooks()  # main thread: the servers' process groups die with a SIGTERM/SIGHUP
    try:
        if args.status is not None:
            output = asyncio.run(status(user_id=user_id, job_id=args.status))
        elif args.submit:
            if not args.message:
                raise ValueError("--submit requires --message")
            output = asyncio.run(
                submit(
                    user_id=user_id,
                    message=args.message,
                    agent=args.agent,
                    thread_id=args.thread,
                    flavour=_resolve_headless_flavour(args.flavour, user_id),
                )
            )
        else:
            if not args.message:
                raise ValueError("--message is required (or use --submit / --status)")
            output = asyncio.run(
                run(
                    user_id=user_id,
                    message=args.message,
                    thread_id=args.thread,
                    agent=args.agent,
                    attach=args.attach,
                    flavour=_resolve_headless_flavour(args.flavour, user_id),
                    mode=args.mode or None,
                )
            )
        print(json.dumps(output, ensure_ascii=False))
        if output.get("recursion_limited"):
            from ziro.runtime.runner import EXIT_STEP_LIMIT

            sys.exit(EXIT_STEP_LIMIT)
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
