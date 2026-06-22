# Message Sending Failure Retry Plan

## Context

Every agent turn ends in exactly one provider call: `agent_node` builds the request and runs

```python
# app/graph/nodes.py:140 (today)
response = llm_with_tools.invoke([system] + clean_messages, config)
```

`llm_with_tools` is `llm.bind_tools(tools)` where `llm` is the `ChatOpenAI` instance built once at startup by `get_agent_llm(profile)` → `get_llm(...)` (`app/core/config.py:118`) and threaded through `build_graph(...)` (`app/main.py:40,49`). That single `.invoke(...)` is the only place the agent talks to OpenRouter on the hot path.

OpenRouter and the network beneath it fail **transiently** all the time: connect/read timeouts, `429 Too Many Requests` (rate limit / upstream saturation), and `5xx` from OpenRouter or the underlying provider. Today any one of these raises straight out of `.invoke(...)`. There is **no retry**. The exception propagates up through the graph and surfaces to the user as a failed turn — a single dropped packet or a one-second rate-limit blip burns the whole turn.

There is already an empty/error **fallback** below this call, but it does not retry — it only catches the *non-raising* failure modes:

```python
# app/graph/nodes.py:142-166
finish_reason = getattr(response, "response_metadata", {}).get("finish_reason", "")
if finish_reason == "error" or (not response.content and not getattr(response, "tool_calls", None)):
    ...
    return {"messages": [AIMessage(content=fallback)]}   # last-resort net
```

And the graph router has a second net for *empty* replies (reasoning-only turns) — `reprompt` → `reply_fallback` (`app/graph/graph.py:99-169`). Both of those only engage **after** a response object comes back. They do nothing when `.invoke(...)` itself **raises** a `httpx.TimeoutException` / `RateLimitError` / `5xx`.

This plan adds a **retry layer that sits beneath that existing fallback**: bounded exponential backoff with jitter around the provider call, so a transient timeout/429/5xx is retried — and only recovered, transparently, within `N` attempts — before any error is ever surfaced. Terminal failures (auth, malformed `400`) must **not** be retried; they fail fast. The whole feature is gated by config and degrades to today's behavior when disabled.

### The enabling observation

LangChain Runnables already carry a first-class retry wrapper: `Runnable.with_retry(...)`. It is built precisely for this — it re-invokes the runnable on a configured exception set with exponential backoff + jitter, transparently to every caller, and (critically) emits its own retry **spans** under the active callback handler. Since the agent's LLM is a Runnable and the Langfuse `CallbackHandler` is already wired through `config["callbacks"]` (`app/main.py:33-34`), wrapping the `ChatOpenAI` in `get_llm` means **zero changes to the call site's contract** and free observability of the retries. We attach retry once, at construction, exactly where reasoning/`max_tokens` gating already lives.

## Key Abstraction: a retry-wrapped `ChatOpenAI`

`get_llm()` returns the same `Runnable` interface it does today; callers (`get_agent_llm`, `agent_node`'s `llm.bind_tools(...)`) are unchanged. The difference is internal: before returning, `get_llm` wraps the model in `.with_retry(...)` configured from a small `RetryConfig`, classifying **retryable** vs **terminal** exceptions.

```
meta.yaml `retry:` block  (or OPENROUTER_* env fallback)
    └─► RetryConfig (Pydantic)               # attempts, base delay, max delay, on/off
            └─► get_llm(...) → ChatOpenAI.with_retry(
                    retry_if_exception_type=(<retryable set>),
                    stop_after_attempt=cfg.max_attempts,
                    wait_exponential_jitter=True,
                )
                    └─► get_agent_llm(profile)  → bind_tools → agent_node.invoke()
                            └─► Langfuse spans: one per retry attempt
```

`.bind_tools(...)` on a retrying runnable preserves the retry wrapper (bind composes through), so the wrap survives all the way to the `agent_node` call site without that site knowing it exists.

## Architecture

The graph topology is **completely unchanged**. Retry is invisible at the node/edge level — it lives inside the LLM Runnable. The diagram below shows where retry slots in relative to the two existing nets it composes with.

```
agent_node.invoke([system] + clean_messages, config)
        │
        ▼
  ┌─────────────────────────── ChatOpenAI.with_retry ───────────────────────────┐
  │  attempt 1 ──[timeout / 429 / 5xx]──► wait = base * 2^(n-1) + jitter ──► retry│
  │  attempt 2 ──[same]──► wait ──► retry ...  up to max_attempts                 │
  │  attempt n ──[success]──► response                                           │
  │             ──[terminal: auth / 400]──► RAISE immediately (no retry)         │
  │             ──[retryable, attempts exhausted]──► RAISE                       │
  └──────────────────────────────────────────────────────────────────────────────┘
        │ success                                  │ raised (exhausted / terminal)
        ▼                                          ▼
  finish_reason / empty-reply check          propagates out of agent_node →
  (nodes.py:142-166) → fallback msg          turn fails (today's behavior)
        │
        ▼
  router empty-reply net (graph.py) → reprompt / reply_fallback
```

Three independent nets, composing rather than conflicting:

1. **Retry (new, lowest layer)** — recovers a *raising* transient failure before any response exists. Only this layer touches the network.
2. **finish_reason/empty guard (`nodes.py:142-166`)** — catches a *returned* error/empty response (e.g. `finish_reason=="error"`, safety-filtered empty content). Runs only if retry produced a response object.
3. **Router empty-reply net (`graph.py`)** — catches a reasoning-only AIMessage and re-prompts/falls back.

Retry sits strictly **beneath** (1) and (2): if retries exhaust and the call still raises, the turn fails exactly as today; if a retry eventually returns a response that is empty/`finish_reason=="error"`, the existing fallback handles it unchanged. No double-handling — a raise and a returned-error are disjoint outcomes.

### Why wrap in `get_llm`, not in `agent_node`

The card lists both `app/core/config.py` (attach retry) and `app/graph/nodes.py` (wrap `invoke`). We attach the retry **once in `get_llm`** and leave `nodes.py` as-is. Rationale:

- `with_retry` is the idiomatic, callback-aware mechanism; a hand-rolled `try/except` loop in `agent_node` would re-implement backoff, would not emit retry spans, and would have to be duplicated anywhere else the LLM is invoked (e.g. the summary LLM, guardrail backends).
- The summary LLM (`get_summary_llm`) and any future provider call benefit from the same one-line wrap.
- `nodes.py` stays a thin orchestrator — its only adjustment is a comment noting the call is now retry-wrapped (so future readers don't add a redundant inner loop).

The `nodes.py` "changed file" in the card is therefore satisfied by a one-line clarifying comment at `nodes.py:140`; no behavioral edit there.

## Classifying retryable vs terminal exceptions

This is the correctness core. `ChatOpenAI` (OpenRouter via the OpenAI-compatible client) raises `openai.*` exceptions over an `httpx` transport. Classification:

| Exception | HTTP | Retry? | Rationale |
|---|---|---|---|
| `httpx.TimeoutException` (Connect/Read/Write/Pool) | — | **yes** | transient network stall |
| `httpx.ConnectError` / `httpx.RemoteProtocolError` | — | **yes** | dropped/refused connection |
| `openai.APITimeoutError` | — | **yes** | client-side timeout wrapper |
| `openai.APIConnectionError` | — | **yes** | network layer failure |
| `openai.RateLimitError` | 429 | **yes** | back off and retry (the canonical case) |
| `openai.InternalServerError` | 5xx | **yes** | upstream/provider transient |
| `openai.APIStatusError` with `status_code >= 500` | 5xx | **yes** (predicate) | generic 5xx catch-all |
| `openai.AuthenticationError` | 401 | **no** | bad key — retry never helps |
| `openai.PermissionDeniedError` | 403 | **no** | terminal |
| `openai.BadRequestError` | 400 | **no** | malformed request — retry never helps |
| `openai.NotFoundError` | 404 | **no** | bad model id — terminal |
| `openai.UnprocessableEntityError` | 422 | **no** | terminal |

`with_retry`'s `retry_if_exception_type` takes a tuple of types, so the unambiguously-retryable types go in directly. The `5xx-but-not-a-dedicated-subclass` case (`APIStatusError` where `status_code >= 500`) is a **subclass-of-`APIStatusError` predicate**: include `APIStatusError` in the tuple **only if** we can also constrain it to `>= 500`. Since `with_retry` keys on type, not predicate, we instead define a tiny retryable base set of the concrete transient types above (which already covers 429 via `RateLimitError` and 5xx via `InternalServerError`), and leave the rare bare-`APIStatusError` 5xx to fall through — acceptable, and avoids accidentally retrying a `400` that shares the `APIStatusError` base. The retryable tuple is built in `app/core/retry.py` so it has a single source of truth and is import-guarded (openai may expose slightly different names across versions).

```python
# app/core/retry.py
def retryable_exceptions() -> tuple[type[BaseException], ...]:
    """Transient exception types worth retrying. Import-guarded so a missing/renamed
    openai symbol degrades to the httpx-only set rather than crashing import."""
    types: list[type[BaseException]] = []
    try:
        import httpx
        types += [httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError]
    except Exception:
        pass
    try:
        import openai
        for name in ("APITimeoutError", "APIConnectionError", "RateLimitError", "InternalServerError"):
            t = getattr(openai, name, None)
            if isinstance(t, type):
                types.append(t)
    except Exception:
        pass
    return tuple(types) or (Exception,)   # never empty; worst case retry-all (still bounded)
```

The `(Exception,)` floor is deliberate: if neither `httpx` nor `openai` is importable (impossible in this stack, but defensive), retry still bounds the failure rather than no-op'ing. Terminal types are simply **absent** from the tuple, so `with_retry` re-raises them on the first occurrence → fail fast.

## New / changed files

```
app/core/retry.py        # NEW: RetryConfig (pydantic) + retryable_exceptions() + apply_retry(runnable, cfg)
app/core/config.py       # load_retry_config(); get_llm() wraps the model via apply_retry(...)
app/core/agent_profiles.py  # AgentProfile.load_retry_config() (mirrors load_compaction_config)
app/agents/<agent_id>/meta.yaml   # OPTIONAL `retry:` block (see "Config" — env fallback also supported)
app/graph/nodes.py       # one-line comment at :140 noting the call is retry-wrapped (no behavior change)
tests/test_retry.py      # NEW
```

### `app/core/retry.py`

```python
from __future__ import annotations
from pydantic import BaseModel, model_validator

class RetryConfig(BaseModel):
    enabled: bool = True            # master flag: off → no wrap, today's behavior
    max_attempts: int = 3           # total tries incl. the first (stop_after_attempt)
    exponential_jitter: bool = True # LangChain wait_exponential_jitter
    base_delay: float = 1.0         # seconds; first backoff ~base_delay
    max_delay: float = 20.0         # cap a single backoff (avoid a 30s stall)
    max_elapsed: float | None = 60.0  # optional total wall-clock cap across attempts

    @model_validator(mode="after")
    def _check(self):
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if self.base_delay <= 0 or self.max_delay < self.base_delay:
            raise ValueError("require 0 < base_delay <= max_delay")
        return self


def apply_retry(runnable, cfg: RetryConfig):
    """Wrap a Runnable in bounded exponential-backoff retry, or return it unchanged
    when retry is disabled or a single attempt is configured."""
    if not cfg.enabled or cfg.max_attempts <= 1:
        return runnable
    return runnable.with_retry(
        retry_if_exception_type=retryable_exceptions(),
        stop_after_attempt=cfg.max_attempts,
        wait_exponential_jitter=cfg.exponential_jitter,
    )
```

Notes on the `with_retry` surface (LangChain 1.x): `wait_exponential_jitter=True` enables jittered exponential backoff; `stop_after_attempt` is the **total** attempt count (so `3` = 1 initial + 2 retries). `base_delay`/`max_delay`/`max_elapsed` are carried in `RetryConfig` for forward-compat and for the storm cap (see Risks); if the installed `with_retry` signature does not expose explicit wait-bound knobs, `apply_retry` still honors `enabled`/`max_attempts`/jitter, and the wall-clock cap is enforced by `max_delay` keeping any single backoff small. Pin the exact knobs against the resolved `langchain-core` version at implementation time (the lock resolves langchain-core 1.x — `with_retry` exists and accepts these kwargs).

### `app/core/config.py` — load + attach

Add a loader mirroring `load_compaction_config()` (`config.py:76-90`), then wrap inside `get_llm` after the existing kwargs/reasoning gating (`config.py:155-165`):

```python
def load_retry_config(path: str | Path | None = None):
    """Load `retry:` from a meta-style file → RetryConfig. Missing file/section →
    env-or-library defaults. Mirrors load_compaction_config()."""
    from app.core.retry import RetryConfig
    import os
    path = Path(path) if path is not None else None
    data: dict = {}
    if path is not None and path.exists():
        with path.open() as f:
            doc = yaml.safe_load(f) or {}
        data = doc.get("retry", {}) or {}
    # Env fallback fills any unset field (env var path; see "Config" recommendation).
    data.setdefault("max_attempts", int(os.getenv("OPENROUTER_MAX_RETRIES", "3")))
    data.setdefault("base_delay", float(os.getenv("OPENROUTER_RETRY_BASE_DELAY", "1.0")))
    return RetryConfig(**data)
```

```python
# get_llm(...), replacing the final `return ChatOpenAI(...)` at config.py:155
def get_llm(model=None, max_tokens=None, retry_cfg=None):
    ...
    llm = ChatOpenAI(
        model=resolved_model,
        api_key=SecretStr(OPENROUTER_API_KEY),
        base_url=OPENROUTER_BASE_URL,
        default_headers={"HTTP-Referer": "DeepAgent", "X-Title": "DeepAgent"},
        reasoning=reasoning,
        **kwargs,
    )
    from app.core.retry import apply_retry, RetryConfig
    return apply_retry(llm, retry_cfg or RetryConfig())   # default cfg → retry on, today's reliability ↑
```

`get_agent_llm(profile)` (`config.py:168-180`) passes the per-agent config through:

```python
def get_agent_llm(profile):
    from app.compaction.window import resolve_output_budget
    cfg = profile.load_compaction_config()
    max_out = resolve_output_budget(profile.model or OPENROUTER_MODEL, cfg)
    return get_llm(profile.model, max_tokens=max_out, retry_cfg=profile.load_retry_config())
```

### `app/core/agent_profiles.py` — per-agent resolution

Mirror `load_compaction_config()` (`agent_profiles.py:84-85`) so retry follows the same per-agent → root → default fallback chain. `retry:` lives in `meta.yaml` (already read by the profile), so resolve against the agent's `meta.yaml`:

```python
def load_retry_config(self):
    from app.core.config import load_retry_config
    return load_retry_config(self._resolve("meta.yaml"))
```

## Config — recommendation: `retry:` block in `meta.yaml`, with env fallback

Two paths are viable; **recommend the per-agent `meta.yaml` block as primary, with `OPENROUTER_MAX_RETRIES` (and friends) as the global env fallback** that fills any unset field.

**Why `meta.yaml` and not a new `retry_policy.yaml`:** unlike compaction (which has rich, multi-field policy and warrants its own `compaction_policy.yaml`), retry is 3–4 scalars. The per-agent profile loader already opens `meta.yaml` for every agent (`agent_profiles.py:113-127`), and retry is operational metadata about *how* the agent talks to its model — the same plane as `model:`. Adding a `retry:` sub-block keeps it co-located with `model:` and avoids a fifth policy file per agent. This matches the established loader pattern (`AgentProfile._resolve(...)` → root fallback → library default) without new file plumbing.

**Why also env:** retry tuning is often an ops/deploy decision applied uniformly (e.g. dial attempts down under a known-bad provider window) and is the card's named knob (`OPENROUTER_MAX_RETRIES`). The env value fills any field the YAML omits, so an operator can override globally without touching every agent's `meta.yaml`. Precedence: **explicit `meta.yaml` field > env var > library default.**

```yaml
# app/agents/<agent_id>/meta.yaml
name: Life Coach
description: Warm, non-judgmental life coach using an invisible reflection framework.
enabled: true
model: google/gemini-2.5-flash-lite-preview-09-2025

# NEW (optional). Omit the whole block to use OPENROUTER_* env / library defaults.
retry:
  enabled: true            # false → no wrap, exactly today's behavior
  max_attempts: 3          # total tries incl. first; OPENROUTER_MAX_RETRIES env fills if omitted
  exponential_jitter: true
  base_delay: 1.0          # seconds (OPENROUTER_RETRY_BASE_DELAY)
  max_delay: 20.0          # per-attempt backoff cap
  max_elapsed: 60.0        # total wall-clock cap across attempts (storm guard); null disables
```

```bash
# .env (global fallback for any agent that omits the field)
OPENROUTER_MAX_RETRIES=3
OPENROUTER_RETRY_BASE_DELAY=1.0
```

## Integration points (exact file:line refs)

- **`app/core/config.py:118-165`** — `get_llm()`: add `retry_cfg` param; wrap the constructed `ChatOpenAI` via `apply_retry(...)` before returning (replaces the bare `return ChatOpenAI(...)` at `:155`). Keep the existing `supports_parameter` gating (`:145-153`) untouched — retry is orthogonal.
- **`app/core/config.py:168-180`** — `get_agent_llm()`: pass `retry_cfg=profile.load_retry_config()` into `get_llm(...)`.
- **`app/core/config.py:76-90`** — add `load_retry_config()` directly after `load_compaction_config()`, same shape.
- **`app/core/agent_profiles.py:84-85`** — add `AgentProfile.load_retry_config()` after `load_compaction_config()`.
- **`app/graph/nodes.py:140`** — the call `llm_with_tools.invoke(...)`; `llm` is already retry-wrapped at construction (bind composes through), so this line is unchanged except a clarifying comment. The existing `finish_reason`/empty net at `:142-166` stays as the last-resort handler for *returned* errors.
- **`app/main.py:40`** — `llm = get_agent_llm(profile)`: no change needed; retry flows in via the profile. `langfuse_handler` already attached to `config["callbacks"]` at `:33-34` → retry spans appear automatically.
- **`app/core/config.py:93-115`** — `get_summary_llm()`: out of scope for v1, but a future one-liner (`apply_retry(model, cfg)`) gives the compaction summarizer the same resilience. Noted, not implemented.

## Dependencies

**No new hard dependency.** `Runnable.with_retry` ships in `langchain-core` (1.x, already locked); `openai` and `httpx` are transitive deps of `langchain-openai` (already installed). The `retryable_exceptions()` import guards mean a version skew in `openai`'s exception names degrades gracefully rather than breaking import.

> Consistent with the compaction plan's note: `pyproject.toml` floors are stale; the lock resolves langchain-core 1.x where `with_retry(retry_if_exception_type=..., stop_after_attempt=..., wait_exponential_jitter=...)` is available.

## Risks & mitigations

- **Double-billing on non-idempotent retries.** Re-invoking a chat completion that *partially* succeeded server-side could bill twice. **Low risk** for chat completions: a retryable failure (timeout/429/5xx) means we did not get a usable response, so the prior partial work is already wasted; OpenRouter bills on completion, and a 5xx/timeout generally means no billable completion. Mitigation: keep `max_attempts` small (3) and never retry `400`/terminal (those *did* reach the server meaningfully). Accept the rare double-charge as cheaper than a failed turn.
- **Retry storms under sustained outage.** If OpenRouter is down for minutes, every turn fans out `max_attempts` calls with growing backoff — amplifying load against an already-struggling provider and stalling the user for the full backoff sum. Mitigations: (1) `max_delay` caps any single backoff (default 20s); (2) `max_elapsed` caps total wall-clock across attempts (default 60s) so a turn fails fast-ish rather than hanging; (3) bounded `max_attempts`. Document that under a *known* sustained outage, operators set `OPENROUTER_MAX_RETRIES=1` (or `retry.enabled: false`) to fail fast.
- **Hiding a real, persistent error behind latency.** A misconfig that always 5xx's now costs `max_attempts × backoff` before surfacing. Mitigation: terminal classes (`400`/`401`/`403`/`404`/`422`) fail fast by construction; only genuinely-transient classes are retried, and total time is capped.
- **Composing with the empty-reply nets.** A retry that *succeeds* but returns an empty/`finish_reason=="error"` response must still hit the existing fallback, not loop. It does: retry only re-runs on a **raise**; a returned-but-empty response is a successful invoke from `with_retry`'s view, so control falls straight through to `nodes.py:142-166`. No interaction, no double-handling. Covered by a test.
- **Async path.** `agent_node` uses sync `.invoke`; the tool node uses `.ainvoke`. `with_retry` wraps both sync and async transparently, so if any LLM call later moves to `ainvoke`, retry still applies. No action needed now.
- **Span noise.** Each attempt emits a Langfuse span; a flapping provider could clutter traces. Acceptable — that *is* the signal — and bounded by `max_attempts`.

## Acceptance criteria

1. **Injected `429` recovers within N attempts.** With a stub LLM that raises `RateLimitError` on the first `max_attempts-1` calls then returns a valid `AIMessage`, a turn completes successfully and the user sees the real answer (no fallback).
2. **Injected timeout recovers.** Same as (1) with `httpx.ReadTimeout` / `openai.APITimeoutError`.
3. **Terminal `400` fails fast.** A stub raising `openai.BadRequestError` raises out of `.invoke(...)` on the **first** attempt — exactly one underlying call, no backoff sleep.
4. **Exhaustion falls through to today's behavior.** A stub that always raises a retryable error raises after exactly `max_attempts` calls; the turn fails as it does today (no new swallowing).
5. **Disabled = no-op.** `retry.enabled: false` (or `max_attempts: 1`) returns an unwrapped runnable — exactly one call, no retry, identical to pre-feature behavior.
6. **Composes with empty-reply net.** A retry that returns an empty/`finish_reason=="error"` response triggers the existing `nodes.py:142-166` fallback, not another retry.
7. **Langfuse trace shows retry spans.** With the handler wired (`app/main.py:33-34`), a recovered turn shows one child span per attempt under the turn's trace.
8. **Config precedence.** `meta.yaml` `retry.max_attempts` overrides `OPENROUTER_MAX_RETRIES`, which overrides the library default; band/validator rejects `max_attempts < 1` and `max_delay < base_delay`.

## Testing

- **Classification unit** — `retryable_exceptions()` contains the transient set (timeout, connect, 429, 5xx) and **excludes** terminal types (`BadRequestError`, `AuthenticationError`, `NotFoundError`); import-guard returns `(Exception,)` floor when `openai` symbols are absent (monkeypatch).
- **`apply_retry` unit** — `enabled=false` and `max_attempts<=1` return the **same object** (identity check); otherwise return a distinct wrapped runnable.
- **Recovery (count-based, no real sleep)** — a `FakeListLLM`-style stub that raises K times then yields a message; assert the wrapper returns the message and the underlying was called `K+1` times. Patch the backoff sleep so the test is fast. Run for `RateLimitError` and a timeout type.
- **Fail-fast** — terminal stub → exactly one underlying call, exception propagates.
- **Exhaustion** — always-raise retryable stub → exactly `max_attempts` calls, then raise.
- **Config** — `load_retry_config()` precedence (`meta.yaml` field > env > default); `RetryConfig` validator rejects `max_attempts=0` and `max_delay < base_delay`; missing file/section → defaults.
- **Integration (graph)** — build the graph with a flaky stub LLM (raise-then-succeed) injected as `llm`; run a turn end-to-end; assert the real answer surfaces (retry recovered before any node-level fallback). Then a stub returning an empty response post-retry → existing `reply_fallback`/`finish_reason` net engages.
- **Verification gate** — `mypy .` + the suite; a manual smoke test against a throttled key (or a local proxy injecting 429) confirming spans appear in Langfuse.

## Phased task checklist

**Phase 1 — Core retry, config-driven (the whole small feature).**
- [ ] `app/core/retry.py`: `RetryConfig` (pydantic + validator), `retryable_exceptions()` (import-guarded), `apply_retry(runnable, cfg)`.
- [ ] `app/core/config.py`: `load_retry_config()` (meta-section + `OPENROUTER_*` env fallback); `get_llm(..., retry_cfg=None)` wraps via `apply_retry`; `get_agent_llm` passes `profile.load_retry_config()`.
- [ ] `app/core/agent_profiles.py`: `AgentProfile.load_retry_config()` (resolves `meta.yaml`).
- [ ] `app/agents/default/meta.yaml` + `app/agents/researcher/meta.yaml`: optional `retry:` block (documented; can be omitted to use env/default).
- [ ] `app/graph/nodes.py:140`: clarifying comment only (call is now retry-wrapped; no behavior change).
- [ ] `tests/test_retry.py`: classification, `apply_retry` identity/wrap, recovery (429 + timeout), fail-fast (400), exhaustion, disabled no-op, config precedence, graph integration + empty-reply composition.
- [ ] `mypy .` clean; suite green.

**Phase 2 — Observability & rollout polish (optional, fast).**
- [ ] Confirm Langfuse retry spans render under the turn trace (manual, with handler wired at `main.py:33-34`); add a `logger.warning` on each retry with attempt # + exception class for log-based alerting.
- [ ] Enforce `max_elapsed` total wall-clock cap (storm guard) if the resolved `with_retry` doesn't bound total time via `max_delay` alone.
- [ ] Document the `OPENROUTER_MAX_RETRIES=1` / `retry.enabled: false` fast-fail switch for known sustained outages in `CLAUDE.md` env notes.

**Phase 3 — Extend coverage (optional).**
- [ ] Wrap `get_summary_llm()` (compaction summarizer) and guardrail backends with `apply_retry` for the same resilience, reusing the same `RetryConfig`.
