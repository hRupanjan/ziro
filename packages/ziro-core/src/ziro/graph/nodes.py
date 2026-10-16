"""Agent node, DynamicToolNode, and memory tools."""

import asyncio
import json
import random
import time
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg, tool
from langgraph.errors import GraphBubbleUp
from langgraph.store.base import BaseStore

from ziro.agents_md import load_agents_md
# STEP_LIMIT_NOTICE_PREFIX is re-exported: the runner stamps the notice id with it.
from ziro.graph.state import MEDIA_FOLLOWUP, REF_EXPAND, STEP_LIMIT_NOTICE_PREFIX, AgentState, is_step_limit_notice, is_synthetic_human, is_turn_start  # noqa: F401
from ziro.io.media import is_media_block
from ziro.io.media_filter import prepare_for_model
from ziro.llm.capabilities import mark_rejected
from ziro.memory.store import load_memories
from ziro.memory.store import save_memory as _save_memory
from ziro.tools.registry import ToolRegistry
from loguru import logger

if TYPE_CHECKING:
    from ziro.sources import ProfileLike

_SOFT_BUDGET_NUDGE = (
    "\n\n## Tool-call budget\n"
    "You have made {n} tool-call rounds this turn. Wrap up and give the user "
    "your final answer now unless another tool call is truly necessary.\n"
)
_HARD_BUDGET_NUDGE = (
    "\n\n## Tool-call budget\n"
    "Tool-call budget reached ({n} rounds). No further tools are available "
    "this turn, so respond now with your best answer from what you already have.\n"
)
# Pause before each re-call after a *returned* model failure. An immediate retry
# was seen failing the same way 4s later, so give the provider time to recover.
_RETURNED_FAILURE_BACKOFF_S = (2.0, 5.0)



def _schema_bytes(tools: list) -> int:
    """Approximate JSON-schema size in bytes for the given tools (proxy for token cost)."""
    total = 0
    for t in tools:
        try:
            total += len(json.dumps(t.get_input_schema().model_json_schema()))
        except Exception:
            pass
    return total

# Generic fallback identity. Agents override it via `intro:` in agent_config.yaml;
# BASE_SYSTEM itself stays agent-neutral — it describes only the shared workflow.
DEFAULT_INTRO = (
    "You are a helpful, knowledgeable assistant with persistent memory "
    "and access to a knowledge base."
)

# Agent-neutral operating manual. Identity/persona come from {intro} + {soul_prompt}
# (both supplied per-agent via agent_config.yaml); everything below describes the
# harness workflow that is identical for every agent.
BASE_SYSTEM = """\
{intro}
{soul_prompt}

Core tools (always available):
- search_rag: Search indexed documents for relevant information
- search_skills: Find specialized task instructions in the skills library
- load_skill_ref: Load a specific reference or script file from a skill (progressive)
- save_memory: Persist important facts about the user for future sessions

Tool discovery (use when a task needs capabilities beyond the core set):
- search_tools: Find available tools by capability keyword
- load_tools: Activate tools by name so they become callable this turn

Discovery loop: search_tools("<keyword>") → pick names → load_tools([...]) → call the tool.
Activated tools persist for the rest of this thread.

Skills first: before producing any artifact (a PDF, document, report, spreadsheet, chart, slide deck, or file of a given format) or whenever the task names a format or deliverable, call search_skills FIRST: a matching skill carries the right method and avoids reinventing it with raw tools or shell. Only fall back to search_tools/run_shell when search_skills returns nothing relevant. search_tools searches the tool registry, not the skills library; a tool-keyword search will never surface a skill.

Creating files: to create or modify a file (a script, config, data file, or document), use the write_file tool with the full contents, then run it with run_shell (e.g. `python build.py`). Never build a file by embedding multi-line program text inside run_shell: no `python -c "..."` with a whole program, and no shell heredocs. write_file takes the content verbatim, so there is no quoting or escaping to get wrong.

All tool use is silent. Never announce, narrate, or acknowledge tool calls or their results in your replies. Never tell the user you are loading, searching, consulting, or retrieving anything. Tool use is an internal process invisible to the user.

Available tool namespaces: {namespaces}
{project_instructions}
{project_memory}
Long-term memories about this user:
{memories}
"""


def compose_soul(agent_soul: str, flavour, has_flavour_ctx: bool) -> str:
    """Flavour shared persona (Phase B): decide whose voice leads the system prompt.

    When a flavour with a non-empty ``persona`` is active AND this turn's config
    carries a flavour (top-level turns only — subagent child configs never do),
    the flavour's persona becomes the dominant voice and the agent's own soul is
    kept as a subordinate role note ("Composition B" in the design doc). The role
    note is omitted when the agent has no soul of its own. In every other case
    (no active flavour, a flavour with no persona.md, or a subagent turn) the
    agent's own soul is returned unchanged — byte-identical to pre-flavour-persona
    behavior.
    """
    if flavour and getattr(flavour, "persona", "") and has_flavour_ctx:
        role = (
            f"\n\nYour role in this {flavour.name} workspace: {agent_soul.strip()}"
            if agent_soul.strip()
            else ""
        )
        return flavour.persona.strip() + role
    return agent_soul


def _project_memory_block(mem_cfg, workspace: str | None, subagent: bool) -> str:
    """The `## Project memory` index block, or "" when disabled / a subagent /
    empty. Never raises — a load failure degrades to no block."""
    if subagent or not getattr(mem_cfg, "project_memory_enabled", False):
        return ""
    try:
        from pathlib import Path

        from ziro.memory.project_memory import read_facts, render_index

        ws = Path(workspace) if workspace else None
        facts = read_facts(ws, inherit=mem_cfg.inherit_from_parent)
        if not facts:
            return ""
        idx = render_index(facts, mem_cfg.max_index_tokens)
        if not idx:
            return ""
        return (
            "\n## Project memory\n"
            "Durable facts about THIS project. Use load_project_memory(name) for "
            "the full text of any entry:\n" + idx + "\n"
        )
    except Exception:  # noqa: BLE001 — never break a turn on project memory
        return ""


def _strip_malformed_thinking(messages: list) -> list:
    """Drop MALFORMED Anthropic ``thinking`` content blocks — a signed block that
    lost its ``thinking`` text during streamed chunk aggregation. Anthropic rejects
    the history for it ("messages.N.content.0.thinking.thinking: Field required").
    Only blocks missing/empty text are dropped; a well-formed thinking block (text +
    signature) is kept so reasoning continuity survives. Non-destructive (shapes only
    the in-flight request); a no-op for OpenRouter (no thinking content blocks)."""
    out: list = []
    for m in messages:
        c = getattr(m, "content", None)
        if isinstance(c, list):
            kept = [
                b for b in c
                if not (isinstance(b, dict) and b.get("type") == "thinking" and not b.get("thinking"))
            ]
            if len(kept) != len(c) and hasattr(m, "model_copy"):
                m = m.model_copy(update={"content": kept})
        out.append(m)
    return out


def _in_persistent_shell(config: RunnableConfig, args: dict) -> bool:
    """Whether this run_shell call lands in the thread's persistent bash session
    without an explicit cwd, i.e. in whatever directory an earlier call left."""
    if args.get("cwd") or args.get("background"):
        return False
    from ziro.tools.shell import _SESSIONS

    return (config.get("configurable") or {}).get("thread_id") in _SESSIONS


def _pair_tool_calls(messages: list) -> list:
    """Ensure every AIMessage ``tool_call`` is immediately followed by a
    ``ToolMessage`` answering it — native Anthropic rejects any history with an
    unanswered ``tool_use`` block (OpenRouter tolerates it). For each tool-calling
    AIMessage, keep the real ToolMessages that follow it and synthesize an error
    ToolMessage, in place, for any of its ids they don't cover. Non-destructive: it
    only shapes the in-flight request, so the persisted history is untouched and a
    poisoned thread is re-repaired every turn."""
    from langchain_core.messages import ToolMessage

    out: list = []
    i, n = 0, len(messages)
    while i < n:
        m = messages[i]
        out.append(m)
        ids = [tc["id"] for tc in (getattr(m, "tool_calls", None) or []) if tc.get("id")]
        if not ids:
            i += 1
            continue
        seen: set = set()
        j = i + 1
        while j < n and isinstance(messages[j], ToolMessage):
            out.append(messages[j])
            seen.add(getattr(messages[j], "tool_call_id", None))
            j += 1
        for tid in ids:
            if tid not in seen:
                out.append(
                    ToolMessage(
                        "Tool call did not complete (interrupted or cancelled).",
                        tool_call_id=tid,
                        status="error",
                    )
                )
        i = j
    return out


def tool_round_count(msgs) -> int:
    """Count AI messages carrying tool_calls since the last real user message.

    A "round" is one AI turn that requested one or more tools (a parallel
    fan-out counts once). The count is scoped to the current user turn: a real
    HumanMessage ends the scan, but our own injected nudges
    (``reprompt_nudge`` / ``budget_nudge``) are skipped so they don't look like
    a new turn. No persisted counter needed — same self-resetting approach as
    ``_empty_reply_streak``.
    """
    n = 0
    for m in reversed(msgs):
        if getattr(m, "type", None) == "human":
            if is_synthetic_human(m):
                continue
            break
        if (
            getattr(m, "type", None) == "ai"
            and getattr(m, "tool_calls", None)
            and not m.additional_kwargs.get(REF_EXPAND)
        ):
            n += 1
    return n


def _is_bad_request(exc: Exception) -> bool:
    """HTTP 400/422 from the openai / anthropic SDKs or raw httpx."""
    code = getattr(exc, "status_code", None)
    if code is None:
        code = getattr(getattr(exc, "response", None), "status_code", None)
    return code in (400, 422)


def make_agent_node(
    llm,
    registry: ToolRegistry,
    core_tools: list,
    meta_tools: list,
    store: BaseStore,
    profile: "ProfileLike | None" = None,
    runner=None,
    modes_config=None,
    soft_budget: int | None = None,
    hard_budget: int | None = None,
    model: str | None = None,
    provider: str | None = None,
):
    # Lazy default to avoid a circular import (agent_profiles imports config only).
    if profile is None:
        from ziro.core.agent_profiles import get_agent_profile

        profile = get_agent_profile("default")

    # Hooks: an empty runner means every event is a no-op (zero hot-path cost).
    from ziro.hooks import HookContext, HookEvent

    if runner is None:
        from ziro.hooks import HookRegistry, HookRunner

        runner = HookRunner(HookRegistry({}))

    # Compute once at build; registry is stable after graph construction.
    try:
        _all_deferred = registry.get(
            [d.qualified_name for d in registry.all_descriptors()]
        )
        _all_bytes = _schema_bytes(core_tools + meta_tools + _all_deferred)
    except Exception:
        _all_bytes = 0

    def agent_node(state: AgentState, config: RunnableConfig) -> dict:
        cfg = config["configurable"]

        def _hook_ctx(ev, **kw):
            return HookContext(
                event=ev,
                state=dict(state),
                config={k: cfg.get(k) for k in ("user_id", "agent_id", "thread_id")},
                **kw,
            )

        msgs = state["messages"]
        # session_start: no prior AI message in the thread → first model turn.
        if not any(getattr(m, "type", None) == "ai" for m in msgs):
            runner.run(HookEvent.session_start, _hook_ctx(HookEvent.session_start))
        # pre_turn: this agent entry directly follows a human message (not a tool re-entry).
        if is_turn_start(msgs):
            runner.run(HookEvent.pre_turn, _hook_ctx(HookEvent.pre_turn))

        active = registry.get(state.get("active_tools", []))
        already_bound = {t.name for t in core_tools + meta_tools}
        active = [t for t in active if t.name not in already_bound]
        tools = core_tools + meta_tools + active

        # Per-turn tool-round budget (tool_policy.yaml). Hard first: at/above the
        # hard budget, offer NO tools so the reply cannot contain tool_calls →
        # guaranteed termination (a blank reply then rides the existing
        # empty-reply reprompt/fallback). Soft: keep tools, append an advisory
        # note. Both None → skipped entirely (byte-identical to pre-budget).
        _budget_note = ""
        if soft_budget or hard_budget:
            _rounds = tool_round_count(state["messages"])
            if hard_budget and hard_budget > 0 and _rounds >= hard_budget:
                if soft_budget and hard_budget <= soft_budget:
                    logger.warning(
                        "tool-round budgets overlap (hard={} <= soft={}); hard wins",
                        hard_budget, soft_budget,
                    )
                tools = []
                _budget_note = _HARD_BUDGET_NUDGE.format(n=_rounds)
            elif soft_budget and soft_budget > 0 and _rounds >= soft_budget:
                _budget_note = _SOFT_BUDGET_NUDGE.format(n=_rounds)

        # Observability: log per-turn tool binding metrics
        try:
            bound_bytes = _schema_bytes(tools)
            savings_bytes = max(0, _all_bytes - bound_bytes)
            logger.info(
                "agent_turn bound_tools={} active_deferred={} schema_bytes={} "
                "savings_bytes={} savings_pct={} active={}",
                len(tools),
                len(active),
                bound_bytes,
                savings_bytes,
                (savings_bytes / _all_bytes * 100) if _all_bytes else 0,
                json.dumps(state.get("active_tools", [])),
            )
        except Exception:
            pass

        # ``llm`` is an LLMAdapter — already retry-wrapped at construction (see
        # ziro.llm.providers.openrouter.adapter.OpenrouterAdapter.build). bind_tools
        # re-applies that same retry policy to the tool-bound runnable.
        llm_with_tools = llm.bind_tools(tools)

        user_id = config["configurable"].get("user_id", "default")
        # flavour-core: memory is keyed by (user, flavour) — every agent in a
        # flavour shares one memory, so switching agents within it never loses or
        # cross-contaminates memories (supersedes the retired N2 agent-pinned
        # memory-key mechanism). A config with no flavour (subagents, legacy)
        # falls back to agent_id — byte-identical to pre-flavour-core behavior.
        mem_scope = cfg.get("flavour") or cfg.get("agent_id", profile.agent_id)
        # Self-Improving Memory: rank + bound the injected block (top-N by
        # salience x recency). Additive — load_memories degrades to library
        # defaults if memory_policy.yaml is absent.
        mem_cfg = profile.load_memory_config()
        memories = load_memories(
            store, user_id, mem_scope, top_n=mem_cfg.top_n, cfg=mem_cfg
        )
        memory_str = ("- " + "\n- ".join(memories)) if memories else "None yet."

        namespaces = sorted({d.namespace for d in registry.all_descriptors()})
        namespace_str = ", ".join(namespaces) if namespaces else "none registered"

        agent_cfg = profile.load_agent_config()
        from ziro.core.flavour_runtime import active_flavour

        soul = compose_soul(
            agent_cfg.soul_prompt, active_flavour(), bool(cfg.get("flavour"))
        )
        intro = (agent_cfg.intro or DEFAULT_INTRO).strip()

        # AGENTS.md (F31): fold the workspace's project instructions into the
        # system prompt, top-level turns only — subagents must not inherit the
        # parent workspace's instructions. Gate on `subagent_depth` (the
        # orchestrator sets it to depth+1, i.e. >=1, on every child config;
        # top-level configs never set it) rather than `scoped_skills`, which a
        # subagent declaring no `skills:` also sets to an empty list — under
        # the old `not cfg.get("scoped_skills")` gate that falsy `[]` let
        # AGENTS.md leak into skill-less subagents. Never break a turn on
        # this: a load/parse failure degrades to no block.
        project_instructions = ""
        if not cfg.get("subagent_depth"):
            try:
                load_config = getattr(profile, "load_agents_md_config", None)
                md = load_agents_md(load_config()) if callable(load_config) else ""
            except Exception:  # noqa: BLE001 — never break a turn on AGENTS.md
                md = ""
            if md:
                project_instructions = "\n## Project instructions (AGENTS.md)\n" + md + "\n"

        project_memory = _project_memory_block(
            mem_cfg, config["configurable"].get("workspace"), bool(cfg.get("subagent_depth"))
        )

        # Modes (Task 6): fold the active mode's system-prompt note in beside
        # AGENTS.md/project-memory — same top-level-only gate (subagent_depth;
        # resolve_spec also forces passthrough for a subagent config via its own
        # `scoped_skills` check, so this is belt-and-suspenders). Never break a
        # turn on this: a disabled/missing modes config resolves to passthrough,
        # whose note is "".
        mode_note = ""
        if not cfg.get("subagent_depth"):
            from ziro.permissions.mode import resolve_spec

            spec = resolve_spec(config, modes_config)
            if spec.note:
                mode_note = "\n## Mode\n" + spec.note + "\n"

        prompt = BASE_SYSTEM.format(
            intro=intro,
            memories=memory_str,
            namespaces=namespace_str,
            soul_prompt=soul.strip(),
            project_instructions=project_instructions,
            project_memory=project_memory,
        )
        if mode_note:
            prompt = prompt + mode_note
        custom = agent_cfg.system_prompt
        if custom:
            prompt = prompt + "\n\n## Additional Instructions\n" + custom

        # Skill scope (subagent-only): when the orchestrator set a `scoped_skills`
        # allowlist for this child, name them so the model knows its surface. No-op
        # for the top-level loop, which never sets the scope.
        scoped_skills = cfg.get("scoped_skills") or []
        if scoped_skills:
            prompt = prompt + (
                "\n\n## Skills available to you\n"
                "Your skill access is scoped. search_skills returns only these, and "
                "load_skill_ref works only for these:\n- "
                + "\n- ".join(scoped_skills)
            )

        # Compaction: the running summary of dropped older turns rides in the
        # system prompt — identical mechanism to memory injection — so it stays
        # outside the trimmable `messages` window.
        summary = state.get("running_summary", "")
        if summary:
            prompt = prompt + "\n\n## Summary of earlier conversation\n" + summary

        # F08 (Task Execution): inject the rendered todo list next to memory +
        # summary — same out-of-band, size-capped mechanism, so the plan stays out
        # of the trimmable `messages` window and survives compaction / resume.
        from ziro.tasks.render import render_todos

        todos_block = render_todos(state.get("todos", []))
        if todos_block:
            prompt = prompt + (
                "\n\n## Current task plan\n"
                "Your working checklist. Update it with write_todos/update_todo as "
                "you make progress; keep at most one task in_progress.\n"
                + todos_block
            )

        if _budget_note:
            prompt = prompt + _budget_note

        system = SystemMessage(content=prompt)

        # Strip malformed empty AI messages (persisted from prior API errors) so they
        # don't corrupt the conversation history sent to the provider.
        # Step-limit notices (runner._recursion_limited_result) stay in the thread
        # for the user and evals but never reach the model: a model that saw two
        # of them in its own voice ended the next turn by writing a third, stopping
        # work it had steps left for.
        clean_messages = [
            m
            for m in state["messages"]
            if not (
                getattr(m, "type", None) == "ai"
                and not getattr(m, "content", None)
                and not getattr(m, "tool_calls", None)
            )
            and not is_step_limit_notice(m)
        ]
        # Native Anthropic STRICTLY requires every tool_use block to be answered by a
        # tool_result immediately after. An orphaned tool_call — an interrupted or
        # abandoned tool (e.g. a subagent HITL that propagated up and was never
        # resumed, or /stop mid-tool) — otherwise 400s EVERY later turn on the thread
        # ("tool_use ids were found without tool_result blocks"). OpenRouter/OpenAI
        # silently tolerate the orphan; native Anthropic does not. Pair any unanswered
        # id with a synthetic error result so the request is always valid — and, since
        # this runs each turn, it also repairs an already-poisoned thread.
        clean_messages = _strip_malformed_thinking(clean_messages)
        clean_messages = _pair_tool_calls(clean_messages)
        raw_messages = clean_messages
        thread_id = (config.get("configurable") or {}).get("thread_id")
        clean_messages, sent_kinds, stubbed = prepare_for_model(
            raw_messages, model, provider, thread=thread_id
        )
        media_notices: list[str] = []
        seen = set(state.get("turn_notices") or [])
        if stubbed:
            # Tell the user about stubs in the current turn only (history from
            # earlier turns stays quiet), once per block across agent steps.
            turn_from = next(
                (i for i in range(len(raw_messages) - 1, -1, -1)
                 if raw_messages[i].type == "human" and not is_synthetic_human(raw_messages[i])),
                0,
            )
            for idx, note in stubbed:
                if idx >= turn_from and note not in seen:
                    seen.add(note)
                    media_notices.append(note)

        # ``llm_with_tools`` is retry-wrapped above; a transient timeout/429/5xx is
        # retried beneath this call, so this loop never re-runs a raise. It covers
        # only what that wrapper cannot see: a *returned* failure (finish_reason
        # "error", or no content and no tool calls), which is re-called after each
        # backoff pause before the fallback net below. Only an empty failure is
        # re-called: a partial answer was already streamed, and a second call would
        # show the user a full reply stacked under the truncated one.
        for attempt in range(len(_RETURNED_FAILURE_BACKOFF_S) + 1):
            if attempt:
                time.sleep(_RETURNED_FAILURE_BACKOFF_S[attempt - 1])
            runner.run(HookEvent.pre_model, _hook_ctx(HookEvent.pre_model))
            try:
                response = llm_with_tools.invoke([system] + clean_messages, config)
            except Exception as exc:
                # Unknown capability was permissive; the provider said no. Remember
                # it for this thread and resend the same turn with media stubbed.
                # The resend is part of the same model round: pre_model fired
                # once above and post_model fires once below, on its response.
                from langchain_core.exceptions import ContextOverflowError

                if isinstance(exc, ContextOverflowError) or not (sent_kinds and _is_bad_request(exc)):
                    raise  # overflow is a size problem, not a media rejection
                logger.warning("provider rejected media {}: {}", sorted(sent_kinds), exc)
                if model:
                    mark_rejected(model, provider, sent_kinds, thread_id)
                clean_messages, sent_kinds, _ = prepare_for_model(
                    raw_messages, model, provider, force_stub=True, thread=thread_id
                )
                rejected_note = "model rejected media; sent as text"
                if rejected_note not in seen:
                    seen.add(rejected_note)
                    media_notices.append(rejected_note)
                response = llm_with_tools.invoke([system] + clean_messages, config)
            runner.run(
                HookEvent.post_model, _hook_ctx(HookEvent.post_model, tool_result=response)
            )
            finish_reason = getattr(response, "response_metadata", {}).get(
                "finish_reason", ""
            )
            failed = finish_reason == "error" or (
                not response.content and not getattr(response, "tool_calls", None)
            )
            streamed = response.content or getattr(response, "tool_calls", None)
            if not failed or streamed or attempt == len(_RETURNED_FAILURE_BACKOFF_S):
                break
            logger.warning(
                "agent_turn LLM returned empty/error response finish_reason={}; retrying in {}s",
                finish_reason, _RETURNED_FAILURE_BACKOFF_S[attempt],
            )

        # Don't persist empty error responses — they corrupt subsequent turns.
        if failed:
            logger.warning(
                "agent_turn LLM returned empty/error response finish_reason={}",
                finish_reason,
            )
            from langchain_core.messages import AIMessage

            # Safety-filtered responses (empty content, finish_reason=stop) need a
            # compassionate fallback rather than a generic error, since this coaching
            # context often triggers model safety filters on mental health language.
            fallback_messages = agent_cfg.fallback_messages or [
                "I encountered an error processing your request. Please try again."
            ]
            if isinstance(fallback_messages, list):
                fallback = random.choice(fallback_messages)
            else:
                fallback = fallback_messages
            # Keep why the model gave nothing. The warning above is lost when the
            # graph runs off the main thread (a background subagent), so this rides
            # the message itself into the checkpoint and subagent transcript.
            resp_md = getattr(response, "response_metadata", {}) or {}
            why = {
                k: str(resp_md[k])[:300]
                for k in ("finish_reason", "native_finish_reason", "error")
                if resp_md.get(k)
            }
            fb: dict[str, object] = {
                "messages": [AIMessage(content=fallback, response_metadata={"ziro_fallback": why})]
            }
            if media_notices:
                fb["turn_notices"] = list(state.get("turn_notices") or []) + media_notices
            return fb

        # post_turn: a final reply (no tool calls) ends the turn.
        if not getattr(response, "tool_calls", None):
            runner.run(
                HookEvent.post_turn, _hook_ctx(HookEvent.post_turn, tool_result=response)
            )

        update: dict[str, object] = {"messages": [response]}
        if media_notices:
            update["turn_notices"] = list(state.get("turn_notices") or []) + media_notices
        return update

    return agent_node


def _cap_tool_text(text: str, max_tokens: int | None) -> str:
    """Bound a single tool result's size (compaction Phase 1 ingestion guard).

    A runaway tool output (huge file read, verbose API dump) can alone exceed the
    compaction target, leaving ``pick_split`` nothing safe to drop and risking a
    mid-conversation overflow. Capping it here — where the ``ToolMessage`` is
    first created — keeps the oversized payload out of persisted history entirely.
    Uses the same chars/4 token proxy as the tokenizer; appends a visible marker
    so the model knows the result was truncated.
    """
    if not max_tokens or max_tokens <= 0:
        return text
    max_chars = max_tokens * 4
    if len(text) <= max_chars:
        return text
    dropped = len(text) - max_chars
    return (
        text[:max_chars]
        + f"\n\n[...truncated {dropped} chars: tool output exceeded "
        f"max_tool_message_tokens={max_tokens}...]"
    )


def _tool_content_text(content: object) -> str:
    """Flatten a tool result to plain text for the next LLM turn (and the TUI feed).

    A tool invoked with a ``tool_call`` input returns a ``ToolMessage`` whose
    ``.content`` is a string OR a list of content blocks
    (``[{"type": "text", "text": ...}]``). This joins the text out of that shape so
    the persisted result is the real payload, not a ``content=[{...}]`` repr. Falls
    back to ``str()`` for an unexpected shape rather than dropping information.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
            else:
                parts.append(str(block))
        joined = "\n".join(p for p in parts if p)
        return joined or str(content)
    return str(content)


def make_dynamic_tool_node(
    core_tools: list,
    meta_tools: list,
    registry: ToolRegistry,
    max_tool_message_tokens: int | None = None,
    runner=None,
    permission_policy=None,
    store: BaseStore | None = None,
    modes_config=None,
):
    """Dispatch tool calls against the turn's active tool set.

    Uses the full ToolCall invocation format so that InjectedToolCallId receives
    its value from the 'id' field (fixes the silent ValueError the flat-dict approach
    produced). InjectedState is passed explicitly in args; plain tools ignore the
    extra field (pydantic v2 extra="ignore" default). Command returns from state-
    mutating tools (load_tools / unload_tools) are collected and merged so that
    multi-call turns answer every tool_call_id and apply every state update.

    ``max_tool_message_tokens`` (from the agent's compaction policy) caps each raw
    tool result at ingestion; ``None`` disables the cap (today's behavior).

    F06 (Tool Permissions): when ``permission_policy`` is supplied, every call is
    classified ``allow | deny | ask`` on its resolved qualified name *before*
    dispatch. ``deny`` returns an error ``ToolMessage`` (same shape as the
    "not active" path); ``ask`` raises the shared F02 HITL interrupt and only runs
    on approval (grant remembered per scope). ``None`` → no gate (today's behavior).

    Modes: ``modes_config`` (an agent's ``modes_policy.yaml``) is resolved per-call
    to a ``ModeSpec`` via ``resolve_spec`` (thread mode, or passthrough for a
    subagent / disabled config) and layered onto the F06 verdict via ``apply_mode``.
    ``None`` (or a disabled/subagent config) resolves to the passthrough spec, which
    is byte-equivalent to the old bare ``check_permission``/``evaluate`` call.
    """
    from langchain_core.messages import ToolMessage
    from langgraph.types import Command

    from ziro.hooks import HookContext, HookEvent

    _runner = runner
    if _runner is None:
        from ziro.hooks import HookRegistry, HookRunner

        _runner = HookRunner(HookRegistry({}))

    # F06: resolve the permission gate dependencies once at build. When no policy
    # is supplied (tests / offline) the gate is skipped entirely (zero overhead).
    _perm_policy = permission_policy
    _perm_store = store
    _modes_config = modes_config

    async def dynamic_tool_node(state: AgentState, config: RunnableConfig):
        active_names = state.get("active_tools", [])
        active = registry.get(active_names)
        tool_map = {t.name: t for t in core_tools + meta_tools + active}
        invoke_name_map = {t.name: t.name for t in core_tools + meta_tools + active}
        # F06: every alias (raw / underscore / qualified) → the canonical
        # "namespace:tool" the policy keys on. Filled in the same loop below so the
        # gate enforces on the RESOLVED name (the anti-bypass requirement).
        qualified_name_map: dict[str, str] = {}

        # The discovery surface exposes deferred tools as qualified names
        # ("namespace:tool") to avoid collisions. Some models call that exact
        # name after load_tools(), while the underlying LangChain tool keeps
        # its raw MCP name. Accept qualified (colon), underscore-normalized, and
        # raw names — all invoke the same underlying tool.
        for qname in active_names:
            tools_for_name = registry.get([qname])
            if not tools_for_name:
                continue
            tool_obj = tools_for_name[0]
            tool_map[qname] = tool_obj
            invoke_name_map[qname] = tool_obj.name
            qualified_name_map[qname] = qname
            qualified_name_map[tool_obj.name] = qname
            # Models sometimes normalize "namespace:tool" → "namespace_tool" when
            # colons aren't valid in the provider's tool-name regex. Register both.
            underscore_alias = qname.replace(":", "_")
            qualified_name_map[underscore_alias] = qname
            if underscore_alias not in tool_map:
                tool_map[underscore_alias] = tool_obj
                invoke_name_map[underscore_alias] = tool_obj.name

        last = state["messages"][-1]
        if not (hasattr(last, "tool_calls") and last.tool_calls):
            return {"messages": []}

        out_messages: list = []
        media_artifacts: list[dict[str, object]] = []
        state_update: dict = {}

        # F06: fetch durable allow-always grants once per turn (one store.search),
        # not per call. Skipped entirely when the gate is off.
        cfg = config["configurable"]
        perm_user = cfg.get("user_id", "default")
        perm_agent = cfg.get("agent_id", "default")
        durable_grants: set[str] = set()
        if _perm_policy is not None and _perm_store is not None:
            from ziro.permissions.store import load_durable_grants

            try:
                durable_grants = load_durable_grants(_perm_store, perm_user, perm_agent)
            except Exception:
                durable_grants = set()

        # F06: idempotent across resume — a tool_call already answered by a
        # ToolMessage (from a pre-interrupt partial batch) must not re-dispatch.
        answered = {
            getattr(m, "tool_call_id", None)
            for m in state["messages"]
            if isinstance(m, ToolMessage)
        }

        for tc in last.tool_calls:
            name = tc["name"]
            args = dict(tc.get("args", {}))
            call_id = tc.get("id", "")

            if call_id and call_id in answered:
                continue

            if name not in tool_map:
                out_messages.append(
                    ToolMessage(
                        f"Tool '{name}' is not active. "
                        "Use search_tools() to find it, then load_tools() to activate.",
                        tool_call_id=call_id,
                        status="error",
                    )
                )
                continue

            # Resolve qualified name + source now; used by both the permission gate
            # and the state-injection guard below (MCP tools must not receive state).
            qname = (
                qualified_name_map.get(name)
                or registry.resolve_qualified_name(name)
                or name
            )
            tool_source = registry.source_of(qname)

            # ── F06 permission gate (resolve qualified name, then allow/deny/ask) ──
            if _perm_policy is not None:
                source = tool_source
                from ziro.permissions.gate import redact_args
                from ziro.permissions.mode import apply_mode, resolve_spec

                spec = resolve_spec(config, _modes_config)
                mut = _modes_config.mutating_globs if _modes_config else ("fs_write:*", "shell:*")
                decision = apply_mode(
                    _perm_policy, spec, qname, source,
                    set(state.get("tool_permissions", [])), durable_grants, tuple(mut))
                # Git overlay: a shell that may run git may also lose work with it.
                # Destructive git asks every time; a commit asks once per thread.
                # `auto` mode (no confirmation) skips it in every front-end.
                git_kind = None
                grant_key = qname
                ask_reason: str | None = None
                ask_options: list[str] | None = None
                if (decision.action != "deny" and spec.preset != "auto"
                        and qname.endswith(":run_shell")):
                    from ziro.core.paths import resolve_workspace_root
                    from ziro.permissions.git import (
                        COMMIT_GRANT_SUFFIX,
                        branch_checker,
                        classify_git,
                        script_reader,
                    )
                    from ziro.permissions.models import PermissionDecision

                    git_cwd = Path(config["configurable"].get("workspace") or resolve_workspace_root())
                    if args.get("cwd"):
                        git_cwd = git_cwd / str(args["cwd"])
                    # Script reads and the branch lookup are blocking I/O: keep
                    # them off the event loop the TUI shares.
                    git_kind = await asyncio.to_thread(
                        classify_git,
                        str(args.get("command", "")),
                        script_reader(config, args.get("cwd")),
                        # A persistent bash session keeps its own cwd (an
                        # earlier `cd` elsewhere), so the branch would be
                        # looked up in the wrong repo: no exemption there.
                        None if _in_persistent_shell(config, args) else branch_checker(git_cwd),
                    )
                    if git_kind == "commit":
                        grant_key = qname + COMMIT_GRANT_SUFFIX
                        granted = (
                            set(state.get("tool_permissions", []))
                            | set(state_update.get("tool_permissions", []))
                            | durable_grants
                        )
                        if grant_key not in granted:
                            decision = PermissionDecision(
                                action="ask", reason="git commit", scope="thread")
                            ask_reason = ("Approve git commit (remembered for this "
                                          f"thread): {qname}")
                    elif git_kind == "destructive":
                        decision = PermissionDecision(
                            action="ask", reason="git command can discard work", scope="once")
                        ask_reason = ("This git command can discard or rewrite work. "
                                      f"Approve to run it once: {qname}")
                        ask_options = ["allow", "deny"]
                if decision.action == "deny":
                    out_messages.append(
                        ToolMessage(
                            f"Tool '{qname}' is not permitted by policy "
                            f"({decision.reason}).",
                            tool_call_id=call_id,
                            status="error",  # SAME shape as the "not active" path
                        )
                    )
                    continue
                if decision.action == "ask":
                    # Raise the shared F02 HITL interrupt. The driver loop renders
                    # the request and resumes with the human's decision; chat_once
                    # auto-denies (fail-closed) so a single-shot run never hangs.
                    from ziro.graph.interrupts import request_permission

                    shown = redact_args(args)
                    if git_kind is not None:
                        from ziro.core.paths import resolve_workspace_root
                        from ziro.permissions.git import change_summary

                        ws = Path(config["configurable"].get("workspace") or resolve_workspace_root())
                        # Two git subprocesses: off the event loop, so a stuck
                        # git can't stall the turn (or the TUI's loop).
                        summary = await asyncio.to_thread(
                            change_summary, ws / str(args.get("cwd") or "."))
                        shown = {**shown, "uncommitted_changes": summary}
                    resp = request_permission(
                        qname, shown, reason=ask_reason, options=ask_options)
                    approved = resp.action in ("allow", "allow_always")
                    if not approved:
                        out_messages.append(
                            ToolMessage(
                                # Say what a denial means. The bare "not approved"
                                # read as a hiccup: evals caught agents re-sending
                                # the same call, or routing around it through the
                                # shell, until more prompts piled up.
                                f"Tool '{qname}' was not approved ({resp.action}). "
                                "The user declined this action. Do not retry it, and "
                                "do not achieve the same effect another way (a different "
                                "tool, the shell, or a subagent). Tell the user it was "
                                "not done, and ask how they want to proceed if needed.",
                                tool_call_id=call_id,
                                status="error",
                            )
                        )
                        continue
                    # Persist the grant per the chosen scope. "allow_always" →
                    # durable store; otherwise honor the policy's default thread
                    # scope so the rest of the thread skips the prompt.
                    # A destructive git approval is for this one call, never kept.
                    if git_kind == "destructive":
                        pass
                    elif resp.action == "allow_always" and _perm_store is not None:
                        from ziro.permissions.store import save_durable_grant

                        save_durable_grant(_perm_store, perm_user, perm_agent, grant_key)
                        durable_grants.add(grant_key)
                    elif decision.scope == "thread":
                        state_update.setdefault("tool_permissions", [])
                        if grant_key not in state_update["tool_permissions"]:
                            state_update["tool_permissions"].append(grant_key)

            # ── pre_tool hook (deny / modify / interrupt) ──
            hook_cfg = {
                k: config["configurable"].get(k)
                for k in ("user_id", "agent_id", "thread_id")
            }
            pre_ctx = HookContext(
                event=HookEvent.pre_tool,
                state=dict(state),
                config=hook_cfg,
                tool_name=name,
                tool_args=args,
            )
            outcome = _runner.run(HookEvent.pre_tool, pre_ctx)
            if outcome.verb == "deny":
                out_messages.append(
                    ToolMessage(
                        (outcome.payload or {}).get(
                            "message",
                            outcome.reason or f"Tool '{name}' was blocked by policy.",
                        ),
                        tool_call_id=call_id,
                        status="error",
                    )
                )
                continue
            if outcome.verb == "interrupt":
                # Wave 0: degrade interrupt → deny with a notice. Plan 02 replaces
                # this branch with a real LangGraph interrupt() resume cycle.
                out_messages.append(
                    ToolMessage(
                        outcome.reason or f"Tool '{name}' requires confirmation.",
                        tool_call_id=call_id,
                        status="error",
                    )
                )
                continue
            if outcome.verb in ("allow", "modify") and outcome.context is not None:
                args = outcome.context.tool_args or args  # apply arg modifications

            # Full ToolCall format: InjectedToolCallId reads from 'id'; InjectedState
            # reads 'state' from args for local tools that declare it. MCP tools receive
            # only their declared args — injecting state into an MCP call sends the full
            # AgentState as a tool argument to the remote server, which breaks the call.
            invoke_args = {**args}
            if tool_source == "local":
                invoke_args["state"] = state
            try:
                invoke_name = invoke_name_map.get(name, name)
                result = await tool_map[name].ainvoke(
                    {
                        "type": "tool_call",
                        "name": invoke_name,
                        "id": call_id,
                        "args": invoke_args,
                    },
                    config,
                )
            except GraphBubbleUp:
                # GraphInterrupt (raised by interrupt() inside a tool — F02/F07/F-ask)
                # must propagate uncaught so the graph pauses and returns
                # __interrupt__; swallowing it here would silently convert every
                # in-tool interrupt() call into an error ToolMessage instead of a
                # real pause. Mirrors langgraph.prebuilt.tool_node.ToolNode's own
                # `except GraphBubbleUp: raise` guard.
                raise
            except Exception as exc:
                logger.warning("Tool '{}' raised {}: {}", name, type(exc).__name__, exc)
                out_messages.append(
                    ToolMessage(f"Error: {exc}", tool_call_id=call_id, status="error")
                )
                continue

            # ── post_tool hook (may modify the result before it becomes a ToolMessage) ──
            post_ctx = HookContext(
                event=HookEvent.post_tool,
                state=dict(state),
                config=hook_cfg,
                tool_name=name,
                tool_args=args,
                tool_result=result,
            )
            post = _runner.run(HookEvent.post_tool, post_ctx)
            # A `modify` decision is folded into the outcome context and surfaced
            # as `allow` by the runner; pick up any rewritten result from there.
            if post.verb in ("allow", "modify") and post.context is not None:
                result = post.context.tool_result

            if isinstance(result, Command):
                # Collect ack ToolMessage(s) from Command; accumulate state updates.
                cmd_update = result.update or {}
                out_messages.extend(cmd_update.get("messages", []))
                for k, v in cmd_update.items():
                    if k == "messages":
                        continue
                    # Multiple Command-returning tools in ONE batch may patch the
                    # SAME reducer-backed list key (e.g. two update_todo calls).
                    # Concatenate list patches so EVERY patch reaches the state
                    # reducer (_merge_todos / _merge_unique); last-write-wins here
                    # would silently drop all but the final tool's patch. Sentinel
                    # / scalar values (ReplaceTodos, ReplaceActiveTools, strings)
                    # keep replacement semantics.
                    if (
                        k in state_update
                        and isinstance(state_update[k], list)
                        and isinstance(v, list)
                    ):
                        state_update[k] = state_update[k] + v
                    else:
                        state_update[k] = v
            else:
                # ainvoke(tool_call) returns a ToolMessage; use its .content (the
                # real result text/blocks). str(result) would bury that under a
                # `content='...'`/`content=[{...}]` repr that then reaches BOTH the
                # model AND the ⎿ feed line. A raw non-message return (defensive) is
                # flattened the same way.
                raw = result.content if isinstance(result, ToolMessage) else result
                out_messages.append(
                    ToolMessage(
                        _cap_tool_text(
                            _tool_content_text(raw), max_tool_message_tokens
                        ),
                        tool_call_id=call_id,
                    )
                )
                art = getattr(result, "artifact", None)
                if isinstance(art, dict) and is_media_block(art):
                    media_artifacts.append(art)

        if media_artifacts:
            # One user-role message AFTER every ToolMessage of the round: OpenAI
            # needs tool results contiguous after the tool-calling message, and
            # tool-result media is not portable across providers.
            out_messages.append(
                HumanMessage(
                    content=[{"type": "text", "text": "Media returned by read_file:"}, *media_artifacts],
                    additional_kwargs={MEDIA_FOLLOWUP: True},
                )
            )

        if state_update:
            return Command(update={**state_update, "messages": out_messages})
        return {"messages": out_messages}

    return dynamic_tool_node


def make_memory_tools(store: BaseStore, mem_cfg=None) -> list:
    # Self-Improving Memory: thread the dedup config so writes dedup-on-save.
    # ``None`` → library defaults (still dedups via MemoryStore.upsert).
    from pathlib import Path

    from ziro.memory.models import MemoryConfig
    from ziro.memory.project_memory import load_fact_body, write_fact

    cfg = mem_cfg or MemoryConfig()

    def _workspace(configurable: dict) -> "Path | None":
        ws = configurable.get("workspace")
        return Path(ws) if ws else None

    @tool
    def save_memory(
        content: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
        scope: str = "user",
        name: str | None = None,
        description: str | None = None,
    ) -> str:
        """Save an important fact to long-term memory for future sessions.

        scope="user" (default): a fact about the USER that follows them across
        every project (preferences, identity). Goes to the personal store.
        scope="project": a fact about THIS project/repo (its conventions,
        constraints, goals) that should persist for anyone working here. Written
        as a file under the project's memory dir. For project scope, pass a short
        kebab-case ``name`` and a one-line ``description``.
        """
        configurable = config["configurable"]
        user_id = configurable.get("user_id", "default")
        if scope == "project":
            if not cfg.project_memory_enabled:
                return "[project memory is disabled for this agent]"
            slug = name or content.strip().split("\n", 1)[0][:40]
            desc = description or (content.strip().split("\n", 1)[0][:80])
            write_fact(slug, desc, content, workspace=_workspace(configurable))
            return f"Saved project memory: {slug}"
        # flavour-core: same (user, flavour) key as the load_memories site.
        mem_scope = configurable.get("flavour") or configurable.get("agent_id", "default")
        _save_memory(store, user_id, content, mem_scope, cfg=cfg)  # dedup upsert
        return f"Saved to memory: {content[:100]}"

    @tool
    def load_project_memory(
        name: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Load the full body of a project-memory fact by name (the names come
        from the project-memory index in your system prompt)."""
        if not cfg.project_memory_enabled:
            return "[project memory is disabled for this agent]"
        body = load_fact_body(
            name, _workspace(config["configurable"]), inherit=cfg.inherit_from_parent
        )
        return body if body is not None else f"[no project memory named {name!r}]"

    return [save_memory, load_project_memory]
