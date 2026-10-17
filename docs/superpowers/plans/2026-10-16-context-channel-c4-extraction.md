# Context Channel C4 (extraction) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the background memory extractor (spec 3.8): after every `extract_every_k` turns and before compaction drops a span, an LLM proposes `MemoryDraft`s that go through save validation into the provider, off the turn's critical path, drained at every point a graph loop ends. Shipped dark (`MemoryConfig.extract=False`) on its own branch.

**Architecture:** One new module, `ziro/memory/extract.py`, holds the task registry (strong refs keyed by thread id, the `tools/bg_shell_store` precedent), the extractor (`ExtractFn`, a default JSON-prompt LLM extractor), the save loop and two graph adapters: the async `memory_post` node (replaces `reflect_memory`, wraps C1's reflect node) and an async wrapper around the sync compaction node that hands the dropped span over. `drain_extractions` runs in `TurnRunner.session()` teardown, `WorkerPool._run_one`, the rich REPL and `run_scenarios`.

**Tech Stack:** Python 3.11 asyncio, LangGraph, LangChain messages, pydantic v2 `TypeAdapter`, loguru, pytest (plain `async def test_*` via `tests/conftest.py`), uv, mypy.

**Spec:** `docs/superpowers/specs/2026-10-16-context-channel-design.md`, sections 2.6 (`extractor`, `extract*` fields), 3.3 (`extract_cursor`), 3.5, 3.8, 3.9 (children do not extract), 4.1 (extractor row), 5.1 extractor bullets, 5.2 (C4 stays on its branch until a cost eval), 6 Q1. The review appendices and the design-change appendix override earlier wording.

**Preconditions:** sources Plan A, C1, C2, C3 and sources Plan B are committed on the overnight branch. Paths: `ziro/<x>` = `packages/ziro-core/src/ziro/<x>`, `ziro_cli/<x>` = `packages/ziro-cli/src/ziro_cli/<x>`. Line numbers are as of `dcca679` and drift; locate code by the named symbol. If a C1/C2/C3 name below differs from what landed, use the landed name and record it in the nightly log.

## Consumes from C1/C2 (and C3)

- `ziro.memory.models` (C1): `MemoryConfig.extract: bool = False`, `extract_every_k: int = 3`, `extract_model: ModelRef | None = None`, `max_body_chars`, `max_index_tokens`, `reflect_max_tokens`; `ModelRef(provider: str | None = None, model: str)`.
- `ziro.memory.provider` (C1): `Scope`, `MemoryIndex`, `MemoryDraft`, `MemoryProvider`, `SaveResult`, `render_entry(entry) -> str`.
- `ziro.memory.scopes.resolve_scopes(config, profile, cfg) -> list[Scope]` (C1).
- `ziro.memory.ziro_provider.memory_provider_for(profile, store, *, reflector=None) -> MemoryProvider` (C1, host-aware after C3).
- `ziro.core.aio.call(fn, *args) -> T` (C1).
- `ziro.memory.node.make_reflect_memory_node(provider, cfg, profile)` (async) and `ziro.graph.graph._build_reflect_node(profile, store)` (C1).
- `ziro.graph.state` (C2): `AgentState.extract_cursor: str`; `is_synthetic_human` covers the `ziro_context` tag.
- `ziro.compaction.summarizer._render_transcript(messages) -> str` skips synthetic messages (C2).
- `compaction_node` returns `RemoveMessage`s plus `"context_reset": True` (C2); `graph.py` wires `compaction -> context` (C2).
- `ziro.memory.validation.validate_draft(draft, *, max_body_chars) -> str | None` (C3).
- `ziro.profiles.spec_profile.SpecProfile` exposes `spec` (C2 uses `profile.spec.context`).

## Global Constraints

- No em-dashes in user-facing text (prompts, log lines a user reads, docstrings, schema text).
- Never write stdout or stderr from the graph background thread. Extraction failures go to `logger.warning` only; no task may be left pending at loop close (asyncio would print "Task was destroyed").
- `RunnableConfig` injects only when annotated exactly `RunnableConfig`; `| None` silently disables it. Every node here is `async def node(state: AgentState, config: RunnableConfig)`.
- Provider and model resolve as one pair, never independently: `extract_model` resolves provider and model together; the default is the agent's active pair.
- A subagent evaluates its own permission policy. Children never extract (3.9); the parent's extractor sees the child's returned summary.
- Keep `uv run mypy .` green; no new declared `Any`.
- UI snapshot tests are Linux-only; C4 changes no UI.
- `ziro-core` never imports `ziro_cli`.
- Constants: `extract_every_k` default 3; drain timeout 10 s; per-task timeout `EXTRACT_TIMEOUT_S = 60.0`; `MemoryConfig.extract` stays `False`.
- Never run paid evals unattended.
- Tests: `uv run pytest <paths> -q -p no:cacheprovider`; full suite `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider` (never `-n auto`).
- Commits: one per task, conventional message ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never push, never open a PR, never merge `feat/memory-extraction` into another branch. Tick the task's checkboxes and include this plan file in the commit.

## Decisions made where the spec is open

1. Extracted drafts are saved to the `agent` scope only (the default write scope). `user` stays opt-in (3.7) and `project` stays explicit.
2. "Structured output" is a JSON-array prompt parsed with a pydantic `TypeAdapter` (the reflection precedent, `memory/reflection.py`): `LLMAdapter` has no `with_structured_output`.
3. `extract_model` pair: `ModelRef(provider, model)` uses `provider or provider_of_model(model) or <active provider>` (the runner's explicit-model rule); no `ModelRef` uses the graph's active pair exactly as `_build_compaction_node` resolves it.
4. The turn counter for `extract_every_k` is `reflect_turn_count` as returned by C1's reflect node (one counter, no new state).
5. `extract_cursor` advances when a batch is scheduled, so a poisoned span is never retried.
6. The pre-compaction hook wraps the existing sync `compaction_node` in an async adapter (`asyncio.to_thread`) so it can schedule on the graph loop; the wrapper is only installed when extraction is active, leaving the default graph unchanged.
7. `drain_extractions(thread_id=None)` drains only tasks owned by the running loop; `None` means all of them (loop teardown), a thread id means that job's tasks (worker).
8. Extraction LLM calls are not traced in Langfuse (the turn's span is closed by then); token usage is logged with `logger.info("memory extraction usage: ...")` for the cost eval.

## Review Focus

1. The process exits (TUI quit, `-p` returns, SDK `async with` exits) while an extraction LLM call is in flight: expect it to finish or be cancelled within 10 s and nothing printed. Test: Task 2 `test_drain_cancels_quietly`, Task 6 drain-point tests.
2. The model returns prose, a fenced block, or a JSON object instead of an array: expect the batch dropped, one warning, the cursor advanced. Test: Task 3 `test_llm_extractor_bad_output_raises`, Task 4 `test_poisoned_span_advances_cursor`.
3. The extractor proposes a secret or an over-long body: expect it never reaches the provider. Test: Task 3 `test_invalid_drafts_never_saved`.
4. A queue worker runs two jobs on one loop: draining job A must not wait on job B's extraction. Test: Task 2 `test_drain_by_thread_leaves_other_threads`.
5. A compaction that drops a span containing the FULL context message: the extractor never sees the old summary or memory index. Test: Task 5 `test_pre_compaction_hook_gets_span_without_synthetic`.

---

### Task 1: Create the branch

- [x] **Step 1:** `git branch --show-current` and record the name in `docs/superpowers/plans/2026-10-16-nightly-log.md` as "C4 base branch"; record `git rev-parse HEAD` as "C4 start commit".
- [x] **Step 2:** `git switch -c feat/memory-extraction`. Expected: `Switched to a new branch 'feat/memory-extraction'`. All later tasks commit here.

### Task 2: Extraction task registry

**Files:**
- Create: `packages/ziro-core/src/ziro/memory/extract.py`
- Test: `tests/test_memory_extract_registry.py`

**Interfaces:**
- Produces:
  - `EXTRACT_TIMEOUT_S: float = 60.0`
  - `schedule_extraction(thread_id: str, coro: Coroutine[object, object, object], *, timeout: float = EXTRACT_TIMEOUT_S) -> asyncio.Task[None]`: must be called on a running loop; wraps `coro` in a guard that applies `asyncio.wait_for(coro, timeout)` and turns any `Exception` (including the timeout) into `logger.warning`; re-raises `CancelledError`. The task lives in a module-level `dict[str, set[asyncio.Task[None]]]` and removes itself on completion.
  - `pending_extractions(thread_id: str | None = None) -> int`
  - `async def drain_extractions(thread_id: str | None = None, timeout: float = 10.0) -> None`: considers only not-done tasks whose `get_loop()` is the running loop (and of `thread_id` when given); `asyncio.wait(..., timeout=timeout)`; cancels the rest and gathers them with `return_exceptions=True`. Never raises.

- [x] **Step 1: Write the failing tests**

```python
async def test_schedule_returns_immediately_and_drain_awaits():
    done = asyncio.Event()
    async def job(): await asyncio.sleep(0.05); done.set()
    schedule_extraction("t1", job())
    assert pending_extractions("t1") == 1 and not done.is_set()
    await drain_extractions()
    assert done.is_set() and pending_extractions() == 0

async def test_drain_cancels_quietly():
    schedule_extraction("t1", asyncio.sleep(30))
    await drain_extractions(timeout=0.05)
    assert pending_extractions() == 0

async def test_failure_and_timeout_only_warn(caplog_loguru):   # loguru sink fixture; see note
    async def boom(): raise ValueError("x")
    schedule_extraction("t1", boom()); schedule_extraction("t1", asyncio.sleep(5), timeout=0.01)
    await drain_extractions()
    assert pending_extractions() == 0 and len(caplog_loguru) == 2

async def test_drain_by_thread_leaves_other_threads():
    schedule_extraction("a", asyncio.sleep(0.01)); schedule_extraction("b", asyncio.sleep(30))
    await drain_extractions("a", timeout=1)
    assert pending_extractions("a") == 0 and pending_extractions("b") == 1
    await drain_extractions(timeout=0.01)

def test_no_task_destroyed_message(capfd):
    async def main():
        schedule_extraction("t", asyncio.sleep(30)); await drain_extractions(timeout=0.05)
    asyncio.run(main())
    assert capfd.readouterr().err == ""
```

Note: `caplog_loguru` is a local fixture adding a loguru sink (`logger.add(list.append, level="WARNING")`, removed after the test); define it in this test file.

- [x] **Step 2: Run** `uv run pytest tests/test_memory_extract_registry.py -q -p no:cacheprovider`. Expected: FAIL (`ModuleNotFoundError: No module named 'ziro.memory.extract'`).
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** the same command. Expected: PASS.
- [x] **Step 5: Commit** `feat(memory): extraction task registry with drain` (trailer).

### Task 3: The extractor and the save loop

**Files:**
- Modify: `packages/ziro-core/src/ziro/memory/extract.py`
- Test: `tests/test_memory_extractor.py`

**Interfaces:**
- Consumes: `validate_draft` (C3), `render_entry`, `call`, `_render_transcript` (C2), `ziro.memory.reflection._strip_fence`, `ziro.graph.state.is_synthetic_human`, `extract_text`.
- Produces:
  - `ExtractFn = Callable[[list[BaseMessage], MemoryIndex], Awaitable[list[MemoryDraft]] | list[MemoryDraft]]`
  - `unseen_messages(messages: Sequence[BaseMessage], cursor: str | None) -> list[BaseMessage]`: non-synthetic messages after the one whose `id == cursor`; all non-synthetic messages when `cursor` is falsy or not found (compacted away).
  - `EXTRACT_PROMPT: str` (exact copy below) with `{index}` and `{transcript}` placeholders.
  - `make_llm_extractor(llm: LLMAdapter) -> ExtractFn`: `await llm.ainvoke(EXTRACT_PROMPT.format(index=..., transcript=_render_transcript(messages)))`; logs `logger.info("memory extraction usage: {}", resp.usage_metadata)` when present; parses `json.loads(_strip_fence(extract_text(resp.content)))` with `TypeAdapter(list[_DraftIn])` (`_DraftIn`: pydantic model with `title: str`, `description: str`, `body: str`, `type: str | None = None`); returns `list[MemoryDraft]`. Any parse or validation failure raises `ValueError`.
  - `async def extract_and_save(extractor: ExtractFn, provider: MemoryProvider, scopes: list[Scope], messages: list[BaseMessage], cfg: MemoryConfig) -> int`: drops synthetic messages; returns 0 when none are left; `index = await call(provider.index, scopes, cfg.max_index_tokens)`; `drafts = await call(extractor, msgs, index)` (must be a `list` of `MemoryDraft`, else a failure); for each draft with `validate_draft(draft, max_body_chars=cfg.max_body_chars) is None`, `await call(functools.partial(provider.save, origin="extractor"), agent_scope, draft)` where `agent_scope` is the scope of kind `agent`; returns the number of `Accepted`/`Merged` results. Every exception is caught: `logger.warning("memory extraction dropped: {}", exc)` and return 0.

`EXTRACT_PROMPT`:

```text
You maintain long-term memory for an assistant. Read the conversation below and propose durable facts worth remembering in future sessions.

Rules:
- Keep only durable facts: user preferences, project conventions, constraints, decisions.
- Never include secrets, credentials, tokens or personal identifiers.
- Never include temporary task state (what is being done right now, todo items, partial results).
- Skip anything already in the saved memory index below.
- Each fact: title (at most 80 characters), description (one line, at most 200 characters), body (the fact itself), type (one of convention, constraint, goal, reference, preference).

Saved memory index:
{index}

Conversation:
{transcript}

Reply with only a JSON array of objects with keys "title", "description", "body", "type". Reply with [] when nothing qualifies.
```

- [x] **Step 1: Write the failing tests** (fake LLM with `async def ainvoke`; recording fake provider)

- `test_unseen_after_cursor_skips_synthetic`: messages `h1, a1, ctx(synthetic), h2, a2`, cursor `a1` gives `[h2, a2]`.
- `test_compacted_away_cursor_means_all_unseen`: cursor `"gone"` gives every non-synthetic message.
- `test_llm_extractor_parses_fenced_array`: reply ```` ```json\n[{"title":"uses uv","description":"pkg manager","body":"Project uses uv.","type":"convention"}]\n``` ```` gives one `MemoryDraft(title="uses uv", ...)`; the prompt sent contains the rendered index line and `Reply with only a JSON array`.
- `test_llm_extractor_bad_output_raises`: replies `"sure!"` and `{"title": "x"}` each raise `ValueError`.
- `test_invalid_drafts_never_saved`: extractor returns a valid draft, a draft with body `AKIAIOSFODNN7EXAMPLE`, and one with `title="x"*81`; provider `save` called once, with `origin="extractor"` and a scope of kind `agent`; return value 1.
- `test_extractor_failure_returns_zero`: extractor raises; returns 0; one warning; provider `save` not called.
- `test_sync_host_extractor_supported`: a plain `def` extractor works through `call`.
- `test_provider_rejecting_extractor_origin`: provider returns `Rejected("no")` for `origin="extractor"`; returns 0, no exception.

- [x] **Step 2: Run** `uv run pytest tests/test_memory_extractor.py -q -p no:cacheprovider`. Expected: FAIL (`ImportError`).
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** the same command. Expected: PASS.
- [x] **Step 5: Commit** `feat(memory): LLM extractor and validated save loop` (trailer).

### Task 4: The `memory_post` node

**Files:**
- Modify: `packages/ziro-core/src/ziro/memory/extract.py`
- Test: `tests/test_memory_post.py`

**Interfaces:**
- Consumes: Tasks 2 and 3; `resolve_scopes`.
- Produces: `make_memory_post_node(reflect: Callable[[AgentState, RunnableConfig], Awaitable[dict[str, object]]], *, provider: MemoryProvider, cfg: MemoryConfig, profile: ProfileLike, extractor: ExtractFn | None) -> Callable[[AgentState, RunnableConfig], Awaitable[dict[str, object]]]`. Behaviour: `out = dict(await reflect(state, config))`; return `out` unchanged when `extractor is None`, `not cfg.extract`, or `configurable.get("subagent_depth")` is truthy; `count = out.get("reflect_turn_count")` (else `(state.get("reflect_turn_count") or 0) + 1`); return `out` unless `count % cfg.extract_every_k == 0`; `span = unseen_messages(state["messages"], state.get("extract_cursor"))`; when `span` is non-empty, `schedule_extraction(thread_id, extract_and_save(extractor, provider, resolve_scopes(config, profile, cfg), span, cfg))` and set `out["extract_cursor"] = str(state["messages"][-1].id)`. Returns at once.

- [ ] **Step 1: Write the failing tests** (`reflect` stub returning `{"reflect_turn_count": state.get("reflect_turn_count", 0) + 1}`; config `{"configurable": {"thread_id": "t", "user_id": "u", "agent_id": "a"}}`)

- `test_node_returns_before_extraction_finishes`: extractor awaits an `asyncio.Event`; `MemoryConfig(extract=True, extract_every_k=1)`; the node's result has `extract_cursor == <last id>` while `pending_extractions("t") == 1`; set the event, `await drain_extractions()`, provider `save` was called.
- `test_extraction_every_k_turns`: `extract_every_k=3`; turn counts 1 and 2 schedule nothing and return no `extract_cursor`; count 3 schedules.
- `test_poisoned_span_advances_cursor`: extractor raises; result still carries the new `extract_cursor`; after drain, `pending_extractions() == 0`.
- `test_extract_off_by_default`: `MemoryConfig()` never schedules.
- `test_child_does_not_extract`: `subagent_depth=1` never schedules.

- [ ] **Step 2: Run** `uv run pytest tests/test_memory_post.py -q -p no:cacheprovider`. Expected: FAIL (`ImportError`).
- [ ] **Step 3: Implement** the interface above.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `feat(memory): memory_post node schedules extraction` (trailer).

### Task 5: Graph wiring, pre-compaction hook, `create_agent(extractor=)`

**Files:**
- Modify: `packages/ziro-core/src/ziro/memory/extract.py` (`wrap_compaction`)
- Modify: `ziro/graph/graph.py` (`build_graph`: replace the `reflect_memory` node and `reply_end`; new `_build_memory_post_node`; wrap `compaction_node`)
- Modify: `ziro/spec.py` (`AgentSpec.extractor`), `ziro/agent.py` (`create_agent` signature, `field_kwargs`, `AgentSpec(...)` call, docstring)
- Modify: `tests/test_memory_reflection.py` (any graph-level reference to the node name `reflect_memory`)
- Test: `tests/test_memory_extract_graph.py`

**Interfaces:**
- Produces:
  - `wrap_compaction(node: Callable[[AgentState, RunnableConfig], dict[str, object]], on_drop: Callable[[list[BaseMessage], RunnableConfig], None]) -> Callable[[AgentState, RunnableConfig], Awaitable[dict[str, object]]]`: `out = await asyncio.to_thread(node, state, config)`; the ids of `RemoveMessage`s in `out["messages"]` select the dropped messages from `state["messages"]`; synthetic ones are filtered out; when any remain, `on_drop(dropped, config)`; returns `out`. Copies `node.needs_compaction` onto the wrapper.
  - `make_drop_handler(*, extractor: ExtractFn, provider: MemoryProvider, cfg: MemoryConfig, profile: ProfileLike) -> Callable[[list[BaseMessage], RunnableConfig], None]`: no-op for children; else `schedule_extraction(thread_id, extract_and_save(extractor, provider, resolve_scopes(config, profile, cfg), dropped, cfg))`.
  - `graph.py`: `_build_memory_post_node(profile, store, *, model: str | None, provider: str | None) -> tuple[Callable[[AgentState, RunnableConfig], Awaitable[dict[str, object]]] | None, ExtractFn | None]`: `reflect = _build_reflect_node(profile, store)`; `(None, None)` when `reflect is None`; `extractor = None` unless `cfg.extract`, then `profile.spec.extractor` for a `SpecProfile` that set one, else `make_llm_extractor(_extraction_llm(profile, cfg, model, provider))`; node = `make_memory_post_node(reflect, provider=memory_provider_for(profile, store), cfg=cfg, profile=profile, extractor=extractor)`. The graph node is named `"memory_post"` (replaces `"reflect_memory"` in `reply_end`, the node registration and the `output_guard` edge). When the extractor is not `None` and `compaction_node` is not `None`, register `wrap_compaction(compaction_node, make_drop_handler(...))` as `"compaction"` instead of the bare node.
  - `_extraction_llm(profile, cfg: MemoryConfig, model: str | None, provider: str | None) -> LLMAdapter`: pair per decision 3 (no `ModelRef`: `prov = provider or profile.provider`, `model = model or profile.model or get_default_model(prov)`, as `_build_compaction_node`); `build_adapter(prov, model=resolve_model_token(model, prov or get_default_provider()), max_tokens=cfg.reflect_max_tokens, temperature=0.0, retry_cfg=profile.load_retry_config())`.
  - `AgentSpec.extractor: "ExtractFn | None" = None`; `create_agent(..., extractor: "ExtractFn | None" = None)` (added to `field_kwargs` and passed into `AgentSpec`). Docstring: the extractor runs only when `MemoryConfig.extract` is true.

- [ ] **Step 1: Write the failing tests**

- `test_graph_has_memory_post_not_reflect_memory`: `build_graph` (pattern: `tests/test_runner_injection.py` objects, `SpecProfile(AgentSpec(memory=MemoryConfig()))`) gives a compiled graph whose `get_graph().nodes` contains `"memory_post"` and not `"reflect_memory"`; `"compaction"` is the bare node (no wrapper attribute) when `extract` is false.
- `test_host_extractor_runs_after_turn`: monkeypatch `ziro.runtime.runner.get_store` to a `contextlib.contextmanager` yielding one `InMemoryStore`; `create_agent(llm=<fake>, memory=MemoryConfig(extract=True, extract_every_k=1), extractor=<recording async fn returning one draft>, checkpointer=MemorySaver())`; one `achat` turn inside `async with`; after the context exits (drain), the recording extractor was called once with the turn's human and AI messages, and `memory_provider_for(...)` index for the agent scope contains the draft's title.
- `test_pre_compaction_hook_gets_span_without_synthetic`: reuse the firing compaction fixture of `tests/test_compaction.py`, put a `HumanMessage(content="<ziro-context>...", additional_kwargs={"ziro_context": "full"})` inside the dropped span; `await wrap_compaction(node, recorder)(state, config)`; `recorder` got exactly the dropped non-synthetic messages; the returned dict equals the bare node's output (including `context_reset`).
- `test_extract_model_pair_resolution` (monkeypatch `ziro.graph.graph.build_adapter` or the name `_extraction_llm` uses, recording `(provider, model)`): no `ModelRef` with active pair `("anthropic", "claude-x")` gives `("anthropic", "claude-x")`; `ModelRef(model="openai/gpt-4o-mini")` gives `("openrouter", "openai/gpt-4o-mini")`; `ModelRef(provider="openai", model="gpt-4o-mini")` gives `("openai", "gpt-4o-mini")`.

- [ ] **Step 2: Run** `uv run pytest tests/test_memory_extract_graph.py -q -p no:cacheprovider`. Expected: FAIL.
- [ ] **Step 3: Implement** the interfaces above.
- [ ] **Step 4: Run** `uv run pytest tests/test_memory_extract_graph.py tests/test_memory_reflection.py tests/test_compaction.py tests/test_hooks_precompact.py tests/test_context_graph.py tests/test_create_agent.py tests/test_embeddable_sources_golden.py -q -p no:cacheprovider`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(memory): memory_post and pre-compaction extraction wiring` (trailer).

### Task 6: Drain points

Verified in code at `dcca679`: `print_once` (`ziro/runtime/runner.py`, `async with runner.session()`), `chat_once` (`ziro_cli/cli/chat_once.py` `run` delegates to `print_once`), the TUI (`ziro_cli/main.py`, `async with runner.session()` inside `_hold`, before `graph_loop.close()`) and `Agent._aclose` (`ziro/agent.py`, closes the `AsyncExitStack` holding `runner.session()`) all end inside `TurnRunner.session()`, so one drain in its teardown covers them. `WorkerPool._run_one` builds its graph without `TurnRunner`. Two loop ends the spec does not list also need a drain: the rich REPL `chat()` and `run_scenarios.run()`.

**Files:**
- Modify: `ziro/runtime/runner.py` (`TurnRunner.session`: first statement of the `finally:` block, `await drain_extractions()`, before `_fire_session_end()`)
- Modify: `ziro/queue/worker.py` (`WorkerPool._run_one`: first statement of the `finally:` block, `await drain_extractions(job.thread_id)`)
- Modify: `ziro_cli/main.py` (`chat`: in the outer `finally:` that sets `stop` and cancels `producer`, `await drain_extractions()` before `print("\nGoodbye.")`)
- Modify: `ziro_cli/cli/run_scenarios.py` (`run`: after the scenario loop, still inside `with get_store()`, `await drain_extractions()`)
- Test: `tests/test_memory_extract_drain.py`

**Interfaces:**
- Consumes: `drain_extractions`, `schedule_extraction`, `pending_extractions` (Task 2).

- [ ] **Step 1: Write the failing tests** (each schedules `schedule_extraction(<thread>, slow())`, where `slow` sleeps 0.2 s then sets a flag, inside the run, and asserts `pending_extractions() == 0` and the flag set after the run ends)

- `test_session_teardown_drains`: `tests/test_runner_injection.py` objects; schedule inside `async with runner.session():`.
- `test_print_once_drains`: monkeypatch `ziro.runtime.runner.TurnRunner` with a subclass that injects `profile`/`llm`/`store`/`checkpointer` (the `test_runner_injection` objects) and whose `run_turn` schedules before delegating to `super().run_turn`; `await print_once(user_id="u", message="hi", thread_id=None, agent=None, attach=None)`.
- `test_chat_once_runs_through_print_once`: monkeypatch `ziro.runtime.runner.print_once` with a spy; `await chat_once.run("u", "hi", None)` calls it once (so the session drain covers `chat_once`).
- `test_agent_aclose_drains`: `create_agent(llm=<fake>, memory=InMemoryStore(), checkpointer=MemorySaver())`; schedule inside `async with agent:`.
- `test_worker_run_one_drains_its_job`: pattern of `tests/test_queue.py::test_worker_pool_build_lock_serializes_the_window` (monkeypatched `build_graph` returning a fake graph); the fake graph's `ainvoke` schedules for `job.thread_id`; after `await pool._run_one(job)`, `pending_extractions(job.thread_id) == 0`.

- [ ] **Step 2: Run** `uv run pytest tests/test_memory_extract_drain.py -q -p no:cacheprovider`. Expected: FAIL (pending count 1 or flag unset).
- [ ] **Step 3: Implement** the four drain calls listed under Files.
- [ ] **Step 4: Run** `uv run pytest tests/test_memory_extract_drain.py tests/test_runner_injection.py tests/test_queue.py tests/test_create_agent.py -q -p no:cacheprovider`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(memory): drain extraction tasks wherever a graph loop ends` (trailer).

### Task 7: Final gates and the cost-eval follow-up

**Files:** `docs/superpowers/plans/2026-10-16-nightly-log.md` (append, on both branches as below).

- [ ] **Step 1:** `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider`. Expected: no failures beyond `.nightly/baseline-failures.txt`.
- [ ] **Step 2:** `uv run mypy .`. Expected: `Success: no issues found`. `git diff <C4 start commit> -- packages | grep -n "^+.*\bAny\b"` shows no new declared `Any`.
- [ ] **Step 3:** `uv run ziro schema --check` (exit 0: C4 adds no config field; C1 added `extract*`) and `uv run pytest tests/test_config_schemas.py tests/test_config_doctor.py -q -p no:cacheprovider` (PASS). `uv run ziro config doctor --json > /dev/null; echo $?` prints the "C1 start doctor code" recorded in the nightly log; the effects table is unchanged (the memory section already fails as a whole on a bad value).
- [ ] **Step 4:** `uv run python -c "from ziro.memory.models import MemoryConfig; assert MemoryConfig().extract is False"` exits 0. `git diff <C4 start commit> | grep -n "^+.*—"` prints nothing.
- [ ] **Step 5:** Append to the nightly log on `feat/memory-extraction` the C4 entry (tasks, commits, the decisions list above, gate results) and this section, then commit `docs(nightly): C4 extraction log and cost-eval follow-up` (trailer):

```markdown
### Manual follow-up: extraction cost eval (spec 5.2, 6 Q1). Do not run unattended.

Branch `feat/memory-extraction` (not merged) ships the extractor with `MemoryConfig.extract=False`.
1. On that branch, add to `<project>/.ziro/agents/default/settings.yaml`: `memory: {extract: true}` (keeps `extract_every_k: 3` and the agent's own model pair).
2. Run the TUI eval tier twice on the same dataset, extraction off then on: `./scripts/eval-smoke.ps1 tui`.
3. Cost: sum the `memory extraction usage:` lines in `<workspace data dir>/logs/tui.log` (input and output tokens per call) and compare with the turn tokens Langfuse reports for the same sessions. Quality: the eval scores must not drop.
4. If the cost is acceptable, flip `MemoryConfig.extract` to `True`, run `ziro schema --write`, and open the PR from `feat/memory-extraction`. Otherwise try `extract_every_k` 5 or a cheaper `extract_model`, and repeat.
```

- [ ] **Step 6:** `git switch <C4 base branch>`, append a pointer to the nightly log there ("C4 extraction is complete on `feat/memory-extraction` (all boxes ticked there), unmerged, extract off; see that branch's nightly log for the cost-eval follow-up. The copy of the C4 plan on this branch stays unticked by design; a restart resumes on `feat/memory-extraction` per the runbook."), commit `docs(nightly): point at the unmerged C4 branch` (trailer). Do not merge, rebase or cherry-pick `feat/memory-extraction`. The run ends here, on the base branch.
