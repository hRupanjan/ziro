"""Build and compile the LangGraph agent graph."""

from __future__ import annotations

from typing import TYPE_CHECKING

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END, START, StateGraph
from langgraph.store.base import BaseStore
from loguru import logger

from ziro.graph.nodes import _schema_bytes, make_agent_node, make_dynamic_tool_node
from ziro.graph.state import AgentState, extract_text

# How many times to nudge the model after an empty reply before giving up and
# serving a fallback. 1 = one retry, then fallback. Keeps a stuck reasoning model
# (emits thinking, no text, no tool_calls) from ever delivering a blank message.
MAX_EMPTY_REPROMPTS = 1

# Marks the synthetic nudge so the streak counter can skip it (and it's never
# mistaken for genuine user input).
_REPROMPT_NUDGE = {"reprompt_nudge": True}

_REPROMPT_TEXT = (
    "Your previous reply was empty: it contained only internal reasoning, with "
    "no answer and no tool call. Using the information already gathered, write your "
    "final answer to the user now as plain text."
)
_FALLBACK_TEXT = (
    "I wasn't able to produce a response this time. Could you rephrase or try again?"
)
from ziro.guardrails import (
    GuardrailEvaluator,
    make_input_guard_node,
    make_output_guard_node,
    route_after_input_guard,
)
from ziro.tools.meta_tools import make_meta_tools
from ziro.tools.registry import ToolRegistry

if TYPE_CHECKING:
    from ziro.core.agent_profiles import AgentProfile


def _build_compaction_node(
    profile: AgentProfile,
    registry,
    core_tools,
    meta_tools,
    store,
    model: str | None = None,
    provider: str | None = None,
    runner=None,
):
    """Construct the compaction node, or return None when disabled.

    Window resolution and trigger/target math happen once here (graph build), so
    the per-turn path is count-only. The summarizer uses a clean, tool-free LLM
    on the agent's model (``meta.yaml`` ``model`` → ``OPENROUTER_MODEL``).

    ``model``/``provider`` are the ACTIVE (possibly runtime-switched) pair; when
    omitted they fall back to the agent's static pin (``profile.model`` /
    ``profile.provider``), reproducing prior behavior exactly.

    ``runner`` (F30) is the build's ``HookRunner``, forwarded into the compaction
    node so it can fire ``pre_compact``. ``None`` keeps the pre-existing no-op
    fast path.
    """
    cfg = profile.load_compaction_config()
    if not cfg.enabled:
        return None

    from ziro.compaction.node import make_compaction_node
    from ziro.compaction.summarizer import make_summarizer
    from ziro.compaction.tokenizer import count_tokens
    from ziro.compaction.window import resolve_context_window
    from ziro.core.config import get_default_model, get_summary_llm
    from ziro.graph.nodes import BASE_SYSTEM

    _prov = provider or profile.provider
    model = model or profile.model or get_default_model(_prov)
    window = resolve_context_window(model, cfg, _prov)

    summarizer = None
    if cfg.strategy == "hybrid":
        summarizer = make_summarizer(
            get_summary_llm(
                cfg, model, retry_cfg=profile.load_retry_config(), provider=_prov
            ),
            cfg,
        )

    already_bound = {t.name for t in core_tools + meta_tools}

    def schema_bytes_fn(active_names: list[str]) -> int:
        active = [t for t in registry.get(active_names) if t.name not in already_bound]
        return _schema_bytes(core_tools + meta_tools + active)

    # Token cost of the rendered persona/system prompt — the largest *fixed*
    # request component. The agent node builds it from BASE_SYSTEM + soul +
    # custom instructions every turn; the running summary and per-user memories
    # ride on top (summary is counted per-turn in the node, memories are absorbed
    # by ``schema_headroom_pct``). Counting it once here keeps the trigger honest
    # without re-rendering the prompt on the hot path.
    base_system_tokens = 0
    try:
        agent_cfg = profile.load_agent_config()
        namespaces = sorted({d.namespace for d in registry.all_descriptors()})
        namespace_str = ", ".join(namespaces) if namespaces else "none registered"
        from ziro.graph.nodes import DEFAULT_INTRO

        base_prompt = BASE_SYSTEM.format(
            intro=(agent_cfg.get("intro") or DEFAULT_INTRO).strip(),
            memories="None yet.",
            namespaces=namespace_str,
            soul_prompt=agent_cfg.get("soul_prompt", "").strip(),
            # Approximation like memories="None yet." above — the actual
            # AGENTS.md block size (F31) isn't counted here, mirroring the
            # pre-existing simplification for per-user memories.
            project_instructions="",
            # Same approximation for the project-memory index block — not
            # counted here, mirroring project_instructions="" above.
            project_memory="",
        )
        custom = agent_cfg.get("system_prompt", "")
        if custom:
            base_prompt = base_prompt + "\n\n## Additional Instructions\n" + custom
        base_system_tokens = count_tokens(base_prompt, model)
    except Exception:
        base_system_tokens = 0

    return make_compaction_node(
        summarizer, cfg, model, window, schema_bytes_fn, store, base_system_tokens,
        runner=runner,
    )


def _build_reflect_node(profile, store):
    """Construct the post-turn reflect_memory node, or return None when disabled.

    Mirrors ``_build_compaction_node``: resolves the per-agent memory policy and
    wires a clean, tool-free reflection LLM (the agent's model → OPENROUTER_MODEL,
    or ``cfg.reflect_model``). Returns ``None`` when ``memory_policy.yaml``
    ``enabled`` is false — the graph then keeps terminating real replies at END.
    """
    cfg = profile.load_memory_config()
    if not cfg.enabled:
        return None
    from ziro.core.config import get_default_model, get_reflection_llm
    from ziro.memory.node import make_reflect_memory_node
    from ziro.memory.reflection import make_reflector

    model = profile.model or get_default_model()
    reflector = make_reflector(
        get_reflection_llm(
            cfg, model, retry_cfg=profile.load_retry_config(), provider=profile.provider
        ),
        cfg,
    )
    return make_reflect_memory_node(reflector, cfg, store)


def _is_empty_reply(msg) -> bool:
    """An AIMessage that delivers nothing: no tool calls and no visible text.

    The exact ``test-42`` failure — a reasoning-only turn whose entire content is
    thinking blocks, so ``extract_text`` yields ``""``. Such a message would route
    to END and surface to the user as a blank reply.
    """
    if getattr(msg, "type", None) != "ai":
        return False
    if getattr(msg, "tool_calls", None):
        return False
    return not extract_text(getattr(msg, "content", "")).strip()


def _empty_reply_streak(msgs) -> int:
    """Count consecutive empty AI replies at the tail (skipping our nudges).

    Self-resetting per user turn: a genuine HumanMessage or any non-empty reply
    breaks the streak, so no persisted counter is needed — and compaction's
    ``keep_recent_min`` guarantees the recent tail is intact while a turn is stuck.
    """
    streak = 0
    for m in reversed(msgs):
        if getattr(m, "type", None) == "ai":
            if _is_empty_reply(m):
                streak += 1
                continue
            break
        # Skip the synthetic nudges we injected between empty replies.
        if (getattr(m, "additional_kwargs", None) or {}).get("reprompt_nudge"):
            continue
        break
    return streak


def _make_agent_router(
    enable_output_guard: bool,
    max_reprompts: int = MAX_EMPTY_REPROMPTS,
    reply_end: str = END,
):
    # When no output guard, a genuine reply terminates at ``reply_end`` —
    # ``reflect_memory`` if reflection is enabled, otherwise END (Self-Improving Memory).
    final = "output_guard" if enable_output_guard else reply_end

    def route(state: AgentState) -> str:
        msgs = state["messages"]
        last = msgs[-1]
        if getattr(last, "tool_calls", None):
            return "tools"
        if _is_empty_reply(last):
            # streak includes this empty reply: ==1 on first, grows each retry.
            if _empty_reply_streak(msgs) <= max_reprompts:
                return "reprompt"
            return "reply_fallback"
        return final

    return route


def make_reprompt_node():
    """Append a nudge after an empty reply, then loop back to the agent."""

    def reprompt_node(state: AgentState) -> dict:
        logger.info("empty reply detected; re-prompting the model for a final answer")
        return {"messages": [HumanMessage(content=_REPROMPT_TEXT, additional_kwargs=dict(_REPROMPT_NUDGE))]}

    return reprompt_node


def make_reply_fallback_node():
    """Replace a persistently-empty turn with a non-blank fallback message."""

    def reply_fallback_node(state: AgentState) -> dict:
        logger.warning("empty reply persisted after re-prompt; serving fallback message")
        return {"messages": [AIMessage(content=_FALLBACK_TEXT)]}

    return reply_fallback_node


def _schedule_tool_index(registry) -> None:
    """F24: build the tool-description index on the embeddings warm thread (after the
    model loads) instead of inline. Keeps ``build_graph`` off the ~16 s model load so
    the UI paints fast, while still giving ``search_tools`` a real index once the warm
    completes — never a keyword-only fallback during warmup ("defer, don't degrade")."""
    from ziro.core.embeddings import get_provider

    provider = get_provider()
    provider.schedule_index(registry.index_descriptions)
    provider.start_warming()


def _skills_reindex_task() -> None:
    """F40: fingerprint-gated skills reindex, run on the embeddings warm thread.

    `reindex_skills(force=False)` skips when the library is unchanged (a cheap disk
    fingerprint sweep), so a launch self-heals the index only when a skill was
    added/edited/removed. Prod/PGVector is **opt-in** (`ZIRO_SKILLS_AUTOINDEX=1`)
    because a rebuild there is a network delete+reinsert. Never raises — a launch
    must not break on an auto-reload."""
    try:
        import os

        from ziro.core import config

        if config.use_production() and os.environ.get("ZIRO_SKILLS_AUTOINDEX") != "1":
            return
        # F33.1: build the plugin registry first so enabled plugins' skill dirs
        # join the roots before the (fingerprint-gated) reindex runs.
        from ziro.plugins.discovery import get_registry

        get_registry()
        from skills.loader import reindex_skills

        reindex_skills(force=False)
    except Exception:  # noqa: BLE001 — auto-reload is best-effort, never fatal
        pass


def _schedule_skills_reindex() -> None:
    """Schedule the F40 auto-reload on the embeddings warm thread (after the model
    loads, alongside the tool index) so build_graph stays torch-free (F26) — the
    task's own imports happen on the warm thread at run time, not here."""
    from ziro.core.embeddings import get_provider

    provider = get_provider()
    provider.schedule_index(_skills_reindex_task)
    provider.start_warming()


def _fold_plugin_hooks(hooks_cfg, gate, *, headless: bool):
    """Fold enabled plugins' CC hooks into ``hooks_cfg``, filtered by the plugin
    policy ``gate``.

    Gated HERE rather than in ``Hook.invoke`` because ``HookContext.config`` is a
    flat, hand-picked subset rebuilt at 7 sites (one of which passes ``{}``), so a
    runtime gate would fail open for notification hooks. The gate is static per
    build, so a gate-denied plugin's hooks are simply never registered. The
    per-thread ``plugin_id`` gate in ``Hook.invoke`` is unaffected and still applies.

    Never raises — plugin surfacing must never break the build.
    """
    try:
        from ziro.plugins.discovery import (
            apply_plugin_gate,
            enabled_plugin_hook_specs,
            get_registry,
        )

        get_registry()  # ensure the registry is built so plugin hooks surface
        plugin_hooks = enabled_plugin_hook_specs(headless=headless)
        if not plugin_hooks:
            return hooks_cfg
        ids = {h.plugin_id for h in plugin_hooks if h.plugin_id}
        permitted = apply_plugin_gate(ids, gate)
        plugin_hooks = [h for h in plugin_hooks if h.plugin_id in permitted]
        if not plugin_hooks:
            return hooks_cfg
        return hooks_cfg.model_copy(update={"hooks": [*hooks_cfg.hooks, *plugin_hooks]})
    except Exception:  # noqa: BLE001 — plugin surfacing must never break the build
        return hooks_cfg


def build_graph(
    llm,
    store: BaseStore,
    checkpointer,
    registry: ToolRegistry | None = None,
    profile: AgentProfile | None = None,
    model: str | None = None,
    provider: str | None = None,
    register_interrupt_runner: bool = True,
    headless: bool = False,
):
    """Compile the agent graph.

    Args:
        llm: Bound LLM instance.
        store: Long-term memory store.
        checkpointer: Thread-level checkpoint backend.
        registry: Pre-built ToolRegistry (local + MCP tools already ingested).
                  If None, a local-only registry is built automatically — useful
                  for tests and offline runs where MCP is not needed.
        profile: AgentProfile selecting per-agent config (persona, tool policy,
                 guardrails). If None, the default agent (project-root config
                 files) is used — identical to single-agent behavior.
        model: ACTIVE model id sizing the compaction window (e.g. after a
               runtime ``/model``/provider switch). None → falls back to
               ``profile.model or get_default_model(provider)`` — identical to
               pre-existing behavior.
        provider: ACTIVE provider sizing the compaction window. None → falls
                  back to ``profile.provider`` — identical to pre-existing
                  behavior.
        register_interrupt_runner: whether this build should become the
                  process's active interrupt-hook runner (F30's
                  ``set_interrupt_hook_runner``). Default True for every
                  top-level build. A *child* build (``get_child_graph``, called
                  synchronously inside a running parent turn) passes False so
                  spawning a subagent never clobbers the parent's registered
                  runner — otherwise a later parent HITL interrupt would fire
                  `notification` via the wrong (child) runner.
    """
    if profile is None:
        from ziro.core.agent_profiles import get_agent_profile

        profile = get_agent_profile("default")

    policy = profile.load_tool_policy()

    # ── Hooks: build once at graph build; empty registry → no-op on the hot path ──
    from ziro.hooks import HookRegistry, HookRunner

    hooks_cfg = profile.load_hooks_config()
    # F33.5: fold in installed+trusted plugins' shell hooks (gated per-thread at
    # run time) — TOP-LEVEL builds only (a child/subagent build passes
    # register_interrupt_runner=False and never inherits third-party hooks).
    # Trust-gated + headless-inert inside the surfacer. Also gated by this
    # agent's plugin-config policy (Task 6) — a gate-denied plugin's hooks are
    # never folded in, so no runtime gate is needed (see _fold_plugin_hooks).
    if register_interrupt_runner:
        from ziro.plugins.discovery import _resolve_plugin_gate

        hooks_cfg = _fold_plugin_hooks(
            hooks_cfg, _resolve_plugin_gate(profile), headless=headless)
    runner = HookRunner(HookRegistry.from_config(hooks_cfg))

    # F30: register this build's runner so raise_interrupt (interrupts.py) can
    # fire `notification` on a HITL pause — see the ContextVar-propagation
    # caveat documented there. Skipped for child builds (register_interrupt_runner
    # =False) so spawning a subagent never overwrites the parent's active runner.
    if register_interrupt_runner:
        from ziro.graph.interrupts import set_interrupt_hook_runner

        set_interrupt_hook_runner(runner)

    if registry is None:
        # Fallback: local-only registry (no MCP). Used by tests and the indexer CLI.
        from ziro.tools.bootstrap import build_local_registry
        registry = build_local_registry(store, profile=profile)

    # Security invariants (advisory R1/R2/R4): warn on an insecure permission/fs
    # combination — or raise under ZIRO_STRICT_SECURITY. Cheap, build-time only.
    from ziro.permissions.validate import validate_agent_security

    validate_agent_security(profile, registry)

    # F24: index tool descriptions on the embeddings warm thread (not inline) so the
    # build doesn't block on the model load; search_tools waits for the real index
    # during warmup rather than degrading to keyword search.
    _schedule_tool_index(registry)
    # F40: auto-reload the skills index on the same warm thread (fingerprint-gated,
    # ~ms when unchanged) so added/edited skills become searchable without a command.
    _schedule_skills_reindex()

    # Modes: per-agent execution-mode overlay (missing/disabled modes_policy.yaml →
    # ModesConfig(enabled=False), resolved to passthrough by resolve_spec — no
    # behavior change for a mode-free agent). ``SpecProfile`` (code-first agents)
    # also has ``load_modes_config`` (defaults to disabled) — the getattr guard
    # below is belt-and-suspenders for any older/duck-typed profile that doesn't.
    _load_modes = getattr(profile, "load_modes_config", None)
    modes_config = _load_modes() if callable(_load_modes) else None

    # Resolve core tools from policy (always bound to LLM every turn). Namespace
    # tokens (``rag`` / ``rag:*``) declared in a subagent ``*.agent.md`` expand to
    # the concrete tools present in this registry/view before binding.
    _core_names = list(policy["core_tools"])
    if modes_config is not None and modes_config.enabled and modes_config.has_plan_gate():
        # exit_plan_mode is the ONLY escape hatch out of a plan-gate mode (all
        # mutating tools are denied there) — it must be core (always bound), not
        # deferred behind search_tools/load_tools, for ANY agent that declares a
        # plan-gate mode. No tool_policy.yaml edit needed (registry.expand dedupes).
        _core_names.append("mode:exit_plan_mode")
    core_tools = registry.get(registry.expand(_core_names))

    # Don't bind ``search_rag`` when the ``docs`` corpus is empty: an empty RAG index
    # is useless, yet the persona tells the agent to search it, so the model burns a
    # turn on "No documents indexed yet" unprompted. Dropping it here (bind-time)
    # means the model never sees it. It reappears once documents are indexed
    # (``python -m ziro.rag.indexer <path>``) and the graph is rebuilt. The check is
    # a torch-free filesystem probe, so the build stays torch-free (F26).
    from ziro.rag.retriever import rag_has_documents, schedule_reranker_warm

    if not rag_has_documents():
        core_tools = [t for t in core_tools if t.name != "search_rag"]
    else:
        # search_rag is bound: warm its cross-encoder on the embeddings warm thread
        # so the first search doesn't pay the reranker cold load inline (no-op when
        # ZIRO_RAG_RERANK=0). Torch-free to call (import defers to the warm thread).
        schedule_reranker_warm()

    # Meta-tools: the discovery surface — always bound.
    meta_tools = make_meta_tools(
        registry,
        search_k=policy["search_k"],
        max_active=policy["max_active"],
        denylist=policy.get("denylist", []),
    )

    # The tool-output ingestion cap is a compaction concern but applies even when
    # compaction's master flag is off (it bounds a single oversized ToolMessage
    # regardless). When enabled, tighten it to the model's window via
    # ``resolve_tool_message_cap`` so a big tool dump scales per-model.
    _compaction_cfg = profile.load_compaction_config()
    if _compaction_cfg.enabled:
        from ziro.compaction.window import resolve_context_window, resolve_tool_message_cap
        from ziro.core.config import get_default_model

        _prov = provider or profile.provider
        _model = model or profile.model or get_default_model(_prov)
        _window = resolve_context_window(_model, _compaction_cfg, _prov)
        _tool_cap = resolve_tool_message_cap(_window, _compaction_cfg, _model, _prov)
    else:
        _tool_cap = None

    # modes_config resolved above (before core_tools) so the plan-gate core-tool
    # include has it available; reused here unchanged.
    agent_node = make_agent_node(
        llm, registry, core_tools, meta_tools, store, profile, runner=runner,
        modes_config=modes_config,
        soft_budget=policy.get("soft_tool_round_budget"),
        hard_budget=policy.get("hard_tool_round_budget"),
    )
    # F06: per-agent permission policy built from the profile (missing file → safe
    # defaults: enabled, default allow, shell default-deny). Threaded into the
    # dispatch node so each call is gated on its resolved qualified name.
    permission_policy = profile.load_permissions()
    tool_node = make_dynamic_tool_node(
        core_tools,
        meta_tools,
        registry,
        _tool_cap,
        runner=runner,
        permission_policy=permission_policy,
        store=store,
        modes_config=modes_config,
    )

    policies = profile.load_policies()
    # Monorepo phase 3: a SpecProfile can inject GuardrailBackend OBJECTS
    # (ziro.spec.Guardrails); plain AgentProfiles lack the hook.
    _backend_objs = getattr(profile, "guardrail_backend_objects", None)
    evaluator = GuardrailEvaluator.from_policies(
        policies, extra_backends=_backend_objs() if callable(_backend_objs) else None
    )

    # --- Compaction node (optional, gated by compaction_policy.yaml `enabled`) ---
    compaction_node = _build_compaction_node(
        profile, registry, core_tools, meta_tools, store,
        model=model, provider=provider, runner=runner,
    )

    # --- Reflect-memory node (optional, gated by memory_policy.yaml `enabled`) ---
    # Self-Improving Memory: one node on the terminal reply edge before END. A
    # genuine assistant reply routes through it; blocked input and empty-reply
    # fallback keep terminating at END (nothing worth reflecting on).
    reflect_node = _build_reflect_node(profile, store)
    reply_end = "reflect_memory" if reflect_node is not None else END

    graph = StateGraph(AgentState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", tool_node)
    # Empty-reply guard: nudge once, then serve a non-blank fallback.
    graph.add_node("reprompt", make_reprompt_node())
    graph.add_node("reply_fallback", make_reply_fallback_node())
    graph.add_edge("reprompt", "agent")

    # Self-Improving Memory: register the post-turn reflection node + its edge to END.
    if reflect_node is not None:
        graph.add_node("reflect_memory", reflect_node)
        graph.add_edge("reflect_memory", END)

    # The allowed entry branch routes through `compaction` (when enabled) before
    # reaching `agent`; otherwise straight to `agent`. Both START→ and
    # input_guard→ branches must be wired identically.
    entry_target = "compaction" if compaction_node is not None else "agent"
    if compaction_node is not None:
        graph.add_node("compaction", compaction_node)
        graph.add_edge("compaction", "agent")

    if policies.enable_input_guard:
        graph.add_node("input_guard", make_input_guard_node(evaluator))
        graph.add_edge(START, "input_guard")
        graph.add_conditional_edges(
            "input_guard",
            route_after_input_guard,
            {"agent": entry_target, "__guardrail_blocked__": END},
        )
    else:
        graph.add_edge(START, entry_target)

    agent_paths: dict = {"tools": "tools", "reprompt": "reprompt"}
    if policies.enable_output_guard:
        agent_paths["output_guard"] = "output_guard"
        agent_paths["reply_fallback"] = "reply_fallback"
    else:
        # Genuine reply terminus: reflect_memory (if enabled) → END, else END.
        agent_paths[reply_end] = reply_end
        agent_paths["reply_fallback"] = "reply_fallback"
    graph.add_conditional_edges(
        "agent",
        _make_agent_router(policies.enable_output_guard, reply_end=reply_end),
        agent_paths,
    )
    graph.add_edge("tools", "agent")

    if policies.enable_output_guard:
        graph.add_node("output_guard", make_output_guard_node(evaluator))
        graph.add_edge("output_guard", reply_end)  # → reflect_memory (Self-Improving Memory) or END
        graph.add_edge("reply_fallback", "output_guard")
    else:
        graph.add_edge("reply_fallback", END)  # fallback (no real reply) stays → END

    return graph.compile(checkpointer=checkpointer, store=store)
