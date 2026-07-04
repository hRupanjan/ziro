"""F28 — console-prompt renderer for the launch flow (REPL / no-Textual path).

Mirrors the TUI screens over plain ``input()``/``getpass`` — same FlowState,
same compute_steps loop, so the two renderers can never disagree about WHAT
is asked, only how."""
from __future__ import annotations

import asyncio
import getpass
import sys

from app.onboarding.env_store import persist_env, read_env_file
from app.onboarding.flow import (
    FlowState, Step, apply_thread_choice, apply_user, compute_steps, finalize,
)
from app.onboarding.validate import check_openrouter_key


def _wizard_console(state: FlowState) -> None:
    print("\n-- Ziro setup --")
    current = read_env_file().get("OPENROUTER_API_KEY", "")
    prompt = (
        f"OpenRouter API key (Enter keeps ····{current[-4:]}): " if current
        else "OpenRouter API key (input hidden): "
    )
    saved_anyway = False
    while True:
        key = getpass.getpass(prompt).strip()
        if not key:
            if current:
                # Parity with the TUI wizard: blank Enter keeps the saved key
                # (no re-validation of a key that already worked).
                state.key_present = True
                state.setup_forced = False
                return
            print("The API key is required — get one at openrouter.ai/keys.")
            continue
        verdict = asyncio.run(check_openrouter_key(key))
        if verdict == "ok" or (verdict == "network" and saved_anyway):
            persist_env({"OPENROUTER_API_KEY": key})
            break
        if verdict == "network":
            saved_anyway = True
            print("Could not reach openrouter.ai — enter it again to save unverified.")
        else:
            print("That key looks invalid (401) — check it and try again.")
    model = input("Default model [Enter keeps google/gemini-2.5-flash-lite]: ").strip()
    if model:
        persist_env({"OPENROUTER_MODEL": model})
    state.key_present = True
    state.setup_forced = False


def _user_console(state: FlowState) -> None:
    from app.onboarding.users import list_users, suggest_user_id, validate_user_id

    existing = list_users()
    if existing:
        print("\nUsers:")
        for i, uid in enumerate(existing, start=1):
            print(f"  {i}. {uid}")
    suggestion = suggest_user_id()
    while True:
        raw = input(f"User id [{suggestion}]: ").strip() or suggestion
        if raw.isdigit() and existing and 1 <= int(raw) <= len(existing):
            apply_user(state, existing[int(raw) - 1])
            return
        if validate_user_id(raw):
            apply_user(state, raw)
            return
        print("Invalid id — 1-64 chars of letters, digits, - and _.")


def _thread_console(state: FlowState) -> None:
    from app.onboarding.threads_index import threads_for

    rows = threads_for(state.user_id or "")
    print("\nThreads:")
    print("  0. + New thread")
    for i, (tid, e) in enumerate(rows, start=1):
        print(f"  {i}. {e.get('title') or tid}  ·  {e.get('agent', '?')}")
    raw = input("Pick [0]: ").strip()
    if raw.isdigit() and 1 <= int(raw) <= len(rows):
        apply_thread_choice(state, rows[int(raw) - 1][0])
    else:
        apply_thread_choice(state, None)


def _agent_console(state: FlowState) -> None:
    from app.core.agent_profiles import list_agent_profiles

    profiles = list_agent_profiles()
    print("\nAgents:")
    for i, p in enumerate(profiles, start=1):
        print(f"  {i}. {p.name} ({p.agent_id}) — {p.description}")
    raw = input("Pick [1]: ").strip()
    idx = int(raw) - 1 if raw.isdigit() and 1 <= int(raw) <= len(profiles) else 0
    state.agent_id = profiles[idx].agent_id


def run_flow_console(state: FlowState) -> tuple[str, str, str | None]:
    """Drive the whole flow with console prompts; returns the finalize trio."""
    handlers = {
        Step.WIZARD: _wizard_console,
        Step.USER: _user_console,
        Step.THREAD: _thread_console,
        Step.AGENT: _agent_console,
    }
    try:
        while steps := compute_steps(state):
            handlers[steps[0]](state)
    except EOFError:
        # No-TTY / exhausted stdin on this fallback path: exit cleanly, never
        # a raw traceback. (KeyboardInterrupt keeps propagating — main()
        # already handles it.)
        print("\nerror: input ended before setup finished - run 'ziro' on an "
              "interactive terminal, or pass --user/--agent flags.", file=sys.stderr)
        raise SystemExit(1)
    return finalize(state)
