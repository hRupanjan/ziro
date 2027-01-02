"""LLM-generated thread titles (command-consolidation spec §6).

Upgrades a thread's fallback (truncated-first-message) title to a concise
human-readable name after its first completed interactive turn — like
Claude/ChatGPT conversation names. Fire-and-forget: callers spawn this as a
background task; every failure is swallowed and the fallback title stands.

Lives in ziro/core (NOT ziro_cli/onboarding) because it calls the summary LLM —
the onboarding front-end must stay config-free."""
from __future__ import annotations

from typing import TYPE_CHECKING

from ziro.core.config import compatible_model, get_default_provider, get_summary_llm
from ziro.usage import background_call

if TYPE_CHECKING:
    from ziro.core.agent_profiles import AgentProfile
    from ziro.secrets import SecretStore
    from ziro.usage import UsageListener

TITLE_PROMPT = (
    "Give this conversation a short title (3-6 words, no quotes, no trailing "
    "punctuation). Reply with the title only.\n\nUser: {human}\n\nAssistant: {reply}"
)
_SNIPPET_MAX = 500


async def maybe_title_thread(
    thread_id: str, profile: "AgentProfile", human_text: str, reply_text: str,
    *, provider: str | None = None, model: str | None = None,
    secret_store: "SecretStore | None" = None,
    on_usage: "UsageListener | None" = None,
) -> None:
    """Best-effort, never raises. No-op unless the index entry exists and is
    still fallback-titled (an "llm" title is final; a failed attempt retries
    on the thread's next turn because the source stays "fallback").

    ``provider``/``model`` are the session's live pair (a /model or provider switch
    overrides the agent pin); omitted, the agent's own pair. The title prompt goes
    only to that provider."""
    try:
        from ziro.state.threads_index import load_index, set_title

        entry = load_index().get(thread_id)
        if not isinstance(entry, dict) or entry.get("title_source") != "fallback":
            return
        prompt = TITLE_PROMPT.format(
            human=(human_text or "")[:_SNIPPET_MAX],
            reply=(reply_text or "")[:_SNIPPET_MAX],
        )
        provider = provider or profile.provider or get_default_provider(secret_store)
        llm = get_summary_llm(
            profile.load_compaction_config(),
            model=model or compatible_model(profile.model, provider, profile.provider),
            provider=provider, secret_store=secret_store, on_usage=on_usage,
        )
        with background_call(thread_id):
            result = await llm.ainvoke(prompt)
        from ziro.graph.state import extract_text

        set_title(thread_id, extract_text(result.content))
    except Exception:  # noqa: BLE001 — titling must never surface anywhere
        return
