"""F28 — console-prompt renderer for the launch flow (REPL / no-Textual path).

Mirrors the TUI screens over plain ``input()``/``getpass`` — same FlowState,
same compute_steps loop, so the two renderers can never disagree about WHAT
is asked, only how."""
from __future__ import annotations

import asyncio
import dataclasses
import getpass
import sys

from ziro.state.env_store import persist_env, resolve_api_key
from ziro_cli.onboarding.flow import (
    FlowState, Step, apply_flavour_choice, apply_thread_choice, apply_user,
    compute_steps, finalize,
)
from ziro_cli.onboarding.validate import check_provider_key

# B2: sentinel input recognised at the user/thread/agent numbered prompts (case-
# insensitive). Mirrors the TUI's Ctrl+B — a pure-python "go back one step".
# NOTE: this is a plain letter, not the `BACK` string sentinel from flow.py (that
# one is a Screen-dismiss value; console prompts return a bool instead — see
# run_flow_console). Same accepted tradeoff as the existing numeric shortcuts
# (typing "3" already shadows a literal user id "3"): a user who wants the
# literal id "b" can't type it here, in exchange for a memorable back-key.
_BACK_INPUT = "b"


def _load_console_models(provider: str) -> list[str]:
    """The live model list for ``provider`` (disk-cached, torch-free — mirrors
    WizardScreen's ``_load_model_ids``). Empty on an offline/uncached first
    run; the custom-id input still lets you set any model."""
    try:
        from ziro.llm.capabilities import list_models

        return list_models(provider)
    except Exception:  # noqa: BLE001 — a catalog read must never block setup
        return []


def _custom_provider_console() -> str | None:
    """Console mirror of WizardScreen's ``custom_style``/``custom_form``
    sections: prompt style/label/base_url/key/headers/models, then call the
    SAME shared helper (``commit_custom_provider``) so validation lives in one
    place. Re-prompts the whole form on ``ValueError`` (its message is meant
    for inline display). Returns the new label on success, or ``None`` if the
    style prompt itself is 'b' (cancel back to the provider prompt) — there is
    nothing else worth backing out of mid-form since nothing is written until
    the helper succeeds."""
    from ziro.llm.custom import commit_custom_provider

    while True:
        style = input("Custom provider style [openai/anthropic, b=back]: ").strip().lower()
        if style == _BACK_INPUT:
            return None
        if style not in {"openai", "anthropic"}:
            print("style must be openai or anthropic")
            continue
        label = input("Label (e.g. acme): ").strip()
        base_url = input("base_url (e.g. https://api.acme.com/v1): ").strip()
        api_key = getpass.getpass("api_key (input hidden): ").strip()
        extra_headers_json = input(
            'extra_headers JSON (optional, e.g. {"X-Org":"foo"}): '
        ).strip()
        models_csv = input("models (comma-separated, first is default): ").strip()
        try:
            commit_custom_provider(
                label=label, style=style, base_url=base_url, api_key=api_key,
                extra_headers_json=extra_headers_json, models_csv=models_csv,
            )
        except ValueError as exc:
            print(str(exc))
            continue
        return label.strip()


def _model_prompt_console(provider: str, model_env: str, state: FlowState) -> bool:
    """The model step shared by the ordinary key->model path and the
    custom-provider path (whose key is already saved by
    ``commit_custom_provider``, so it jumps straight here). Returns True on
    'b' (caller decides what "back" means for its path), else stages the
    model and returns False."""
    models = _load_console_models(provider)
    hint = f" e.g. {models[0]}" if models else ""
    model = input(
        f"Default model for {provider}{hint} [Enter skips, b=back]: "
    ).strip()
    if model.lower() == _BACK_INPUT:
        return True
    if model:
        persist_env({model_env: model})
    state.key_present = True
    state.setup_forced = False
    return False


def _wizard_console(state: FlowState) -> bool:
    """Runs the wizard's provider + key + model prompts (parity with
    WizardScreen's provider → key → model section order). Internal-only
    back-nav: 'b' at the key prompt returns to the provider prompt; 'b' at the
    model prompt loops back to the key prompt (same provider); 'b' at the
    provider prompt (the first field) is a no-op (mirrors WizardScreen's
    action_back on idx==0, except the console wizard has nothing to dismiss
    BACK to, since it is always the console flow's first step whenever it
    runs at all — so a no-op here and a bubbled-up-then-popped-empty-history
    BACK there are observably identical). A blank Enter on an already-saved
    key keeps it and skips the model prompt entirely (no re-validation of a
    key that already worked). Returns False: the console wizard never signals
    BACK to the OUTER run_flow_console loop.

    Typing 'custom' at the provider prompt opens ``_custom_provider_console``
    (parity with WizardScreen's "+ Add custom…" row) — on success it sets the
    provider, persists ``ZIRO_LLM_PROVIDER``, and drops straight to the model
    prompt (the key was already collected by ``commit_custom_provider``)."""
    from ziro.core.config import get_default_provider
    from ziro.llm.registry import available_providers
    from ziro.state.env_store import provider_env

    provider = get_default_provider()
    while True:  # provider loop
        print("\n-- Ziro setup --")
        provs = available_providers()
        raw = input(
            f"LLM provider {provs} or 'custom' [Enter keeps {provider}]: "
        ).strip().lower()
        if raw == _BACK_INPUT:
            print("Already at the first step.")
            continue
        if raw == "custom":
            new_label = _custom_provider_console()
            if new_label is None:
                continue  # cancelled -> re-prompt provider
            # commit_custom_provider already saved the key + a default model;
            # persist the provider switch and drop straight to the model step
            # (mirrors WizardScreen._submit_custom_form removing "key" from
            # the remaining sections but leaving "model" in place).
            provider = new_label
            persist_env({"ZIRO_LLM_PROVIDER": provider})
            model_env = provider_env(provider)["model"]
            while _model_prompt_console(provider, model_env, state):
                pass
            return False
        if raw in provs:
            provider = raw
        persist_env({"ZIRO_LLM_PROVIDER": provider})

        key_env = provider_env(provider)["key"]
        model_env = provider_env(provider)["model"]
        went_back_to_provider = False
        while True:  # key+model loop for THIS provider
            current = resolve_api_key(provider)  # any env layer, not just the user file
            prompt = (
                f"{provider} API key (Enter keeps ····{current[-4:]}, b=back): "
                if current
                else f"{provider} API key (input hidden, b=back): "
            )
            saved_anyway = False
            while True:  # key retry loop
                key = getpass.getpass(prompt).strip()
                if key.lower() == _BACK_INPUT:
                    went_back_to_provider = True
                    break
                if not key:
                    if current:
                        # Parity with the TUI wizard: blank Enter keeps the
                        # saved key (no re-validation of a key that already
                        # worked) — and, like the pre-provider console wizard,
                        # skips straight past the model prompt.
                        state.key_present = True
                        state.setup_forced = False
                        return False
                    print("The API key is required.")
                    continue
                verdict = asyncio.run(check_provider_key(provider, key))
                if verdict == "ok" or (verdict == "network" and saved_anyway):
                    persist_env({key_env: key})
                    state.key_present = True
                    break
                if verdict == "network":
                    saved_anyway = True
                    print(f"Could not reach {provider}. Enter it again to save unverified.")
                else:
                    print("That key looks invalid. Check it and try again.")
            if went_back_to_provider:
                break  # out of the key+model loop -> re-prompt provider

            if _model_prompt_console(provider, model_env, state):
                continue  # 'b' -> restart at the key prompt (same provider)
            return False
        # went_back_to_provider: loop back to the provider prompt


def _user_console(state: FlowState) -> bool:
    from ziro.state.users import list_users, suggest_user_id, validate_user_id

    existing = list_users()
    if existing:
        print("\nUsers:")
        for i, uid in enumerate(existing, start=1):
            print(f"  {i}. {uid}")
    suggestion = suggest_user_id()
    while True:
        raw = input(f"User id [{suggestion}, b=back]: ").strip() or suggestion
        if raw.lower() == _BACK_INPUT:
            return True
        if raw.isdigit() and existing and 1 <= int(raw) <= len(existing):
            apply_user(state, existing[int(raw) - 1])
            return False
        if validate_user_id(raw):
            apply_user(state, raw)
            return False
        print("Invalid id: 1-64 chars of letters, digits, - and _.")


def _flavour_console(state: FlowState) -> bool:
    from ziro.core.agent_profiles import all_flavours

    flavours = all_flavours()
    print("\nFlavours:")
    for i, m in enumerate(flavours, start=1):
        print(f"  {i}. {m.name}: {m.description}")
    raw = input("Pick [1, b=back]: ").strip()
    if raw.lower() == _BACK_INPUT:
        return True
    idx = int(raw) - 1 if raw.isdigit() and 1 <= int(raw) <= len(flavours) else 0
    apply_flavour_choice(state, flavours[idx].name)
    state.flavour_forced = False  # `ziro flavour` satisfied — don't re-ask
    return False


def _thread_console(state: FlowState) -> bool:
    from ziro.state.threads_index import threads_for

    rows = threads_for(state.user_id or "", state.flavour)
    print("\nThreads:")
    print("  0. + New thread")
    for i, (tid, e) in enumerate(rows, start=1):
        print(f"  {i}. {e.get('title') or tid}  ·  {e.get('agent', '?')}")
    raw = input("Pick [0, b=back]: ").strip()
    if raw.lower() == _BACK_INPUT:
        return True
    if raw.isdigit() and 1 <= int(raw) <= len(rows):
        apply_thread_choice(state, rows[int(raw) - 1][0])
    else:
        apply_thread_choice(state, None)
    return False


def _agent_console(state: FlowState) -> bool:
    from ziro.core.agent_profiles import list_agent_profiles

    # flavour-core invariant: scope the list to the resolved flavour's members
    # (an out-of-flavour agent is never offered). `state.flavour` mirrors the
    # active flavour set by apply_flavour_choice earlier in the same flow.
    profiles = list_agent_profiles(flavour=state.flavour)
    print("\nAgents:")
    for i, p in enumerate(profiles, start=1):
        print(f"  {i}. {p.name} ({p.agent_id}): {p.description}")
    raw = input("Pick [1, b=back]: ").strip()
    if raw.lower() == _BACK_INPUT:
        return True
    idx = int(raw) - 1 if raw.isdigit() and 1 <= int(raw) <= len(profiles) else 0
    state.agent_id = profiles[idx].agent_id
    return False


def run_flow_console(state: FlowState) -> tuple[str, str | None, str, str | None]:
    """Drive the whole flow with console prompts; returns finalize's
    (user, flavour, agent, thread) quartet.

    B2: a pure-python mirror of the TUI's snapshot-stack Back navigation
    (``ZiroTUI._advance_flow`` / ``_flow_back``): each step handler returns
    ``True`` when the user typed 'b' (go back) instead of answering. A snapshot
    of ``state`` is taken right before calling the handler (so it captures the
    state that led to THIS step) and pushed onto ``history`` only once the
    handler actually answers (not on a 'b'); going back pops that snapshot and
    reassigns ``state``, which reproduces the SAME step on the next iteration.
    'b' with empty history (the very first step) is a silent no-op — the loop
    just re-presents that step, since ``state`` is unchanged."""
    handlers = {
        Step.WIZARD: _wizard_console,
        Step.USER: _user_console,
        Step.FLAVOUR: _flavour_console,
        Step.THREAD: _thread_console,
        Step.AGENT: _agent_console,
    }
    history: list[FlowState] = []
    try:
        while steps := compute_steps(state):
            step = steps[0]
            pre = dataclasses.replace(state)
            went_back = handlers[step](state)
            if went_back:
                if history:
                    state = history.pop()
                continue
            history.append(pre)
    except EOFError:
        # No-TTY / exhausted stdin on this fallback path: exit cleanly, never
        # a raw traceback. (KeyboardInterrupt keeps propagating — main()
        # already handles it.)
        print("\nerror: input ended before setup finished - run 'ziro' on an "
              "interactive terminal, or pass --user/--agent flags.", file=sys.stderr)
        raise SystemExit(1)
    return finalize(state)
