# Chat Compression (Context Compaction) Plan

## Context

Conversation history grows unbounded. Every turn, `agent_node` sends the **entire** thread to the LLM:

```python
# app/graph/nodes.py (today)
response = llm_with_tools.invoke([system] + state["messages"], config)
```

`state["messages"]` accumulates via the `add_messages` reducer and is persisted in full by the checkpointer (SqliteSaver dev / PostgresSaver prod) per thread. Two failure modes follow as a long session or a tool-heavy loop runs:

1. **Context-window overflow** — eventually the request exceeds the model's window and the call hard-fails.
2. **Linear cost/latency growth** — even below the limit, every turn re-pays for the whole history; long threads get progressively slower and more expensive, and older detail crowds out instruction-following.

This plan adds **automatic compaction**: when the request's token count crosses a **configurable percentage of the active model's context window**, older messages are summarized into a compact running summary and dropped from the live history, while recent messages are kept verbatim. The whole feature is gated behind a single `enabled` flag in config. This mirrors Claude Code's auto-compact and is the conversational-history analogue to the progressive-tool-loading work in `progressive-tool-loading.md` — both fight context bloat, from different planes.

### The enabling observation

`agent_node` already injects long-term memories into the **system prompt**, not the message list:

```python
memories = load_memories(store, user_id)
prompt = BASE_SYSTEM.format(memories=memory_str)
system = SystemMessage(content=prompt)
```

So we adopt the same shape for the running summary: **the summary lives in state and is injected into the system prompt, never inline in `messages`.** This keeps the message list clean and fully trimmable, keeps the summary outside the region we cut, and reuses a pattern already proven in the codebase.

## Goals / Non-Goals

**Goals**
- **Single on/off flag** (`enabled`) in YAML config gates the entire feature; flipping it off restores today's behavior exactly.
- Trigger compaction when the **request size crosses a configurable percentage of the active model's context window** (`trigger_pct`), with a lower **`target_pct`** for hysteresis, so it fires rarely, not every turn.
- The percentage is measured against the model's **usable input budget** — the full context window minus reserved output tokens and the system-prompt + bound-tool-schema headroom — not against `messages` alone, so the trigger can't be fooled into overflowing.
- **Lossy-but-semantic** compression: summarize dropped history rather than hard-truncate.
- **Running summary** — successive compactions fold the prior summary into the new one; never re-summarize from raw each time (the raw is already gone).
- **Boundary integrity** — never orphan a `ToolMessage` from its parent `AIMessage` tool call; never cut mid-tool-cycle.
- Shrink the **persisted checkpoint**, not just the in-flight request (via `RemoveMessage`).
- **Model-aware:** resolve the active model's window (the model via `OPENROUTER_MODEL` is variable) and apply the percentage to it; degrade to a conservative default when the window can't be resolved.
- Config-driven on/off + thresholds in YAML, matching `guardrails_policy.yaml` convention. Zero `graph.py` edits to tune.

**Non-Goals (this iteration)**
- No semantic retrieval *over* dropped history (no "RAG on old turns") — summary only. (Hook noted in Phase 4.)
- No per-message importance scoring / selective retention beyond recency + the summary.
- No async/background summarization — compaction is synchronous on the triggering turn.
- Not a replacement for long-term memory — durable user facts still flow through `save_memory`; compaction may *opportunistically* extract them but `save_memory` remains the system of record.

## Strategy choice

| Strategy | Mechanism | Trade-off |
|----------|-----------|-----------|
| **Trim / drop** | `trim_messages` keeps the last N tokens, discards the rest | Cheap, zero extra LLM call, but silently loses early context (names, goals, decisions). |
| **Summarize** | LLM condenses dropped span into prose | Preserves gist; costs one summary call + latency at the trigger turn. |
| **Hybrid (chosen)** | Summarize the *old* span → running summary in system prompt; keep recent verbatim; optionally extract durable facts to the long-term store before dropping | Best fidelity-per-token; slightly more moving parts. |

**Decision: Hybrid**, with **trim-only as the fallback path** when the summarizer LLM errors (degrade gracefully rather than fail the turn).

## Token budget & hysteresis

Compaction is governed by a **percentage of the active model's context window**, resolved at runtime (see *Resolving the model window* below). The percentages are applied not to the raw window but to the **usable input budget**, which subtracts the room the response and the non-`messages` parts of the request need:

```
usable_input_budget = window
                     - reserved_output_tokens          # room for the model's reply
                     - ceil(window * schema_headroom_pct)   # system prompt + bound tool schemas

trigger_tokens = floor(usable_input_budget * trigger_pct)   # high-water
target_tokens  = floor(usable_input_budget * target_pct)    # low-water
```

```
                       trigger_tokens  (= usable_input_budget * trigger_pct, e.g. 75%)
   live request grows ─────────────────╮
                                        ▼  compact once
   keep recent until under  target_tokens (= usable_input_budget * target_pct, e.g. 50%)
```

- **`trigger_pct`** — when `count(system + summary + bound_tool_schemas + messages) > trigger_tokens`, compact. The count is the **whole request**, not just `messages` (see *What the trigger counts*).
- **`target_pct`** — compaction drops oldest messages (oldest-first, on clean boundaries) until the *retained* request would fall under `target_tokens`. The gap between trigger and target is the **hysteresis band** that prevents compacting on consecutive turns; keep them well apart (e.g. 0.75 / 0.50) or summarization latency lands on back-to-back turns.
- **`keep_recent_min`** — always retain at least the last *k* messages verbatim regardless of tokens, so the model never loses immediate context. **Precedence:** `keep_recent_min` wins over `target_pct` — if the recent tail alone already exceeds `target_tokens`, the node keeps it and accepts being over target rather than orphaning recent context.

### Why percentage *and* (optionally) an absolute cap

A percentage of the window guards against **overflow**, but on a very large window (e.g. `google/gemini-2.5-flash-lite` is ~1M tokens) 75% is ~750k tokens — compaction would almost never fire, and every long turn re-pays for the full history. That re-introduces the *cost/latency* failure mode this plan also targets. To cap both, the effective trigger is:

```
effective_trigger = min(trigger_tokens, absolute_trigger_cap)   # cap is optional (null disables it); the target scales by the same ratio
```

Set `absolute_trigger_cap` when you want cost control independent of window size; leave it `null` to use pure percentage.

### What the trigger counts

The model call in `agent_node` is `llm.bind_tools(tools).invoke([system] + clean_messages)`. Three things consume the window, and the trigger must count all three:

1. **`messages`** — the trimmable history.
2. **`system`** — `BASE_SYSTEM` with memories, namespaces, soul/custom prompt, **plus the injected `running_summary`**.
3. **Bound tool schemas** — the JSON schemas of `core_tools + meta_tools + active`, which grow with progressive tool loading. `app/graph/nodes.py` already has `_schema_bytes(tools)`; reuse it (bytes/4 as a token proxy) so a turn with many active tools near the budget can't silently overflow.

Counting only `messages` is the classic bug that makes a "75%" trigger overflow at runtime; the headroom term plus this explicit accounting prevent it.

### Resolving the model window

The codebase currently has **no source of truth for the context window** — the model is only the string `OPENROUTER_MODEL`. Resolution order:

1. **`model_context_window` config override** (int) — if set, use it verbatim. Deterministic, offline, testable.
2. **OpenRouter `/models` lookup** — fetch once at startup, cache `context_length` for the active model. Auto-tracks model swaps. Network-dependent, so it must fall through on error.
3. **Conservative default** (e.g. 32000) — when neither above resolves, so the feature never crashes and never assumes a window it doesn't have.

The lookup is centralized in `app/core/model_specs.py`, which fetches the whole `/models` catalog **once per process** in a single round-trip and exposes, per model id: `context_length`, `max_completion_tokens`, and `supported_parameters`. Every path is network-guarded — a miss leaves callers on their own defaults.

### Resolving the output budget (`max_completion_tokens`-driven)

`reserved_output_tokens` is **auto-derived** from the model's OpenRouter `max_completion_tokens` rather than guessed:

- **`reserved_output_tokens: null`** (default) → reserve `min(max_completion_tokens, auto_output_ceiling, window / 4)`. The ceiling (default 32768) leaves a reasoning model room to think and still answer; the quarter-window clamp stops a model with a huge cap from starving the input budget on a small window. A reply that comes back empty because it hit the limit (`finish_reason: length`) is retried with the budget doubled, up to the model's cap.
- **`reserved_output_tokens: <int>`** → honored, but still clamped down to the model's hard ceiling (an over-large request is the dangerous case — it gets rejected or silently truncated).
- **Unknown model** (catalog miss / offline) → explicit value as-is, else a conservative `DEFAULT_RESERVED_OUTPUT` (4096).

Crucially, this single resolved number (`compaction.window.resolve_output_budget`) is **both** subtracted from the usable input budget **and** sent to the LLM as `max_tokens` (via `get_agent_llm`). What we reserve and what the model may actually emit never diverge — so a turn always has room to answer, and a reasoning-heavy model can't silently spend its whole (previously unbounded) output allowance on thinking and return an empty message.

`get_llm` also gates `max_tokens` and `reasoning` on the model's `supported_parameters`, staying permissive when the catalog is unavailable.

### Per-model tool-message cap

`max_tool_message_tokens` (fixed) is optionally tightened by `max_tool_message_pct` — a fraction of the usable input budget — via `resolve_tool_message_cap`. The effective cap is the **min** of the two, so a large tool dump (e.g. "read all files in a directory") scales with the model's window instead of a single fixed count.

## Architecture (graph)

One new node, inserted at the **entry to each user turn**, before `agent`. Topology otherwise unchanged, so guardrail wiring is untouched.

```
START → input_guard ─[allowed]─► compaction ─► agent ─[tool_calls?]─► tools ─► agent
              │                                   └────────[done]────► output_guard → END
              └─[blocked]──────────────────────────────────────────────────────────► END
```

- **`compaction` node** runs at turn entry, between `input_guard` and `agent`, and after any tool round that pushed the request over the trigger (routed by `needs_compaction`; the latest human message is pinned). It token-counts the **whole request** (system + summary + bound schemas + messages); if under `trigger_tokens` it is a near-free no-op (count only). If over, it summarizes + emits removals + writes the new running summary to state. When `enabled: false`, the node is either not added to the graph or short-circuits to `{}` on the first line — today's behavior is preserved exactly.
- **`agent` node** injects `state["running_summary"]` into the system prompt (alongside memories) so the condensed history is always in context.
- **Empty-reply guard (`reprompt` / `reply_fallback`)** — the agent router treats an AIMessage with no tool calls *and* no visible text (e.g. a reasoning-only turn, the `test-42` failure) as empty: it routes to `reprompt` (appends a nudge, loops back to `agent`) up to `MAX_EMPTY_REPROMPTS` times, then to `reply_fallback` (serves a non-blank message). The retry count is a self-resetting trailing-streak over `messages` — no state field — so a genuine new user turn always starts fresh. This is the belt-and-suspenders complement to the model-aware output budget: even if a model still returns thinking-only, the user never receives a blank reply.

**Graph has two entry branches — wire both.** `graph.py` builds `START → input_guard → agent` when `enable_input_guard`, else `START → agent`. The compaction node must be inserted in **both**: `input_guard → compaction → agent` *and* `START → compaction → agent`. (The conditional edge `route_after_input_guard` currently maps `"agent" → "agent"`; it must instead route the allowed branch to `"compaction"`.)

**Why entry-of-turn, not inside the agent↔tools loop:** compacting mid-loop risks cutting between an `AIMessage(tool_calls=...)` and its `ToolMessage` replies. Running only at a clean turn boundary (last message is a completed assistant or human turn) sidesteps the whole class of orphaning bugs. A tool-heavy *single* turn that balloons past the window between `tools → agent` re-entries is **not** caught here (compaction only runs at turn entry); Phase 1 defends against it with a hard cap on individual `ToolMessage` size at ingestion (see Edge cases), with the boundary-guarded mid-loop re-check deferred to Phase 4.

## State changes — `app/graph/state.py`

```python
class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    guardrail_blocked: bool
    guardrail_reason: str
    guardrail_category: str
    # NEW:
    running_summary: str          # condensed older history; injected into system prompt
    last_compaction_index: int    # bookkeeping/telemetry: how many msgs collapsed so far
```

`running_summary` is a plain string → JSON-serializable → survives the SqliteSaver/PostgresSaver checkpoint round-trip, so **resuming a thread (`--thread`) restores the summary**, and the model keeps the condensed context across sessions. No custom reducer needed (last-write-wins on a scalar).

## How the message list actually shrinks

The `add_messages` reducer honors `RemoveMessage`. The compaction node returns the IDs to drop **plus** the updated summary:

```python
from langchain_core.messages import RemoveMessage

return {
    "messages": [RemoveMessage(id=m.id) for m in to_drop],   # reducer deletes these
    "running_summary": new_summary,
    "last_compaction_index": state["last_compaction_index"] + len(to_drop),
}
```

Because the checkpointer persists post-reducer state, the **stored** history shrinks too — not just the in-flight prompt. (`add_messages` also supports the `REMOVE_ALL_MESSAGES` sentinel for a full reset, which we use only in the extreme-overflow fallback.)

## New / changed files

```
app/compaction/
  __init__.py
  models.py        # CompactionConfig (pydantic) + CompactionResult
  window.py        # resolve_context_window(model, cfg) -> int; budget math (usable_input_budget, trigger/target tokens)
  tokenizer.py     # count_tokens(messages, model) + count_request_tokens(system, schemas, messages) — tokenizer w/ heuristic fallback
  summarizer.py    # make_summarizer(summary_llm, cfg) -> running-summary runnable (clean, tool-free LLM)
  node.py          # make_compaction_node(...); pick_split(); boundary helpers
ziro/agents/<agent_id>/compaction_policy.yaml   # enabled flag, trigger_pct/target_pct, headroom, window override, keep_recent, summary model, strategy
app/graph/state.py     # + running_summary, last_compaction_index
app/graph/nodes.py     # agent_node injects running_summary into system prompt
app/graph/graph.py     # add compaction node + edges (input_guard|START → compaction → agent); route allowed branch to compaction
app/core/config.py     # load_compaction_config(); get_summary_llm(); context-window resolver helper
tests/test_compaction.py
```

### `app/compaction/models.py`

```python
class CompactionConfig(BaseModel):
    enabled: bool = True                 # master flag: off → feature fully bypassed

    # Percentage-of-window triggering
    trigger_pct: float = 0.75            # compact when request > this fraction of usable budget
    target_pct: float = 0.50             # compact down toward this fraction (hysteresis)
    reserved_output_tokens: int | None = None  # null → auto from model max_completion_tokens; int overrides (clamped to model cap)
    auto_output_ceiling: int = 32768     # ceiling applied when auto-deriving the output budget
    schema_headroom_pct: float = 0.05    # cushion for system prompt + bound tool schemas

    # Window resolution
    model_context_window: int | None = None   # explicit override; null → resolve from OpenRouter
    default_context_window: int = 32000        # fallback when resolution fails
    absolute_trigger_cap: int | None = None    # optional cost cap: effective = min(pct-budget, cap)

    # Retention / strategy
    keep_recent_min: int = 6             # always retain >= this many recent messages
    max_tool_message_tokens: int | None = 4000  # Phase 1 guard: cap a single ToolMessage at ingestion
    max_tool_message_pct: float | None = None   # also cap a ToolMessage at this fraction of usable budget (per-model)
    strategy: Literal["hybrid", "trim"] = "hybrid"

    # Summarizer
    summary_model: str | None = None     # null → reuse OPENROUTER_MODEL; allow a cheaper/faster one
    summary_max_tokens: int = 512        # cap on the running summary itself
    extract_facts: bool = False          # Phase 4: push durable facts to long-term store

    @model_validator(mode="after")
    def _check_band(self):
        if not 0 < self.target_pct < self.trigger_pct <= 1.0:
            raise ValueError("require 0 < target_pct < trigger_pct <= 1.0")
        return self
```

Percentages are validated as a proper band (`0 < target_pct < trigger_pct <= 1.0`) so a misconfiguration can't collapse the hysteresis gap and compact every turn.

### `app/compaction/window.py` — window resolution + budget math

```python
def resolve_context_window(model: str, cfg: CompactionConfig) -> int:
    """1) cfg.model_context_window override → 2) OpenRouter /models context_length
    (cached, network-guarded) → 3) cfg.default_context_window."""

def usable_input_budget(window: int, cfg: CompactionConfig) -> int:
    headroom = math.ceil(window * cfg.schema_headroom_pct)
    return max(0, window - cfg.reserved_output_tokens - headroom)

def trigger_tokens(window: int, cfg: CompactionConfig) -> int:
    pct_budget = int(usable_input_budget(window, cfg) * cfg.trigger_pct)
    return min(pct_budget, cfg.absolute_trigger_cap) if cfg.absolute_trigger_cap else pct_budget

def target_tokens(window: int, cfg: CompactionConfig) -> int:
    return int(usable_input_budget(window, cfg) * cfg.target_pct)
```

The window is resolved once at graph build and passed into the node; resolution never blocks a turn.

### `app/compaction/tokenizer.py`

```python
def count_tokens(messages, model: str) -> int:
    """Best-effort token count for a message list. Prefer the model tokenizer;
    fall back to a chars/4 heuristic if unavailable (keeps it model-agnostic)."""

def count_request_tokens(system, schema_bytes: int, messages, model: str) -> int:
    """Whole-request count used for the trigger decision:
    count_tokens(system) + (schema_bytes // 4) + count_tokens(messages).
    schema_bytes comes from the existing _schema_bytes() in app/graph/nodes.py."""
```

Prefer `ChatOpenAI.get_num_tokens_from_messages` (for non-OpenAI OpenRouter models it falls back to a `cl100k_base` approximation — acceptable as a heuristic). **Do not** use the prior response's `response.usage_metadata` for the trigger: it reflects the *previous* request (before the new human message and before any compaction) and is meaningless immediately after a compaction. Use `usage_metadata` for telemetry only. Because counts are approximate, the `schema_headroom_pct` + `reserved_output_tokens` margins must absorb any under-estimate so a miscount never overflows the real window.

### `app/compaction/summarizer.py` — running summary (Factory pattern, matches the codebase)

```python
SUMMARY_PROMPT = """\
You are compacting a conversation to fit a context budget.
Update the running summary so a future assistant turn retains all decisions,
facts, user goals, open questions, and tool outcomes needed to continue.
Be faithful and concise; do not invent. Preserve names, IDs, numbers, file paths.

Existing summary (may be empty):
{summary}

New messages to fold in:
{transcript}

Return the updated summary only."""

def make_summarizer(summary_llm, cfg):
    def summarize(existing_summary: str, dropped: list[BaseMessage]) -> str: ...
    return summarize
```

Folding `existing_summary + dropped` is what makes it a **running** summary: each compaction extends the prior one, since the raw messages are already gone.

**Use a clean, tool-free LLM.** `summary_llm` must **not** be the agent's `llm.bind_tools(...)` instance — a bound LLM can emit tool calls instead of prose, and the reasoning-configured `get_llm()` adds latency the summary doesn't need. Add `app/core/config.get_summary_llm(cfg)` returning a plain `ChatOpenAI` (no tools bound, reasoning off, `max_tokens=summary_max_tokens`) on `cfg.summary_model` or `OPENROUTER_MODEL`. Guard the output: if the model wraps the summary in preface text, the node still treats the whole return as the new summary (faithful-only prompt minimizes this).

### `app/compaction/node.py` — the node + split logic

```python
def make_compaction_node(summarizer, cfg, model, window, schema_bytes_fn, store=None, base_system_tokens=0, runner=None):
    trig = trigger_tokens(window, cfg)                 # resolved once at build
    targ = target_tokens(window, cfg)

    def compaction_node(state, config):
        if not cfg.enabled:
            return {}                                  # master flag off → today's behavior
        msgs = state["messages"]
        # Defer if mid-tool-cycle: last msg is an AIMessage with pending tool_calls.
        if msgs and getattr(msgs[-1], "tool_calls", None):
            return {}
        # Whole-request count: base system tokens + messages + running_summary (rides in system) + bound schemas.
        schema_bytes = schema_bytes_fn(state.get("active_tools", []))
        total = base_system_tokens + count_request_tokens(
            state.get("running_summary",""), schema_bytes, msgs, model
        )
        if total <= trig:
            return {}                                  # cheap no-op (count only)
        split = pick_split(msgs, cfg, targ, model)     # oldest-first, clean boundary, keep_recent_min
        if split == 0:
            return {}                                  # nothing safely droppable this turn
        to_drop, keep = msgs[:split], msgs[split:]
        # (F30) if `runner` (a HookRunner) is wired, `pre_compact` fires here — right after
        # a non-empty drop set is confirmed, before the summarizer/RemoveMessage emission.
        try:
            new_summary = summarizer(state.get("running_summary",""), to_drop)
        except Exception:
            new_summary = state.get("running_summary","")   # fallback → trim-only (drop without summary)
        return {
            "messages": [RemoveMessage(id=str(m.id)) for m in to_drop],
            "running_summary": new_summary,
            "last_compaction_index": state.get("last_compaction_index",0) + len(to_drop),
        }
    return compaction_node
```

`schema_bytes_fn` wraps the existing `_schema_bytes()` + registry lookup from `app/graph/nodes.py`, so the trigger sees the same schema cost the agent will actually bind. `window`, `trig`, and `targ` are computed at graph build via `compaction/window.py`; the per-turn path stays count-only when under threshold. `base_system_tokens` is the once-per-build cost of the rendered persona/system prompt, so the trigger sees the whole request rather than missing its largest fixed component.

**`pick_split(msgs, cfg, target_tokens, model)` rules (the safety core):**
- Walk oldest→newest accumulating tokens until the *remaining* (kept) set would fall under `target_tokens` (the percentage-derived low-water, passed in).
- Never let `keep` drop below `keep_recent_min` messages. **Precedence:** if honoring `keep_recent_min` keeps the request above `target_tokens`, that's accepted — recent context is never sacrificed to hit the target.
- **Both ends of the cut must be clean:** the first *kept* message must not be a `ToolMessage` (its parent `AIMessage` would be gone); and the last *dropped* message must not be an `AIMessage(tool_calls=...)` whose `ToolMessage` replies fall in `keep`. If a boundary lands mid tool-cycle, move it to the nearest human/assistant boundary. `trim_messages(strategy="last", start_on="human", token_counter=...)` gives the boundary-safe *kept* set; the *dropped* set is the complement, re-checked for the trailing-`AIMessage(tool_calls)` case.
- If the only safe split would drop nothing (e.g. one oversized recent message), return `0` and let the `max_tool_message_tokens` ingestion cap handle it instead.

### `app/graph/nodes.py` — inject the summary

```python
prompt = BASE_SYSTEM.format(memories=memory_str)
summary = state.get("running_summary", "")
if summary:
    prompt += f"\n\n## Summary of earlier conversation\n{summary}"
# ... unchanged ...
```

Identical mechanism to memory injection — the summary rides in the system prompt, outside the trimmable `messages` window.

## Config — `ziro/agents/<agent_id>/compaction_policy.yaml`

```yaml
enabled: true               # master flag — false fully bypasses compaction

# Percentage-of-window triggering
trigger_pct: 0.75           # compact when request exceeds 75% of usable input budget
target_pct: 0.50            # compact down toward 50% (hysteresis band)
reserved_output_tokens: 4096   # room reserved for the model's reply
schema_headroom_pct: 0.05      # cushion for system prompt + bound tool schemas

# Window resolution
model_context_window: null     # null → resolve from OpenRouter /models; int → override
default_context_window: 32000  # fallback when resolution fails
absolute_trigger_cap: null     # optional cost cap: effective trigger = min(pct-budget, cap)

# Retention / strategy
keep_recent_min: 6
max_tool_message_tokens: 4000  # Phase 1: cap a single ToolMessage at ingestion
strategy: hybrid               # hybrid | trim

# Summarizer
summary_model: null            # null → reuse OPENROUTER_MODEL; or e.g. google/gemini-2.5-flash-lite
summary_max_tokens: 512
extract_facts: false           # Phase 4
```

Loaded via `app/core/config.load_compaction_config()`, mirroring `load_policies()` / `load_agent_config()`. The window is resolved at graph build (override → OpenRouter lookup → default) and the trigger/target token counts are derived from the percentages then; YAML carries percentages, not absolute token counts.

## Build vs. buy

Two maintained options can replace parts of this; worth evaluating before hand-rolling everything:

- **`langmem`** — `langmem.short_term.SummarizationNode` / `summarize_messages` implements running-summary compaction over LangGraph state, including token-budget triggering. Closest off-the-shelf fit.
- **LangChain v1 agent middleware** — `SummarizationMiddleware` provides drop-in history summarization for prebuilt agents.
- **`langchain_core.messages.trim_messages`** — covers the *trim* strategy and the boundary constraints (`start_on="human"`, `include_system=True`) for free; use it inside `pick_split` rather than reimplementing boundary math.

**Decision:** use `trim_messages` for boundary-safe truncation inside `pick_split`; hand-roll the summarizer + node for control over the system-prompt-injection design (which neither library does by default — they tend to keep the summary inline). Re-evaluate `langmem` at Phase 3 if maintenance grows.

## Phased rollout

**Phase 1 — Trim-only, no LLM.**
`window.py` (resolver + budget math, with `model_context_window` override so it's offline-deterministic), `tokenizer.py`, `CompactionConfig`, `compaction_node` with `strategy="trim"` using `trim_messages` + `RemoveMessage`, and the `max_tool_message_tokens` ingestion cap. State field `running_summary` exists but stays empty. Proves percentage→token budget math, whole-request counting (incl. schemas), boundary safety, checkpoint shrink, and graph wiring (both entry branches) with zero summarizer risk. Fully offline-testable via the window override.

**Phase 2 — Hybrid summarization.**
Add `summarizer.py`, running-summary fold, system-prompt injection in `agent_node`, summarizer-failure → trim fallback. Benchmark fidelity: does the agent still answer questions about early-thread facts after compaction?

**Phase 3 — Tuning & observability.**
Langfuse span per compaction (window resolved, trigger/target tokens, tokens before/after, ratio, summary length, latency); expose counters. Tune `trigger_pct`/`target_pct`/`keep_recent` against real transcripts. Optional cheaper/faster `summary_model` to shrink the on-trigger latency hiccup. Wire the live OpenRouter window lookup (Phase 1 can ship with the override + default).

**Phase 4 — Optional enhancements.**
`extract_facts`: before dropping a span, mine durable user facts → `save_memory` (so compaction *feeds* long-term memory). Optional retrieval over an archive of dropped raw messages (RAG-on-history) for "what did I say 200 turns ago" recall. Mid-loop compaction for runaway single-turn tool output (boundary-guarded `tools→agent` re-check).

## Edge cases & risks

- **Orphaned `ToolMessage`.** The dominant correctness risk. A `ToolMessage` whose parent `AIMessage(tool_calls=...)` was dropped will error at the API. `pick_split` must snap to clean boundaries; covered by a dedicated test fixture (interleaved tool turns).
- **Mid-tool-loop trigger.** If the last message is an `AIMessage` with pending `tool_calls`, defer — don't compact until the cycle completes.
- **Summarizer failure / timeout.** Never fail the user's turn. Fall back to trim-only (drop without summary) and log; the user still gets a response.
- **On-trigger latency (user-visible hiccup).** Summarization is synchronous on the triggering turn (async is a non-goal), so that one turn stalls for an extra LLM round-trip before the user sees a reply. Mitigations: a fast/cheap `summary_model`, a generous hysteresis band (0.75→0.50) so it fires rarely, and a `trigger_pct` low enough that compaction happens before the window is tight — never coinciding with an already-slow near-limit call. Accept one occasionally-slower turn rather than a hard overflow; document the trade.
- **Runaway single turn (overflow between `tools → agent`).** Compaction runs only at turn entry, so a tool-heavy turn whose outputs balloon during the agent↔tools loop can overflow the window *mid-turn* and hard-fail — a visible hiccup. Phase 1 defense: the `max_tool_message_tokens` cap on each `ToolMessage` at ingestion. Phase 4: boundary-guarded `tools → agent` re-check.
- **Single oversized message.** One message alone exceeds `target_tokens` (huge tool output / pasted log). Trimming can't help; the `max_tool_message_tokens` ingestion cap is the primary defense (truncate/summarize in place at ingestion). `pick_split` returns `0` rather than orphaning, and the cap prevents the situation from recurring.
- **Summarizer LLM misuse.** If the summary call reuses the agent's tool-bound or reasoning-configured LLM it can emit tool calls or add latency. The summarizer must use the clean `get_summary_llm(cfg)` (no tools, reasoning off).
- **Summary drift / hallucination.** Running summaries can accrete errors over many folds. Mitigations: faithful-only prompt, `summary_max_tokens` cap, and keep `keep_recent` generous so recent ground truth dominates.
- **Checkpoint immutability expectations.** `RemoveMessage` deletes from the *current* checkpoint forward; prior checkpoints still hold the raw history (good for audit, but storage grows). Note retention behavior; offer a compaction that also prunes old checkpoint rows in Phase 3 if storage matters.
- **Token-count accuracy.** Heuristic counts can under/over-estimate; `reserved_output_tokens` + `schema_headroom_pct` are the safety margin between the percentage trigger and the true window so an underestimate never overflows. Never feed `usage_metadata` into the trigger (stale by a turn; invalid post-compaction).
- **Window resolution failure.** OpenRouter lookup can fail or return nothing for a model alias. Fall through to `model_context_window` override, then `default_context_window` — never crash, never assume a window. A wrong-too-large window is the dangerous case, so the default is deliberately conservative.
- **Model swap mid-thread.** `OPENROUTER_MODEL` can change between runs; the resolved window (and thus the absolute trigger/target) changes with it. Since percentages live in config and tokens are derived at build, a swap just re-derives the budget — no stale absolute constant to update.
- **Interaction with progressive tool loading.** `active_tools` and tool schemas consume the window but live outside `messages`. The trigger explicitly counts bound-schema bytes via `_schema_bytes()` and reserves `schema_headroom_pct`, so a turn with many active tools + near-budget history is caught rather than silently overflowing.
- **Guardrails.** Compaction runs after `input_guard`, before `agent`; the generated summary is internal context, not user-facing output, so `output_guard` is unaffected. If summaries could surface verbatim, route them through output checks — currently they do not.
- **Determinism in tests.** LLM summaries are non-deterministic; test the *node mechanics* (split, removals, state writes) with a stub summarizer, and test summary *quality* separately with a fixed-seed/recorded fixture.

## Testing strategy

- **Window/budget** — `resolve_context_window` precedence (override → lookup → default); `usable_input_budget`/`trigger_tokens`/`target_tokens` math, incl. `absolute_trigger_cap` clamping and `schema_headroom_pct`/`reserved_output_tokens` subtraction; `CompactionConfig` band validator rejects `target_pct >= trigger_pct`.
- **Unit** — `count_request_tokens` includes system + schema bytes + messages (not messages alone); `pick_split` honors `target_tokens`, `keep_recent_min` precedence, and clean boundaries at *both* ends; never selects a split orphaning a `ToolMessage`.
- **Node** — `enabled: false` → `{}` always; mid-tool-cycle (last msg has `tool_calls`) → `{}`; under threshold → `{}` no-op; over threshold → correct `RemoveMessage` set + non-empty `running_summary`; summarizer raises → trim fallback, turn still succeeds; oversized lone message → `pick_split` returns 0, ingestion cap engaged.
- **Integration** — with a fixed `model_context_window` override, scripted long thread crosses the derived trigger, assert: request shrinks below `target_tokens`, summary populated, agent still answers a question whose answer was in the dropped span; resume `--thread` and assert `running_summary` restored from checkpoint and message IDs remain stable for id-based removal.
- **Boundary fixture** — thread with interleaved `AIMessage(tool_calls)`/`ToolMessage` pairs straddling the split point; assert no orphans post-compaction.
- **Regression** — token-per-turn growth curve flattens after compaction vs. the uncompacted baseline; this is the metric that justifies the feature.
- **Verification gate** — `mypy .` + the suite; a manual long-session smoke test before merge.

## Open questions

1. **Window source** — OpenRouter `/models` live lookup vs. a hand-maintained `model → window` map vs. config-only override. (Decided: override → OpenRouter lookup → conservative default; ship Phase 1 on override+default, add live lookup in Phase 3.)
2. **Cost cap alongside the percentage?** A pure percentage of a ~1M-token window rarely triggers and lets cost/latency grow. (Decided: optional `absolute_trigger_cap`, default null; set it when cost control matters.)
3. **Separate summary model?** A cheaper/faster model for summaries cuts cost *and* the on-trigger latency hiccup but adds a second client. (Lean: reuse `OPENROUTER_MODEL` via the clean `get_summary_llm`; switch if latency/cost data says otherwise.)
4. **Archive dropped raw messages** for later retrieval, or discard permanently? (Storage vs. recall trade-off — Phase 4.)
5. **Mid-loop compaction** for runaway single-turn tool output — worth the boundary complexity, or cap tool-output size instead? (Decided for Phase 1: cap via `max_tool_message_tokens`; mid-loop re-check deferred to Phase 4.)
6. **Should compaction feed `save_memory`** automatically (`extract_facts`), or keep memory strictly user-/model-initiated to avoid noise? (Lean: opt-in flag, default off.)

## Dependencies

No new hard dependency for Phase 1 — `trim_messages`, `RemoveMessage`, and `ChatOpenAI` token counting are already in the installed stack (langchain-core / langchain-openai). Optional at Phase 2/3:

```toml
# optional, evaluate as a build-vs-buy replacement for summarizer.py + node.py:
# "langmem",
```

> As with the tool-loading plan: `pyproject.toml` floors are stale; the lock resolves **langchain 1.3.8 / langgraph 1.x**. This design targets 1.x APIs (`RemoveMessage` + `add_messages`, `REMOVE_ALL_MESSAGES`, `usage_metadata`).