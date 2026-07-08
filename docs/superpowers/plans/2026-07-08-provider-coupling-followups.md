# Provider Coupling — Deferred Follow-ups Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Close the deferred follow-ups from the coupling work: make compaction budget + the context meter provider-aware, bring the rich-REPL `ChatSession` to coupling parity, land the prior plan's remaining console-wizard + `.env.example`/docs tasks, and add the `/settings` closure regression test.

**Architecture:** All the window-math functions in `ziro/compaction/window.py` already take a trailing `provider`; the bug is that `build_graph`/`ContextMeter` pass the STATIC `profile.model`/`profile.provider` instead of the active pair. Thread the active `(model, provider)` through. `ChatSession` mirrors `TurnRunner`'s coupling (its `/agent` path already benefits from Task 1's `get_agent_llm` fix; only `/model` + display + persistence need work). Console wizard + `.env.example` follow the shipped `PROVIDER_ENV`/`get_default_provider` layer.

**Tech Stack:** Python 3.12, Textual, `pytest`, `uv`, `mypy`.

## Global Constraints

- Engine source under `packages/ziro-core/src/ziro/`; frontends under `app/`; tests under `tests/`. New engine code imports `ziro.*`.
- Reuse the shared coupling primitives from the landed work — do NOT re-derive: `capabilities.provider_of_model`, `config.compatible_model`, `config.get_default_provider`/`get_default_model`, `threads_index.set_thread_llm`/`thread_llm`. `TurnRunner._resolve_provider_model` is the reference resolution.
- `build_graph`'s new `model`/`provider` params are trailing + optional; `None` MUST reproduce today's behavior (`profile.model or get_default_model()` + `profile.provider`) so every existing caller/test is unchanged.
- `app/tui/*` and `app/onboarding/*` stay torch-free at import; `app/onboarding/*` stays config-free (no module-scope `ziro.core.config`).
- Test runner: `OPENROUTER_API_KEY=sk-test uv run pytest <path> -v`. Type check: `cd packages/ziro-core && uv run mypy <paths>` — no NEW errors. `.vscode/launch.json` may be touched by `test_launch_sync` (known flake) — revert, don't commit. Leave the pre-existing unstaged `.gitignore` (`+data/*`) alone.
- Commit after each task; current branch.

---

### Task 1: `build_graph` sizes the window off the active (model, provider)

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/graph.py`, `packages/ziro-core/src/ziro/runtime/runner.py`
- Test: `tests/test_compaction_provider_window.py` (create)

**Interfaces:**
- Produces: `build_graph(llm, store, checkpointer, registry=None, profile=None, model=None, provider=None)`; `_build_compaction_node(profile, store, core_tools, meta_tools, registry, model=None, provider=None)`.
- Consumes: `runner._wire_graph` passes `model=self.active_model, provider=self.active_provider`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_compaction_provider_window.py`:

```python
"""build_graph sizes the compaction window off the ACTIVE model/provider, not the pin."""

from __future__ import annotations


def test_build_graph_threads_active_provider_to_window(monkeypatch):
    import ziro.graph.graph as g

    seen = {}

    def _fake_resolve_window(model, cfg, provider=None):
        seen["model"] = model
        seen["provider"] = provider
        return 200_000

    monkeypatch.setattr("ziro.compaction.window.resolve_context_window", _fake_resolve_window)

    from ziro.core.agent_profiles import get_agent_profile
    profile = get_agent_profile("default")  # pins minimax/minimax-m3 (openrouter), no provider

    # Build with an ACTIVE anthropic pair overriding the pin.
    from ziro.memory.store import get_store
    with get_store() as store:
        import ziro.memory.checkpointer as cp  # noqa: F401
        # a minimal build: registry auto-built, no MCP. Only the window-sizing path matters.
        try:
            g.build_graph(object(), store, None, profile=profile,
                          model="claude-sonnet-5", provider="anthropic")
        except Exception:
            pass  # a bare object() llm may fail later wiring; we only assert the window call
    assert seen.get("model") == "claude-sonnet-5"
    assert seen.get("provider") == "anthropic"
```

(If the bare-`object()` llm makes `build_graph` raise before the window call, restructure to call `g._build_compaction_node(profile, store, [], [], registry, model="claude-sonnet-5", provider="anthropic")` directly instead — the point is asserting the window call receives the active pair.)

- [ ] **Step 2: Run to verify it fails**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_compaction_provider_window.py -v`
Expected: FAIL (`build_graph` got no `model`/`provider` kwarg → `TypeError`, or `seen` shows the pinned `minimax` model).

- [ ] **Step 3: Implement**

(a) In `graph.py`, add `model=None, provider=None` to `build_graph`'s signature. In the tool-cap block (currently `_model = profile.model or get_default_model()` / `_window = resolve_context_window(_model, _compaction_cfg, profile.provider)`), replace with:

```python
        _prov = provider or profile.provider
        _model = model or profile.model or get_default_model(_prov)
        _window = resolve_context_window(_model, _compaction_cfg, _prov)
        _tool_cap = resolve_tool_message_cap(_window, _compaction_cfg, _model, _prov)
```

(b) Thread `model`/`provider` into the `_build_compaction_node(...)` call in `build_graph` (find the call site — it passes `profile, store, ...`), and add `model=None, provider=None` params to `_build_compaction_node`. Inside it, replace `model = profile.model or get_default_model()` / `window = resolve_context_window(model, cfg, profile.provider)` with:

```python
    _prov = provider or profile.provider
    model = model or profile.model or get_default_model(_prov)
    window = resolve_context_window(model, cfg, _prov)
```
and update the summarizer's `get_summary_llm(..., provider=_prov)` (was `profile.provider`).

(c) In `runner.py::_wire_graph`, pass the active pair:

```python
        self.graph = build_graph(
            llm, self._store, self._checkpointer,
            registry=self._registry, profile=self.profile,
            model=self.active_model, provider=self.active_provider,
        )
```

- [ ] **Step 4: Run to verify it passes**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_compaction_provider_window.py -v`
Expected: PASS. Then no-regression: `OPENROUTER_API_KEY=sk-test uv run pytest tests/ -k "compaction or graph or runner" -q`.

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/graph/graph.py packages/ziro-core/src/ziro/runtime/runner.py tests/test_compaction_provider_window.py
git commit -m "fix(compaction): size the window off the active (model, provider), not the agent pin"
```

---

### Task 2: `ContextMeter` uses the active provider

**Files:**
- Modify: `app/tui/widgets.py`, `app/tui/app.py`
- Test: `tests/test_tui.py` (extend) or a focused unit test

**Interfaces:**
- Produces: `ContextMeter.configure(model=None, cfg=None, provider=None)`; `resolve_budget_gauge(used, model, cfg, provider)` call threads `self._provider`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_tui.py`:

```python
def test_context_meter_passes_active_provider(monkeypatch):
    from app.tui.widgets import ContextMeter

    seen = {}

    def _fake_gauge(used, model, cfg, provider=None):
        seen["provider"] = provider
        from ziro.compaction.window import BudgetGauge
        return BudgetGauge(used=used, usable=100, trigger=80, window=200)

    monkeypatch.setattr("ziro.compaction.window.resolve_budget_gauge", _fake_gauge)

    from ziro.compaction.models import CompactionConfig
    m = ContextMeter()
    m.configure(model="claude-sonnet-5", cfg=CompactionConfig(), provider="anthropic")
    # exercise the compute path without a full app: call the internal recompute directly
    m._provider  # attribute exists
    # simulate update_usage's gauge call
    from ziro.compaction.window import resolve_budget_gauge
    resolve_budget_gauge(10, m._model, m._cfg, m._provider)
    assert seen["provider"] == "anthropic"
```

- [ ] **Step 2: Run to verify it fails**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_tui.py::test_context_meter_passes_active_provider -v`
Expected: FAIL (`configure()` takes no `provider`; `_provider` missing).

- [ ] **Step 3: Implement**

(a) In `app/tui/widgets.py::ContextMeter`: add `self._provider: str | None = None` in `__init__` (next to `self._model`); add a `provider=None` param to `configure` and store it (`self._provider = provider`); change the gauge call to `resolve_budget_gauge(used_tokens, self._model, self._cfg, self._provider)`.

(b) In `app/tui/app.py` (the meter configure call, ~line 574-575): pass the provider:

```python
                self.query_one(ContextMeter).configure(
                    model=self.runner.active_model, cfg=cfg_loader(),
                    provider=self.runner.active_provider)
```

- [ ] **Step 4: Run to verify it passes**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_tui.py -k context_meter -q`
Expected: PASS. Then `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_tui.py -q`.

- [ ] **Step 5: Commit**

```bash
git add app/tui/widgets.py app/tui/app.py tests/test_tui.py
git commit -m "fix(tui): context meter sizes off the active provider's window"
```

---

### Task 3: `ChatSession` (rich-REPL) provider parity

**Files:**
- Modify: `app/commands/session.py`
- Test: `tests/test_session_coupling.py` (create)

**Interfaces:**
- Produces: `ChatSession.active_provider`; `rebuild_for_model` threads the model's provider; `rebuild_for_agent`/`rebuild_for_effort` resolve `active_provider`+`active_model` via `compatible_model`; passes `model=/provider=` to `build_graph`; persists to / restores from `threads_index`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_session_coupling.py`:

```python
"""ChatSession provider parity: /model threads its provider; /agent resolves the pair."""

from __future__ import annotations


def test_rebuild_for_model_threads_provider(monkeypatch):
    import app.commands.session as s

    captured = {}
    def _fake_get_llm(model, **kw):
        captured["model"] = model
        captured["provider"] = kw.get("provider")
        return object()
    monkeypatch.setattr("ziro.core.config.get_llm", _fake_get_llm)
    # stub the graph rebuild machinery the method calls after building the llm
    monkeypatch.setattr(s, "build_graph", lambda *a, **k: object())
    monkeypatch.setattr("ziro.tools.bootstrap.register_subagent_tools", lambda *a, **k: None)
    monkeypatch.setattr("ziro.state.threads_index.set_thread_llm", lambda *a, **k: None)

    sess = s.ChatSession.__new__(s.ChatSession)  # bypass full __init__
    # minimal attrs the method touches:
    sess.profile = _FakeProfile()
    sess.reasoning_effort = None
    sess.tool_registry = object()
    sess.store = sess.checkpointer = None
    sess.thread_id = "u_default_aa11"
    sess.active_provider = None
    sess._make_config = lambda: {}

    import asyncio
    asyncio.run(sess.rebuild_for_model("claude-opus-4-8"))
    assert captured["provider"] == "anthropic"   # inferred from the model id + threaded
    assert sess.active_model == "claude-opus-4-8"
    assert sess.active_provider == "anthropic"


class _FakeProfile:
    provider = None
    model = "minimax/minimax-m3"
    def load_compaction_config(self):
        from ziro.compaction.models import CompactionConfig
        return CompactionConfig()
    def load_retry_config(self):
        from ziro.core.retry import RetryConfig
        return RetryConfig(enabled=False)
    def load_tool_policy(self):
        return {"core_tools": []}
```

- [ ] **Step 2: Run to verify it fails**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_session_coupling.py -v`
Expected: FAIL (`get_llm` called with `provider=None`; `active_provider` unset).

- [ ] **Step 3: Implement**

In `app/commands/session.py`:

(a) Add `active_provider: str | None = None` next to `active_model` (line ~75).

(b) `rebuild_for_model(model)` — infer + thread the provider, persist, and pass it to `get_llm`:

```python
        from ziro.core.config import get_llm
        from ziro.llm.capabilities import provider_of_model
        ...
        provider = provider_of_model(model) or self.active_provider \
            or (self.profile.provider) or _default_provider()
        max_out = resolve_output_budget(model, cfg, provider)
        self.llm = get_llm(model, max_tokens=max_out,
                           reasoning_effort=self.reasoning_effort, provider=provider,
                           retry_cfg=self.profile.load_retry_config())
        self.active_model = model
        self.active_provider = provider
        from ziro.state.threads_index import set_thread_llm
        set_thread_llm(self.thread_id, provider, model)
```
(Add `from ziro.core.config import get_default_provider as _default_provider` locally, or import inline.) Then pass `model=self.active_model, provider=self.active_provider` to the `build_graph(...)` call in this method.

(c) `rebuild_for_agent` — after `self.profile = profile`, resolve the pair to match `get_agent_llm` and pass it to `build_graph`:

```python
        from ziro.core.config import compatible_model, get_default_provider
        self.active_provider = profile.provider or get_default_provider()
        self.active_model = compatible_model(profile.model, self.active_provider)
```
(replace the old `self.active_model = profile.model or get_default_model()`), and pass `model=self.active_model, provider=self.active_provider` to its `build_graph(...)` call.

(d) `rebuild_for_effort` — pass `model=self.active_model, provider=self.active_provider` to its `build_graph(...)` call (it already re-binds via `get_agent_llm`/`get_llm`; ensure the provider is threaded the same way — if it calls `get_llm(model, ...)`, add `provider=self.active_provider`).

(e) `switch_thread(thread_id)` — restore the stored pair (mirror `TurnRunner.switch_thread`, but ChatSession's switch_thread is sync + light): after setting `self.thread_id`, `self.active_provider, restored_model = thread_llm(thread_id)` and if a stored model exists set `self.active_model = restored_model`; leave the graph rebuild to the caller's existing flow (note in the report whether a rebuild is needed here).

- [ ] **Step 4: Run to verify it passes**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_session_coupling.py -v`
Expected: PASS. Then `OPENROUTER_API_KEY=sk-test uv run pytest tests/ -k "session or commands" -q` — update any test asserting the old `rebuild_for_model`/`rebuild_for_agent` contract (active_model set without provider).

- [ ] **Step 5: Commit**

```bash
git add app/commands/session.py tests/test_session_coupling.py
git commit -m "feat(repl): ChatSession provider parity — /model threads its provider, /agent resolves the pair"
```

---

### Task 4: Console-wizard provider parity (prior plan Task 9)

**Files:**
- Modify: `app/onboarding/prompts.py`
- Test: `tests/test_onboarding_prompts.py` (create/extend)

This is the prior plan's Task 9 verbatim — rewrite `_wizard_console` to prompt provider → key → model, provider-aware, using `check_provider_key` + `PROVIDER_ENV` + `get_default_provider` + a `_load_console_models(provider)` helper. Follow the exact code in `docs/superpowers/plans/2026-07-08-multi-provider-selection-anthropic.md` Task 9, Step 3.

- [ ] **Step 1: Write the failing test** — the prior plan's Task 9 Step 1 test (`test_wizard_console_persists_provider_key_model`), asserting `ZIRO_LLM_PROVIDER`/`ANTHROPIC_API_KEY`/`ANTHROPIC_MODEL` are persisted.
- [ ] **Step 2: Run to verify it fails** (no provider prompt; `ZIRO_LLM_PROVIDER` not persisted).
- [ ] **Step 3: Implement** — apply the prior plan's Task 9 Step 3 code (change import `check_openrouter_key` → `check_provider_key`, add `_load_console_models`, rewrite `_wizard_console`). Keep `app/onboarding/*` config-free (function-local `ziro.core.config`/`ziro.state.env_store` imports) and torch-free.
- [ ] **Step 4: Run to verify it passes.**
- [ ] **Step 5: Commit** — `feat(onboarding): console wizard provider parity — provider prompt + provider-aware key/model`.

---

### Task 5: `.env.example` + CLAUDE.md global-default-provider (prior plan Task 10)

**Files:**
- Modify: `.env.example`, `CLAUDE.md`

- [ ] **Step 1: Rewrite `.env.example`** — apply the prior plan's Task 10 Step 1 `.env.example` (the `ZIRO_*` / OpenRouter / Anthropic / Langfuse / Postgres sections). It replaces the current OpenRouter-only file.

- [ ] **Step 2: Add the global-default-provider bullet to CLAUDE.md** — in "### LLM Adapter & Provider Registry", add a bullet documenting `ZIRO_LLM_PROVIDER` (default `openrouter`), `config.get_default_provider()`/`get_default_model(provider)`/`provider_api_key(provider)`, the `env_store.PROVIDER_ENV` per-provider key/model mapping, and the `ZIRO_*` cross-provider knobs (`ZIRO_REASONING_EFFORT`/`ZIRO_MAX_RETRIES`/`ZIRO_RETRY_BASE_DELAY`, each with an `OPENROUTER_*` back-compat fallback). Do NOT re-add the "anthropic is live" text (already documented in the coupling commits) — this bullet is only the global-default-provider + env layer.

- [ ] **Step 3: Verify** — `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_config.py tests/test_env_store_providers.py -q` still green; visually confirm `.env.example` has the three sections and CLAUDE.md has no remaining contradiction.

- [ ] **Step 4: Commit** — `docs: .env.example provider sections + CLAUDE.md global default provider`.

---

### Task 6: `/settings` provider/model closure regression test

**Files:**
- Modify: `tests/test_tui.py`

Lock in the direct 404 fix: a test that driving `SettingsScreen.dismiss("provider")` calls `runner.switch_provider(prov, model)` with a provider-compatible model, and `dismiss("model")` calls `runner.switch_model` even when the agent pins a model.

- [ ] **Step 1: Write the test** — extend `tests/test_tui.py`'s `_FakeRunner` with `switch_provider`/`switch_model` async stubs that record their args (and `active_model`/`active_provider`/`profile` attrs as needed). Drive the app's `_settings_done("provider")` path (mirror the existing `dismiss("theme")`/`dismiss("key")` tests) and assert `switch_provider` was called with `(get_default_provider(), get_default_model(...))`; drive `_settings_done("model")` with a pinned-model fake profile and assert `switch_model` is still called. Monkeypatch `get_default_provider`/`get_default_model` for determinism.
- [ ] **Step 2: Run to verify** it exercises the real `_settings_done` branches (fails if the provider branch reverted to `switch_agent`).
- [ ] **Step 3: Commit** — `test(tui): regression test for /settings provider→switch_provider + model→switch_model`.

---

## Self-Review

**Coverage:** (a) window sizing → Tasks 1 (engine) + 2 (meter); (b) REPL parity → Task 3; (c) prior Tasks 9/10 → Tasks 4/5; (d) closure test → Task 6.
**Type consistency:** `build_graph(..., model=None, provider=None)`, `_build_compaction_node(..., model=None, provider=None)`, `ContextMeter.configure(model=None, cfg=None, provider=None)`, `ChatSession.active_provider`, all reuse the shared `compatible_model`/`provider_of_model`/`resolve_context_window(..., provider)`/`resolve_budget_gauge(..., provider)`.
**Ordering:** Task 1 changes `build_graph`'s signature (backward-compatible defaults) before Task 3 passes the active pair through it.
