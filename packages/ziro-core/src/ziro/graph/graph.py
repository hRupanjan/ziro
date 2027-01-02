"""Build and compile the LangGraph agent graph."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from typing import TYPE_CHECKING

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.store.base import BaseStore
from loguru import logger

from ziro.core.trust import one_trust_pass
from ziro.redact import Redactor
from ziro.graph.nodes import (
    _schema_bytes,
    bound_tools,
    core_qualified_names,
    make_agent_node,
    make_dynamic_tool_node,
)
from ziro.graph.state import HOOK_BLOCK_TAG, STOP_CONTINUE_TAG, AgentState, extract_text, is_turn_boundary_human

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
from ziro.hooks.models import HookEvent
from ziro.guardrails import (
    GuardrailEvaluator,
    make_input_guard_node,
    make_output_guard_node,
    route_after_input_guard,
)
from ziro.tools.meta_tools import make_meta_tools
from ziro.code.config import RUN_CODE, CodeMode, load_code_config, turn_mode, usable_mode
from ziro.tools.registry import ToolRegistry

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool

    from ziro.hooks import HookRunner
    from ziro.hooks.models import Hook, HooksConfig, HookSpec
    from ziro.llm.adapter import LLMAdapter
    from ziro.memory.extract import ExtractFn, GraphNode
    from ziro.memory.models import MemoryConfig
    from ziro.modes.models import ModesConfig
    from ziro.permissions.models import PermissionPolicy
    from ziro.secrets import SecretStore
    from ziro.usage import UsageListener
    from ziro.spec import PluginConfig
    from ziro.sources import ProfileLike


def _build_compaction_node(
    profile: ProfileLike,
    registry,
    core_tools,
    meta_tools,
    store,
    model: str | None = None,
    provider: str | None = None,
    runner=None,
    secret_store: "SecretStore | None" = None,
    on_usage: "UsageListener | None" = None,
    code_mode: CodeMode = "off",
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
    from ziro.core.config import get_default_model, get_default_provider, get_summary_llm
    from ziro.graph.nodes import BASE_SYSTEM, code_only_wording, skill_discovery_wording

    _prov = provider or profile.provider or get_default_provider(secret_store)
    model = model or profile.model or get_default_model(_prov)
    window = resolve_context_window(model, cfg, _prov)

    summarizer = None
    if cfg.strategy == "hybrid":
        summarizer = make_summarizer(
            get_summary_llm(
                cfg, model, retry_cfg=profile.load_retry_config(), provider=_prov,
                secret_store=secret_store,
                on_usage=on_usage,
            ),
            cfg,
        )

    core_qnames = core_qualified_names(registry, core_tools)

    def schema_bytes_fn(active_names: list[str]) -> int:
        mode = code_mode
        if mode != "off":
            from langgraph.config import get_config

            mode = turn_mode(mode, get_config().get("configurable") or {})  # the node and the edge both run with one
        offered = bound_tools(registry, core_tools, meta_tools, core_qnames, active_names, mode)
        return _schema_bytes([t for _, t in offered.values()])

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

        base_prompt = skill_discovery_wording(
            BASE_SYSTEM.format(
                intro=(agent_cfg.intro or DEFAULT_INTRO).strip(),
                namespaces=namespace_str,
                soul_prompt=agent_cfg.soul_prompt.strip(),
            ),
            getattr(profile, "skill_discovery", "legacy"),
        )
        if code_mode == "only":
            base_prompt = code_only_wording(base_prompt)
        custom = agent_cfg.system_prompt
        if custom:
            base_prompt = base_prompt + "\n\n## Additional Instructions\n" + custom
        from ziro.graph.nodes import gate_subagent_blocks

        base_prompt = gate_subagent_blocks(base_prompt, "subagent" in namespaces)
        base_system_tokens = count_tokens(base_prompt, model)
    except Exception:
        base_system_tokens = 0

    return make_compaction_node(
        summarizer, cfg, model, window, schema_bytes_fn, store, base_system_tokens,
        runner=runner,
    )


def _build_reflect_node(profile, store, model: str | None = None, provider: str | None = None,
                        secret_store: "SecretStore | None" = None, on_usage: "UsageListener | None" = None):
    """Construct the post-turn reflect_memory node, or return None when disabled.

    Mirrors ``_build_compaction_node``: resolves the per-agent memory policy and
    wires a clean, tool-free reflection LLM (the agent's model → OPENROUTER_MODEL,
    or ``cfg.reflect_model``). Returns ``None`` when ``memory_policy.yaml``
    ``enabled`` is false — the graph then keeps terminating real replies at END.
    """
    cfg = profile.load_memory_config()
    if not cfg.enabled:
        return None
    from ziro.core.config import get_reflection_llm
    from ziro.memory.node import make_reflect_memory_node
    from ziro.memory.reflection import make_reflector

    reflector = make_reflector(
        get_reflection_llm(
            cfg, model or profile.model, retry_cfg=profile.load_retry_config(),
            provider=provider or profile.provider, secret_store=secret_store, on_usage=on_usage,
        ),
        cfg,
    )
    from ziro.memory.ziro_provider import memory_provider_for

    return make_reflect_memory_node(memory_provider_for(profile, store, reflector=reflector), cfg, profile)


def _extraction_llm(
    profile: ProfileLike, cfg: MemoryConfig, model: str | None, provider: str | None,
    secret_store: "SecretStore | None" = None,
    on_usage: "UsageListener | None" = None,
) -> LLMAdapter:
    """Clean, tool-free LLM for fact extraction, with provider and model resolved as ONE pair.

    No ``extract_model``: the graph's active pair, resolved as ``_build_compaction_node``
    does. A ``ModelRef`` carries its own provider, else the one that owns the model id,
    else the active provider.
    """
    from ziro.core.config import get_default_model, get_default_provider
    from ziro.llm.capabilities import provider_of_model
    from ziro.llm.model_tiers import resolve_model_token
    from ziro.llm.registry import build_adapter

    active_provider = provider or profile.provider or get_default_provider(secret_store)
    active_model = model or profile.model or get_default_model(active_provider)
    ref = cfg.extract_model
    if ref is None:
        pair_provider, pair_model = active_provider, active_model
    else:
        pair_provider = ref.provider or provider_of_model(ref.model) or active_provider
        pair_model = ref.model
    return build_adapter(
        pair_provider,
        model=resolve_model_token(pair_model, pair_provider) or pair_model,
        max_tokens=cfg.reflect_max_tokens,
        # Extraction is a short structured task: with the default effort a reasoning
        # model spends the whole output cap thinking and replies with nothing.
        reasoning_effort="none",
        temperature=0.0,
        retry_cfg=profile.load_retry_config(),
        secret_store=secret_store,
        on_usage=on_usage,
    )


def _build_memory_post_node(
    profile: ProfileLike, store: BaseStore, *, model: str | None = None, provider: str | None = None,
    secret_store: "SecretStore | None" = None,
    on_usage: "UsageListener | None" = None,
) -> tuple[GraphNode | None, ExtractFn | None]:
    """The post-turn ``memory_post`` node (C1's reflect node, then background extraction)
    and the extractor it uses, or ``(None, None)`` when memory is disabled.

    The extractor is ``None`` unless ``MemoryConfig.extract``: then the host's
    ``AgentSpec.extractor`` when set, else the default LLM extractor.
    """
    reflect = _build_reflect_node(profile, store, model, provider, secret_store=secret_store, on_usage=on_usage)
    if reflect is None:
        return None, None
    from ziro.memory.extract import make_llm_extractor, make_memory_post_node
    from ziro.memory.ziro_provider import memory_provider_for

    cfg = profile.load_memory_config()
    extractor: ExtractFn | None = None
    if cfg.extract:
        extractor = getattr(getattr(profile, "spec", None), "extractor", None) or make_llm_extractor(
            _extraction_llm(profile, cfg, model, provider, secret_store=secret_store, on_usage=on_usage)
        )
    node = make_memory_post_node(
        reflect, provider=memory_provider_for(profile, store), cfg=cfg, profile=profile, extractor=extractor
    )
    return node, extractor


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
    A steer (F58) is part of the running turn, so the streak keeps counting past it.
    """
    streak = 0
    for m in reversed(msgs):
        if getattr(m, "type", None) == "ai":
            if _is_empty_reply(m):
                streak += 1
                continue
            break
        # Skip the synthetic nudges and the steers, which belong to this same turn.
        if getattr(m, "type", None) == "human" and not is_turn_boundary_human(m):
            continue
        break
    return streak


def _make_agent_router(
    enable_output_guard: bool,
    max_reprompts: int = MAX_EMPTY_REPROMPTS,
    reply_end: str = END,
):
    # When no output guard, a genuine reply terminates at ``reply_end`` —
    # ``memory_post`` if memory is enabled, otherwise END (Self-Improving Memory).
    final = "output_guard" if enable_output_guard else reply_end

    def route(state: AgentState) -> str:
        msgs = state["messages"]
        last = msgs[-1]
        if getattr(last, "additional_kwargs", {}).get(STOP_CONTINUE_TAG):
            return "agent"  # a Stop hook kept the turn going; output_guard and memory_post wait for the real end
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


def _fold_plugin_hooks(hooks_cfg, gate, *, headless: bool, keep: "Callable[[HookSpec], bool] | None" = None):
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
        plugin_hooks = [h for h in plugin_hooks if h.plugin_id in permitted and (keep is None or keep(h))]
        if not plugin_hooks:
            return hooks_cfg
        return hooks_cfg.model_copy(update={"hooks": [*hooks_cfg.hooks, *plugin_hooks]})
    except Exception:  # noqa: BLE001 — plugin surfacing must never break the build
        return hooks_cfg


def _route_after_context(state: AgentState) -> str:
    """A UserPromptSubmit hook refusal ends the turn before any model call."""
    messages = state.get("messages") or []
    last = messages[-1] if messages else None
    return END if isinstance(last, AIMessage) and last.additional_kwargs.get(HOOK_BLOCK_TAG) else "agent"


def _is_manual_compact(config: RunnableConfig) -> bool:
    return (config.get("configurable") or {}).get("compact_manual") is not None


def _make_route_start(first: str):
    """`/compact` (D96) goes straight to the compaction node; every other turn takes today's first node."""

    def _route_start(state: AgentState, config: RunnableConfig) -> str:
        return "compaction" if _is_manual_compact(config) else first

    return _route_start


def _route_after_compaction(state: AgentState, config: RunnableConfig) -> str:
    """A `/compact` run ends after compaction: no context run, no model call."""
    return END if _is_manual_compact(config) else "context"


def _route_after_tools(state: AgentState, otherwise: str = "agent") -> str:
    """A PostToolBatch hook block ends the turn: it never reaches the next model call."""
    messages = state.get("messages") or []
    last = messages[-1] if messages else None
    return END if isinstance(last, AIMessage) and last.additional_kwargs.get(HOOK_BLOCK_TAG) else otherwise


def mcp_hook_access(registry: ToolRegistry, policy: PermissionPolicy, modes_config: ModesConfig | None):
    """What an `mcp_tool` hook may call: an MCP-only tool lookup, and the F06 allow check. A hook cannot ask the
    human and holds no grants, so only a tool every execution mode would run unprompted passes."""
    from ziro.modes.models import ModeSpec
    from ziro.permissions.mode import apply_mode

    modes = modes_config.modes if modes_config is not None and modes_config.enabled and modes_config.modes \
        else [ModeSpec(name="normal", preset="passthrough")]
    mutating = tuple(modes_config.mutating_globs) if modes_config else ("fs_write:*", "shell:*")

    def lookup(qualified: str) -> BaseTool | None:
        return next(iter(registry.get([qualified])), None) if registry.source_of(qualified) == "mcp" else None

    def allowed(qualified: str) -> bool:
        source = registry.source_of(qualified)
        return all(apply_mode(policy, m, qualified, source, set(), set(), mutating).action == "allow" for m in modes)

    return lookup, allowed


CHILD_HOOK_EVENTS = frozenset({
    HookEvent.pre_tool, HookEvent.permission_request, HookEvent.permission_denied, HookEvent.post_tool,
    HookEvent.post_tool_batch, HookEvent.task_created, HookEvent.task_completed})
"""The only events a plugin or code hook fires for inside a child (8.2); session-level events stay with the root."""


def build_hook_runner(
    profile: ProfileLike, *, headless: bool, top_level: bool, child_hooks: "HooksConfig | None" = None,
    plugin_gate: "PluginConfig | None" = None, code_hooks: "Sequence[Hook]" = (),
    active_ids: "Collection[str] | None" = None,
) -> "HookRunner":
    """The runner a session shares (top level), or a child's own.

    Top level: native hooks, then trust-gated plugin hooks and the profile's code hooks. A child (8.2) gets
    its profile's native hooks (every event, as before), the root's plugin hooks and code hooks (``plugin_gate``,
    ``active_ids`` and ``code_hooks`` are the root's) limited to ``CHILD_HOOK_EVENTS``, and ``child_hooks``, its
    file's own block. Plugin hooks are headless-inert inside the surfacer either way."""
    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.models import HooksConfig

    loader = getattr(profile, "load_hooks_config", None)  # a minimal profile has no native hooks
    hooks_cfg = loader() if loader is not None else HooksConfig()
    if top_level:
        from ziro.plugins.discovery import _resolve_plugin_gate

        hooks_cfg = _fold_plugin_hooks(hooks_cfg, _resolve_plugin_gate(profile), headless=headless)
        code = tuple(getattr(profile, "code_hooks", ()))
    else:
        hooks_cfg = _fold_plugin_hooks(
            hooks_cfg, plugin_gate, headless=headless,
            keep=lambda h: h.event in CHILD_HOOK_EVENTS and (active_ids is None or h.plugin_id in active_ids))
        if child_hooks is not None:
            hooks_cfg = hooks_cfg.model_copy(update={"hooks": [*hooks_cfg.hooks, *child_hooks.hooks]})
        code = tuple(h for h in code_hooks if h.event in CHILD_HOOK_EVENTS)
    return HookRunner(
        HookRegistry.from_config(hooks_cfg), code_hooks=code,
        max_context_chars=hooks_cfg.max_context_chars_per_hook, headless=headless, top_level=top_level)


@one_trust_pass()
def build_graph(
    llm,
    store: BaseStore,
    checkpointer,
    registry: ToolRegistry | None = None,
    profile: ProfileLike | None = None,
    model: str | None = None,
    provider: str | None = None,
    register_interrupt_runner: bool = True,
    headless: bool = False,
    hook_runner: "HookRunner | None" = None,
    secret_store: "SecretStore | None" = None,
    on_usage: "UsageListener | None" = None,
):
    """Compile the agent graph.

    Args:
        llm: Bound LLM instance.
        store: Long-term memory store.
        checkpointer: Thread-level checkpoint backend.
        registry: Pre-built ToolRegistry (local + MCP tools already ingested).
                  If None, a local-only registry is built automatically — useful
                  for tests and offline runs where MCP is not needed.
        profile: ProfileLike selecting per-agent config (persona, tool policy,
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
        hook_runner: the session's shared runner (``build_hook_runner``). None builds one for this graph.
    """
    if profile is None:
        from ziro.core.agent_profiles import get_agent_profile

        profile = get_agent_profile("default")

    policy = profile.load_tool_policy()

    # ── Hooks: one runner per session; empty registry → no-op on the hot path ──
    # F33.5: plugin hooks and code hooks reach TOP-LEVEL builds only (a child/subagent build passes
    # register_interrupt_runner=False and never inherits third-party hooks). A plugin hook is gated by this
    # agent's plugin-config policy at fold time (see _fold_plugin_hooks), so no runtime gate is needed.
    runner = hook_runner or build_hook_runner(
        profile, headless=headless, top_level=register_interrupt_runner)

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
    _core_names = list(policy.core_tools)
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
        # search_rag is bound: warm the embeddings + its cross-encoder in the
        # background so the first search doesn't pay the load inline (the only
        # launch-time warm left; tools and skills search by keyword). Cheap to call.
        schedule_reranker_warm()

    # The tool-output ingestion cap is a compaction concern but applies even when
    # compaction's master flag is off (it bounds a single oversized ToolMessage
    # regardless). When enabled, tighten it to the model's window via
    # ``resolve_tool_message_cap`` so a big tool dump scales per-model.
    from ziro.core.config import get_default_model, get_default_provider

    _prov = provider or profile.provider or get_default_provider(secret_store)
    _model = model or profile.model or get_default_model(_prov)
    _compaction_cfg = profile.load_compaction_config()
    if _compaction_cfg.enabled:
        from ziro.compaction.window import resolve_context_window, resolve_tool_message_cap

        _window = resolve_context_window(_model, _compaction_cfg, _prov)
        _tool_cap = resolve_tool_message_cap(_window, _compaction_cfg, _model, _prov)
    else:
        _tool_cap = None

    # F60: `run_code`, when the agent's `code` setting asks for it and this machine can run it. It is no tool of
    # the registry, which child graphs share: each graph makes its own, from its own agent's setting.
    code_mode, code_off = usable_mode(profile)
    if code_mode != "off" and any(t.name == RUN_CODE for t in core_tools):
        code_mode, code_off = "off", f"another tool is already called {RUN_CODE}"
    code = None
    if code_mode != "off":
        from ziro.code.tool import CodeTools

        code = CodeTools(load_code_config(profile), registry, core_tools, _tool_cap)

    # Meta-tools: the discovery surface — always bound.
    meta_tools = make_meta_tools(
        registry,
        search_k=policy.search_k,
        max_active=policy.max_active,
        denylist=policy.denylist,
        load_reply=code.load_reply if code is not None else None,
    )
    if code is not None:
        meta_tools.append(code.tool)
        code.meta_tools = meta_tools

    policies = profile.load_policies()
    # Monorepo phase 3: a SpecProfile can inject GuardrailBackend OBJECTS
    # (ziro.spec.Guardrails); plain AgentProfiles lack the hook. Built before the
    # agent node because `agent_node` guards a mid-turn steer's text with the same
    # input rules the turn's own input passed.
    _backend_objs = getattr(profile, "guardrail_backend_objects", None)
    evaluator = GuardrailEvaluator.from_policies(
        policies, extra_backends=_backend_objs() if callable(_backend_objs) else None,
        secret_store=secret_store,
        on_usage=on_usage,
    )

    # modes_config resolved above (before core_tools) so the plan-gate core-tool
    # include has it available; reused here unchanged.
    agent_node = make_agent_node(
        llm, registry, core_tools, meta_tools, store, profile, runner=runner,
        modes_config=modes_config,
        soft_budget=policy.soft_tool_round_budget,
        hard_budget=policy.hard_tool_round_budget,
        model=_model, provider=_prov,
        input_guard=evaluator if policies.enable_input_guard else None,
        code=code,
        code_off=f"code.mode: {load_code_config(profile).mode} has no effect: {code_off}" if code_off else "",
    )
    # F06: per-agent permission policy built from the profile (missing file → safe
    # defaults: enabled, default allow, shell default-deny). Threaded into the
    # dispatch node so each call is gated on its resolved qualified name.
    permission_policy = profile.load_permissions()
    runner.tool_source = registry.source_of
    runner.secret_store = secret_store
    runner.on_usage = on_usage
    runner.tool_lookup, runner.tool_allowed = mcp_hook_access(registry, permission_policy, modes_config)  # `mcp_tool` hooks
    tool_node = make_dynamic_tool_node(
        core_tools,
        meta_tools,
        registry,
        _tool_cap,
        runner=runner,
        permission_policy=permission_policy,
        store=store,
        modes_config=modes_config,
        redactor=Redactor(secret_store),
        load_shell_config=getattr(profile, "load_shell_config", None),
        code=code,
    )

    # --- Compaction node (optional, gated by compaction_policy.yaml `enabled`) ---
    compaction_node = _build_compaction_node(
        profile, registry, core_tools, meta_tools, store,
        model=model, provider=provider, runner=runner, secret_store=secret_store, on_usage=on_usage, code_mode=code_mode,
    )

    from ziro.context.node import make_context_node
    from ziro.context.providers import HooksContextProvider, builtin_providers, merge_providers
    from ziro.memory.ziro_provider import memory_provider_for

    host_providers = getattr(getattr(profile, "spec", None), "context", ())
    context_node = make_context_node(
        merge_providers(
            [*builtin_providers(memory_provider_for(profile, store), modes_config), HooksContextProvider(runner, modes_config)],
            host_providers,
        ),
        profile,
    )

    # --- memory_post node (optional, gated by memory_policy.yaml `enabled`) ---
    # Self-Improving Memory: one node on the terminal reply edge before END (reflection,
    # then background extraction). A genuine assistant reply routes through it; blocked
    # input and empty-reply fallback keep terminating at END (nothing worth keeping).
    memory_post_node, extractor = _build_memory_post_node(
        profile, store, model=model, provider=provider, secret_store=secret_store, on_usage=on_usage)
    reply_end = "memory_post" if memory_post_node is not None else END
    if compaction_node is not None and extractor is not None:
        # Hand the span compaction drops to the extractor before it is lost.
        from ziro.memory.extract import make_drop_handler, wrap_compaction

        compaction_node = wrap_compaction(
            compaction_node,
            make_drop_handler(
                extractor=extractor,
                provider=memory_provider_for(profile, store),
                cfg=profile.load_memory_config(),
                profile=profile,
            ),
        )

    graph = StateGraph(AgentState)
    graph.add_node("agent", agent_node)
    graph.add_node("context", context_node)
    graph.add_conditional_edges("context", _route_after_context, {"agent": "agent", END: END})
    graph.add_node("tools", tool_node)
    # Empty-reply guard: nudge once, then serve a non-blank fallback.
    graph.add_node("reprompt", make_reprompt_node())
    graph.add_node("reply_fallback", make_reply_fallback_node())
    graph.add_edge("reprompt", "agent")

    # Self-Improving Memory: register the post-turn memory node + its edge to END.
    if memory_post_node is not None:
        graph.add_node("memory_post", memory_post_node)
        graph.add_edge("memory_post", END)

    # The allowed entry branch routes through `compaction` (when enabled) before
    # reaching `agent`; otherwise straight to `agent`. Both START→ and
    # input_guard→ branches must be wired identically.
    entry_target = "compaction" if compaction_node is not None else "context"
    if compaction_node is not None:
        graph.add_node("compaction", compaction_node)
        graph.add_conditional_edges("compaction", _route_after_compaction, {"context": "context", END: END})

    # @refs: expand non-media references into a read_file/glob_files pair before
    # the first model call. A no-op on ordinary turns (no ziro_refs tag).
    from ziro.graph.refs_node import make_expand_refs_node

    graph.add_node(
        "expand_refs",
        make_expand_refs_node(
            [q for q in registry.expand(_core_names) if registry.get([q])],
            profile.load_fs_config(), permission_policy,
            profile.load_attachment_config(),
            code_mode,
        ),
    )
    graph.add_edge("expand_refs", entry_target)
    entry_target = "expand_refs"

    first_node = "input_guard" if policies.enable_input_guard else entry_target
    if compaction_node is not None:
        graph.add_conditional_edges(START, _make_route_start(first_node), {"compaction": "compaction", first_node: first_node})
    if policies.enable_input_guard:
        graph.add_node("input_guard", make_input_guard_node(evaluator))
        if compaction_node is None:
            graph.add_edge(START, "input_guard")
        graph.add_conditional_edges(
            "input_guard",
            route_after_input_guard,
            {"agent": entry_target, "__guardrail_blocked__": END},
        )
    elif compaction_node is None:
        graph.add_edge(START, entry_target)

    agent_paths: dict = {"tools": "tools", "reprompt": "reprompt", "agent": "agent"}
    if policies.enable_output_guard:
        agent_paths["output_guard"] = "output_guard"
        agent_paths["reply_fallback"] = "reply_fallback"
    else:
        # Genuine reply terminus: memory_post (if enabled) → END, else END.
        agent_paths[reply_end] = reply_end
        agent_paths["reply_fallback"] = "reply_fallback"
    graph.add_conditional_edges(
        "agent",
        _make_agent_router(policies.enable_output_guard, reply_end=reply_end),
        agent_paths,
    )
    # After a tool round, re-check the window before the next model call: a long
    # single turn (a coder fixing 20 modules) otherwise never compacts. Routed
    # only when over the trigger, so ordinary rounds stay two graph steps.
    needs = getattr(compaction_node, "needs_compaction", None)
    if needs is not None:
        graph.add_conditional_edges(
            "tools", lambda s: _route_after_tools(s, "compaction" if needs(s) else "agent"),
            {"compaction": "compaction", "agent": "agent", END: END},
        )
    else:
        graph.add_conditional_edges("tools", _route_after_tools, {"agent": "agent", END: END})

    if policies.enable_output_guard:
        graph.add_node("output_guard", make_output_guard_node(evaluator))
        graph.add_edge("output_guard", reply_end)  # → memory_post (Self-Improving Memory) or END
        graph.add_edge("reply_fallback", "output_guard")
    else:
        graph.add_edge("reply_fallback", END)  # fallback (no real reply) stays → END

    return graph.compile(checkpointer=checkpointer, store=store)
