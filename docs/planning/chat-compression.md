# Chat Compression (Context Compaction) Plan

## Context

Conversation history grows unbounded. Every turn, `agent_node` sends the **entire** thread to the LLM:

```python
# agent/nodes.py (today)
response = llm_with_tools.invoke([system] + state["messages"], config)
```

`state["messages"]` accumulates via the `add_messages` reducer and is persisted in full by the checkpointer (SqliteSaver dev / PostgresSaver prod) per thread. Two failure modes follow as a long session or a tool-heavy loop runs:

1. **Context-window overflow** — eventually the request exceeds the model's window and the call hard-fails.
2. **Linear cost/latency growth** — even below the limit, every turn re-pays for the whole history; long threads get progressively slower and more expensive, and older detail crowds out instruction-following.

This plan adds **automatic compaction**: when the thread's token count crosses a high-water mark, older messages are summarized into a compact running summary and dropped from the live history, while recent messages are kept verbatim. This mirrors Claude Code's auto-compact and is the conversational-history analogue to the progressive-tool-loading work in `progressive-tool-loading.md` — both fight context bloat, from different planes.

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
- Trigger compaction by **token count** with hysteresis (high-water to compress, low-water target), so it fires rarely, not every turn.
- **Lossy-but-semantic** compression: summarize dropped history rather than hard-truncate.
- **Running summary** — successive compactions fold the prior summary into the new one; never re-summarize from raw each time (the raw is already gone).
- **Boundary integrity** — never orphan a `ToolMessage` from its parent `AIMessage` tool call; never cut mid-tool-cycle.
- Shrink the **persisted checkpoint**, not just the in-flight request (via `RemoveMessage`).
- Model-agnostic: a configured absolute token budget (the active model via `OPENROUTER_MODEL` is variable).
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

Compaction is governed by an absolute token budget, not a percentage of an unknown window:

```
                       trigger_tokens (high-water, e.g. 12000)
   live history grows ──────────────�╮
                                     ▼  compact once
   keep recent until under  target_tokens (low-water, e.g. 5000)
```

- **`trigger_tokens`** — when `count(system + summary + messages) > trigger_tokens`, compact.
- **`target_tokens`** — compaction drops oldest messages (oldest-first, on clean boundaries) until the *retained* set is under this. The gap between trigger and target is the **hysteresis band** that prevents compacting on consecutive turns.
- **`keep_recent_min`** — always retain at least the last *k* messages verbatim regardless of tokens, so the model never loses immediate context.

Defaults are conservative and configurable. If we later want window-relative budgets, add a per-model context-length table; the absolute budget keeps Phase 1 model-agnostic.

## Architecture (graph)

One new node, inserted at the **entry to each user turn**, before `agent`. Topology otherwise unchanged, so guardrail wiring is untouched.

```
START → input_guard ─[allowed]─► compaction ─► agent ─[tool_calls?]─► tools ─► agent
              │                                   └────────[done]────► output_guard → END
              └─[blocked]──────────────────────────────────────────────────────────► END
```

- **`compaction` node** runs once per user turn, between `input_guard` and `agent`. It token-counts; if under `trigger_tokens` it is a near-free no-op (count only). If over, it summarizes + emits removals + writes the new running summary to state.
- **`agent` node** injects `state["running_summary"]` into the system prompt (alongside memories) so the condensed history is always in context.

**Why entry-of-turn, not inside the agent↔tools loop:** compacting mid-loop risks cutting between an `AIMessage(tool_calls=...)` and its `ToolMessage` replies. Running only at a clean turn boundary (last message is a completed assistant or human turn) sidesteps the whole class of orphaning bugs. A tool-heavy *single* turn that balloons is handled as an edge case below (opt-in `tools→agent` re-check with boundary guard).

## State changes — `agent/state.py`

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
compaction/
  __init__.py
  models.py        # CompactionConfig (pydantic) + CompactionResult
  tokenizer.py     # count_tokens(messages, model) — model tokenizer w/ heuristic fallback
  summarizer.py    # make_summarizer(llm, cfg) -> running-summary runnable
  node.py          # make_compaction_node(...); pick_split(); boundary helpers
compaction_policy.yaml   # enabled, trigger/target tokens, keep_recent, summary model, strategy
agent/state.py     # + running_summary, last_compaction_index
agent/nodes.py     # agent_node injects running_summary into system prompt
agent/graph.py     # add compaction node + edges (input_guard|START → compaction → agent)
config.py          # load_compaction_config()
tests/test_compaction.py
```

### `compaction/models.py`

```python
class CompactionConfig(BaseModel):
    enabled: bool = True
    trigger_tokens: int = 12000          # high-water: compact above this
    target_tokens: int = 5000            # low-water: retained set aims under this
    keep_recent_min: int = 6             # always retain >= this many recent messages
    strategy: Literal["hybrid", "trim"] = "hybrid"
    summary_model: str | None = None     # default: reuse OPENROUTER_MODEL; allow a cheaper one
    summary_max_tokens: int = 512        # cap on the running summary itself
    extract_facts: bool = False          # Phase 4: push durable facts to long-term store
```

### `compaction/tokenizer.py`

```python
def count_tokens(messages, model: str) -> int:
    """Best-effort token count. Prefer the model tokenizer; fall back to a
    chars/4 heuristic if the tokenizer is unavailable (keeps it model-agnostic)."""
```

Prefer `ChatOpenAI.get_num_tokens_from_messages`; if usage metadata is available from the prior response (`response.usage_metadata`), trust that as the authoritative running count and avoid recomputation.

### `compaction/summarizer.py` — running summary (Factory pattern, matches the codebase)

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

def make_summarizer(llm, cfg):
    def summarize(existing_summary: str, dropped: list[BaseMessage]) -> str: ...
    return summarize
```

Folding `existing_summary + dropped` is what makes it a **running** summary: each compaction extends the prior one, since the raw messages are already gone.

### `compaction/node.py` — the node + split logic

```python
def make_compaction_node(summarizer, cfg, model, store=None):
    def compaction_node(state, config):
        msgs = state["messages"]
        total = count_tokens(msgs, model) + count_tokens_str(state.get("running_summary",""))
        if not cfg.enabled or total <= cfg.trigger_tokens:
            return {}                                  # cheap no-op
        split = pick_split(msgs, cfg)                  # oldest-first, clean boundary, keep_recent_min
        if split == 0:
            return {}                                  # nothing safely droppable this turn
        to_drop, keep = msgs[:split], msgs[split:]
        try:
            new_summary = summarizer(state.get("running_summary",""), to_drop)
        except Exception:
            new_summary = state.get("running_summary","")   # fallback → trim-only (drop without summary)
        return {
            "messages": [RemoveMessage(id=m.id) for m in to_drop],
            "running_summary": new_summary,
            "last_compaction_index": state.get("last_compaction_index",0) + len(to_drop),
        }
    return compaction_node
```

**`pick_split` rules (the safety core):**
- Walk oldest→newest accumulating tokens until the *remaining* (kept) set would fall under `target_tokens`.
- Never let `keep` drop below `keep_recent_min` messages.
- **Snap the split to a clean boundary:** the first *kept* message must not be a `ToolMessage` (its parent `AIMessage` would be gone). If the boundary lands mid tool-cycle, move it earlier/later to the nearest human/assistant boundary.
- Never drop the very last message if it's an `AIMessage` with unresolved `tool_calls` (we're mid-loop — defer compaction).

### `agent/nodes.py` — inject the summary

```python
prompt = BASE_SYSTEM.format(memories=memory_str)
summary = state.get("running_summary", "")
if summary:
    prompt += f"\n\n## Summary of earlier conversation\n{summary}"
# ... unchanged ...
```

Identical mechanism to memory injection — the summary rides in the system prompt, outside the trimmable `messages` window.

## Config — `compaction_policy.yaml`

```yaml
enabled: true
trigger_tokens: 12000
target_tokens: 5000
keep_recent_min: 6
strategy: hybrid          # hybrid | trim
summary_model: null       # null → reuse OPENROUTER_MODEL; or e.g. google/gemini-2.5-flash-lite
summary_max_tokens: 512
extract_facts: false      # Phase 4
```

Loaded via `config.load_compaction_config()`, mirroring `load_policies()` / `load_agent_config()`.

## Build vs. buy

Two maintained options can replace parts of this; worth evaluating before hand-rolling everything:

- **`langmem`** — `langmem.short_term.SummarizationNode` / `summarize_messages` implements running-summary compaction over LangGraph state, including token-budget triggering. Closest off-the-shelf fit.
- **LangChain v1 agent middleware** — `SummarizationMiddleware` provides drop-in history summarization for prebuilt agents.
- **`langchain_core.messages.trim_messages`** — covers the *trim* strategy and the boundary constraints (`start_on="human"`, `include_system=True`) for free; use it inside `pick_split` rather than reimplementing boundary math.

**Decision:** use `trim_messages` for boundary-safe truncation inside `pick_split`; hand-roll the summarizer + node for control over the system-prompt-injection design (which neither library does by default — they tend to keep the summary inline). Re-evaluate `langmem` at Phase 3 if maintenance grows.

## Phased rollout

**Phase 1 — Trim-only, no LLM.**
`tokenizer.py`, `CompactionConfig`, `compaction_node` with `strategy="trim"` using `trim_messages` + `RemoveMessage`. State field `running_summary` exists but stays empty. Proves token-counting, boundary safety, checkpoint shrink, and graph wiring with zero summarizer risk. Fully offline-testable.

**Phase 2 — Hybrid summarization.**
Add `summarizer.py`, running-summary fold, system-prompt injection in `agent_node`, summarizer-failure → trim fallback. Benchmark fidelity: does the agent still answer questions about early-thread facts after compaction?

**Phase 3 — Tuning & observability.**
Langfuse span per compaction (tokens before/after, ratio, summary length, latency); expose counters. Tune `trigger`/`target`/`keep_recent` against real transcripts. Optional cheaper `summary_model`.

**Phase 4 — Optional enhancements.**
`extract_facts`: before dropping a span, mine durable user facts → `save_memory` (so compaction *feeds* long-term memory). Optional retrieval over an archive of dropped raw messages (RAG-on-history) for "what did I say 200 turns ago" recall. Mid-loop compaction for runaway single-turn tool output (boundary-guarded `tools→agent` re-check).

## Edge cases & risks

- **Orphaned `ToolMessage`.** The dominant correctness risk. A `ToolMessage` whose parent `AIMessage(tool_calls=...)` was dropped will error at the API. `pick_split` must snap to clean boundaries; covered by a dedicated test fixture (interleaved tool turns).
- **Mid-tool-loop trigger.** If the last message is an `AIMessage` with pending `tool_calls`, defer — don't compact until the cycle completes.
- **Summarizer failure / timeout.** Never fail the user's turn. Fall back to trim-only (drop without summary) and log; the user still gets a response.
- **Single oversized message.** One message alone exceeds `target_tokens` (huge tool output / pasted log). Trimming can't help; options: hard-cap individual `ToolMessage` length at ingestion, or summarize that single message in place. Document the cap.
- **Summary drift / hallucination.** Running summaries can accrete errors over many folds. Mitigations: faithful-only prompt, `summary_max_tokens` cap, and keep `keep_recent` generous so recent ground truth dominates.
- **Checkpoint immutability expectations.** `RemoveMessage` deletes from the *current* checkpoint forward; prior checkpoints still hold the raw history (good for audit, but storage grows). Note retention behavior; offer a compaction that also prunes old checkpoint rows in Phase 3 if storage matters.
- **Token-count accuracy.** Heuristic counts can under/over-estimate; keep a safety margin between `trigger_tokens` and the true model window so an underestimate never overflows.
- **Interaction with progressive tool loading.** `active_tools` and tool schemas also consume the window but live outside `messages`. The token budget should account for the *bound tool schemas* too, or set `trigger_tokens` with headroom — otherwise a turn with many active tools + near-budget history can still overflow. Flagged for the combined design.
- **Guardrails.** Compaction runs after `input_guard`, before `agent`; the generated summary is internal context, not user-facing output, so `output_guard` is unaffected. If summaries could surface verbatim, route them through output checks — currently they do not.
- **Determinism in tests.** LLM summaries are non-deterministic; test the *node mechanics* (split, removals, state writes) with a stub summarizer, and test summary *quality* separately with a fixed-seed/recorded fixture.

## Testing strategy

- **Unit** — `count_tokens` accuracy band; `pick_split` honors `target_tokens`, `keep_recent_min`, and clean boundaries; never selects a split orphaning a `ToolMessage`.
- **Node** — under threshold → `{}` no-op; over threshold → correct `RemoveMessage` set + non-empty `running_summary`; summarizer raises → trim fallback, turn still succeeds.
- **Integration** — scripted long thread crosses `trigger_tokens`, assert: history shrinks below `target_tokens`, summary populated, agent still answers a question whose answer was in the dropped span; resume `--thread` and assert `running_summary` restored from checkpoint.
- **Boundary fixture** — thread with interleaved `AIMessage(tool_calls)`/`ToolMessage` pairs straddling the split point; assert no orphans post-compaction.
- **Regression** — token-per-turn growth curve flattens after compaction vs. the uncompacted baseline; this is the metric that justifies the feature.
- **Verification gate** — `mypy .` + the suite; a manual long-session smoke test before merge.

## Open questions

1. **Budget basis** — absolute `trigger_tokens` (proposed, model-agnostic) or a fraction of a per-model context table? (Lean: absolute now, add the table if multi-model tuning demands it.)
2. **Separate summary model?** A cheaper model for summaries saves cost but adds a second client. (Lean: reuse `OPENROUTER_MODEL` until cost data says otherwise.)
3. **Archive dropped raw messages** for later retrieval, or discard permanently? (Storage vs. recall trade-off — Phase 4.)
4. **Mid-loop compaction** for runaway single-turn tool output — worth the boundary complexity, or cap tool-output size instead? (Lean: cap first.)
5. **Should compaction feed `save_memory`** automatically (`extract_facts`), or keep memory strictly user-/model-initiated to avoid noise? (Lean: opt-in flag, default off.)

## Dependencies

No new hard dependency for Phase 1 — `trim_messages`, `RemoveMessage`, and `ChatOpenAI` token counting are already in the installed stack (langchain-core / langchain-openai). Optional at Phase 2/3:

```toml
# optional, evaluate as a build-vs-buy replacement for summarizer.py + node.py:
# "langmem",
```

> As with the tool-loading plan: `pyproject.toml` floors are stale; the lock resolves **langchain 1.3.8 / langgraph 1.x**. This design targets 1.x APIs (`RemoveMessage` + `add_messages`, `REMOVE_ALL_MESSAGES`, `usage_metadata`).
