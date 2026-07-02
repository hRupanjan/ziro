# Centralized LLM Adapter

**Date:** 2026-07-02
**Status:** Approved design — ready for implementation plan

## Goal

Every LLM call in the codebase currently constructs `ChatOpenAI` directly
(3 sites in `app/core/config.py`), with retry, model-catalog gating, and
reasoning/max-tokens logic scattered across `nodes.py`, `config.py`, and
`model_specs.py`. There is no single seam to switch provider — everything is
implicitly OpenRouter.

Centralize every LLM call behind an `LLMAdapter` interface, with
`OpenrouterAdapter` as the concrete (and, for now, only) implementation.
Provider becomes a per-agent config flag (`meta.yaml` `provider:`), not a
hardcoded import.

## Decisions (locked)

| Decision | Choice |
|---|---|
| Adapter shape | Wraps a LangChain `Runnable` internally (`ChatOpenAI`) — does not reimplement LangGraph's tool-calling/streaming plumbing |
| Provider switch | Per-agent `meta.yaml` `provider:` field (default `"openrouter"`), mirrors existing `model:` |
| Providers shipped | `OpenrouterAdapter` only. Interface designed to generalize; no second implementation built now |
| Retry ownership | Moves into the adapter (applied once at construction / on `bind_tools()`); `nodes.py` no longer calls `apply_retry` manually |
| Model catalog | `app/core/model_specs.py` relocates to `app/llm/openrouter_catalog.py` (OpenRouter-specific `/models` fetch/cache, unchanged logic) — "model list" and "max_token data" now live under the adapter package |
| Streaming | `stream`/`astream` are part of the ABC and implemented by `OpenrouterAdapter`, even though no current call site invokes them directly (LangGraph's per-token streaming already works via `config` passthrough into `invoke`) |
| Existing factory functions | `get_llm` / `get_agent_llm` / `get_summary_llm` / `get_reflection_llm` keep their signatures in `app/core/config.py`, now building/returning adapters instead of raw `ChatOpenAI` |

## Architecture

New package **`app/llm/`**:

- **`app/llm/adapter.py`** — `LLMAdapter(ABC)`:
  ```python
  invoke(messages, config=None) -> BaseMessage
  ainvoke(messages, config=None) -> BaseMessage
  stream(messages, config=None) -> Iterator[BaseMessageChunk]
  astream(messages, config=None) -> AsyncIterator[BaseMessageChunk]
  bind_tools(tools) -> LLMAdapter          # returns a new instance
  model: str                                # property
  context_window() -> int | None
  max_output_tokens() -> int | None
  supports(parameter: str) -> bool | None
  ```
  `config` passthrough is load-bearing: LangGraph's `stream_mode="messages"`
  token streaming and the Langfuse handler both depend on the `RunnableConfig`
  callbacks reaching the underlying chat model's `.invoke()`. The adapter
  forwards `config` untouched, so graph-level streaming and tracing are
  unaffected by this refactor — no call-site changes needed in `cli/runner.py`
  or `graph/graph.py` for that.

- **`app/llm/openrouter_adapter.py`** — `OpenrouterAdapter(LLMAdapter)`:
  - Constructor takes `model, api_key, base_url, headers, max_tokens=None,
    reasoning_effort=None, retry_cfg=None`.
  - Builds `ChatOpenAI(...)`, wraps it once via `apply_retry(runnable,
    retry_cfg)` (`app/core/retry.py`, unchanged) — every `invoke`/`stream`
    call is retried per policy automatically.
  - `bind_tools(tools)` builds a new tools-bound + retry-wrapped runnable and
    returns a **new** `OpenrouterAdapter` instance wrapping it (immutable,
    matches today's `llm.bind_tools(tools)` call shape at the `nodes.py` call
    site).
  - Request-kwarg gating (`max_completion_tokens`, `reasoning` via
    `extra_body`) reuses `openrouter_catalog.supports_parameter()` — same
    logic `get_llm()` has today, just relocated and now adapter-internal.

- **`app/llm/openrouter_catalog.py`** — relocated verbatim from
  `app/core/model_specs.py` (`ModelSpec`, disk-cached `/models` fetch,
  `get_context_length`, `get_max_completion_tokens`, `supports_parameter`,
  `supports_multimodal`, `list_model_ids`, `reset_cache`). Pure move — OpenRouter's
  wire format belongs under the adapter package, not `app/core`.

- **`app/llm/factory.py`** — `build_adapter(provider, model, ..., retry_cfg)`:
  small registry `{"openrouter": OpenrouterAdapter}`. Unknown provider raises
  `ValueError` at build time (fail fast, no silent fallback).

### `app/core/config.py` changes

`get_reflection_llm`, `get_summary_llm`, `get_llm`, `get_agent_llm` keep their
current signatures and call sites (12 across the codebase, unchanged) but now
call `app.llm.factory.build_adapter(...)` and return an `OpenrouterAdapter`
instance instead of constructing `ChatOpenAI` inline. `get_agent_llm` resolves
`profile.provider` (new field) in addition to `profile.model` and loads
`profile.load_retry_config()` once here (previously loaded in `nodes.py`).

### `app/graph/nodes.py` changes

`make_agent_node` drops `from app.core.retry import apply_retry` and the
`_retry_cfg = profile.load_retry_config()` / `apply_retry(...)` call — the
`llm` it receives is already a retry-wrapped adapter. The call site becomes:

```python
llm_with_tools = llm.bind_tools(tools)
...
response = llm_with_tools.invoke([system] + clean_messages, config)
```

### `app/core/agent_profiles.py` changes

`AgentProfile` gains `provider: str | None = None` (parsed from `meta.yaml`
`provider:`, mirroring the existing `model` field at line 245).

### `app/cli/manage_agents.py` changes

New `set-provider <agent_id> <provider>` subcommand, mirroring the existing
`set-model` (writes `provider:` into the agent's `meta.yaml`).

### Call sites requiring changes

`app/core/config.py`, `app/graph/nodes.py`, `app/core/agent_profiles.py`,
`app/cli/manage_agents.py`, plus a mechanical import-path fix (only the
`from app.core.model_specs import ...` line) in: `app/compaction/window.py`,
`app/io/attachments.py`, `app/commands/builtins.py`, `app/tui/app.py`.

### Call sites requiring NO changes

`app/memory/reflection.py`, `app/compaction/summarizer.py` — both call
`llm.invoke(prompt)` with a plain string; `OpenrouterAdapter.invoke` accepts
the same shape, so these are unaffected by construction moving into the
adapter. Also unaffected: `app/main.py`, `app/commands/session.py`,
`app/subagents/orchestrator.py`, `app/queue/worker.py`, `app/cli/runner.py`,
`app/cli/run_scenarios.py`, `app/cli/show_graph.py`, `app/graph/graph.py` —
all consume `get_llm`/`get_agent_llm`/`get_summary_llm`/`get_reflection_llm`
results opaquely already.

## Testing

- `tests/test_llm_adapter.py` (new) — ABC contract; `OpenrouterAdapter`
  `invoke`/`ainvoke`/`stream`/`astream`/`bind_tools` against a mocked/fake
  underlying runnable; retry-wrap-at-construction; `bind_tools` returns a new
  immutable instance; `factory.build_adapter` provider dispatch + unknown
  provider raises.
- `tests/test_model_specs.py` → renamed to `tests/test_openrouter_catalog.py`,
  same test bodies, import path updated.
- `tests/test_retry.py` — unaffected, `RetryConfig`/`apply_retry` unchanged.
- `tests/test_config.py` — extended to assert the 4 factory functions return
  `OpenrouterAdapter` instances with the expected model/retry config.
- `tests/test_agent_profiles.py` (if present) / new coverage for `provider`
  field parsing precedence.

## Non-goals

- No second provider implementation (e.g. Anthropic) built in this round.
- No change to LangGraph's streaming call sites (`cli/runner.py::_invoke`,
  `graph/graph.py`) — they keep working unchanged via `config` passthrough.
- No change to `RetryConfig`/`apply_retry` themselves — reused as-is.
- No change to `AgentState`, graph topology, or `AgentProfile`'s other
  loaders.
