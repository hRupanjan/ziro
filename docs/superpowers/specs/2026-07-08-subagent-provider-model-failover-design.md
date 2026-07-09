# Subagent Active-Provider + Ordered-Model Failover — Design

**Status:** design. Follows the provider↔model coupling work (`active_provider`
is now a first-class session value).

## Problem

1. Top-level agents pin a `model:` in `meta.yaml` but **no `provider:`** — self-consistent only by the coupling backstop's inference.
2. Subagents (`scout`/`reflector`) **hardcode** an OpenRouter model id (`deepseek/deepseek-v4-flash`). When the session runs on a *different* provider, that pin is meaningless (the coupling backstop silently swaps it to the active provider's default). Subagents should instead run on **whatever provider is active at spawn time**, pick a model from a curated per-provider list, and **fail over** to a backup model when a call errors.

## Decisions (from the user)

- **Ordered per-provider env list + automatic failover** — the subagent runs on the first model; on an API error the orchestrator retries the task on the next, then the next.
- **Per-provider config:** `<PROVIDER>_SUBAGENT_MODELS` (comma-separated, best-first).

## Design

### Req 1 — provider in agent YAMLs

Add `provider: openrouter` to the four shipped top-level agents (`default`,
`life_coach`, `researcher`, `researcher_docker` — all OpenRouter). The
`manage_agents set-provider <id> <provider>` CLI already exists (from the
multi-provider work). Subagents get **no** `provider:` — they inherit the active
one.

### Req 2 — subagent active provider + ordered model + failover

**a. Candidate list — `config.subagent_models(provider=None) -> list[str]`:**
```python
def subagent_models(provider=None):
    prov = provider or get_default_provider()
    raw = os.getenv(f"{prov.upper()}_SUBAGENT_MODELS", "")
    models = [m.strip() for m in raw.split(",") if m.strip()]
    return models or [get_default_model(prov)]   # always ≥1
```
Best-first ordering = both preference and the failover chain. Unset → the
provider's single default model (today's effective behavior, now explicit).

**b. Active-provider inheritance.** The session's resolved `active_provider` is
carried in the top-level `RunnableConfig["configurable"]["provider"]`
(`TurnRunner._build_config` + `ChatSession._make_config`). `run_subagent` reads
`cfg.get("provider") or get_default_provider()` — so a child uses the live
provider, never a hardcoded/global one. (Subagent child configs never set it, so
the fallback keeps grandchild/legacy paths unchanged.)

**c. `get_child_graph` builds from `(provider, model)`.** New params `provider`,
`model` replace the (already-unused) `llm` param. It builds the child LLM via
`get_llm(model, max_tokens=resolve_output_budget(model, child_cfg, provider),
reasoning_effort=child_profile.reasoning_effort, provider=provider,
retry_cfg=child_profile.load_retry_config())` — **not** `get_agent_llm`
(which would re-resolve the child's own/global provider). Cache key gains
`(provider, model)`: `(agent_id, fp, provider, model)`.

**d. Failover loop in `run_subagent`.** Replace the single
`get_child_graph` + `ainvoke` (+ the catch-all `except Exception` that returns
`status="error"`) with:
```
active_provider = cfg.get("provider") or get_default_provider()
candidates = subagent_models(active_provider)
last_error = None
for i, model in enumerate(candidates):
    graph = get_child_graph(agent_id, parent_rights, ..., provider=active_provider, model=model)
    child_config = {... "thread_id": f"{run_id}::m{i}" ...}   # a FRESH child thread per attempt
    try:
        final = await graph.ainvoke({"messages": [HumanMessage(task)]}, child_config)
    except GraphRecursionError:
        return SubagentRunResult(status="recursion", ...)     # step-limit, NOT a model fault → no failover
    except GraphBubbleUp:
        raise                                                 # HITL interrupt / command → propagate, never failover
    except Exception as exc:
        last_error = exc; logger.warning("subagent {} model {} failed: {}; failing over", run_id, model, exc); continue
    # success → extract handoff, persist transcript, return completed
    ...
return SubagentRunResult(status="error", summary=f"all {len(candidates)} models failed", error=str(last_error))
```
- **Per-attempt child thread** (`{run_id}::m{i}`) so a failed attempt's checkpoint
  never resumes the next attempt (each starts fresh). The logical `run_id`
  (result + transcript key) is unchanged and computed once outside the loop.
- `GraphRecursionError` → return (not a model fault). `GraphBubbleUp` (interrupts)
  → propagate (this also **fixes** today's bug where a subagent interrupt was
  swallowed as `status="error"`). Everything else → failover.

**e. Remove the hardcoded subagent models.** Delete `model: deepseek/...` from
`scout.agent.md` + `reflector.agent.md` frontmatter (the env list is
authoritative; `AgentProfile.model` no longer drives subagent selection).

### Config / docs

`.env.example`: add `OPENROUTER_SUBAGENT_MODELS=deepseek/deepseek-v4-flash,google/gemini-2.5-flash,minimax/minimax-m3`
under the OpenRouter section, with a note. CLAUDE.md Subagents (F09) section:
document active-provider inheritance + the ordered list + failover.

## Error handling

- `subagent_models` never returns empty (always ≥1). Whitespace/empty entries dropped.
- Failover catches provider/API errors broadly but re-raises `GraphBubbleUp`
  (interrupts) and returns early on `GraphRecursionError`.
- All-fail → `status="error"` with the last error, exactly one result (no partial).

## Testing

- `subagent_models`: parses `OPENROUTER_SUBAGENT_MODELS`; unset → `[get_default_model(prov)]`; strips blanks; provider-scoped.
- config threading: `TurnRunner`/`ChatSession` config carries `provider = active_provider`.
- `get_child_graph`: builds via `get_llm(model, provider=…)` (not get_agent_llm); cache key includes provider+model (different pair → different graph).
- Failover: first model raises → second used (assert the second graph's model ran and returned completed); all raise → `status="error"`; `GraphRecursionError` → `status="recursion"` with no failover; `GraphBubbleUp` propagates.
- Fresh per-attempt thread id (`::m{i}`).
- Agent YAMLs carry `provider: openrouter`.

## Out of scope

- Per-subagent tiers (one list per provider for all subagents).
- Top-level agent model failover (subagents only).
- A live-catalog model router (env list only).
