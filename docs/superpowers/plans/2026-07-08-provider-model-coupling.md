# Provider ↔ Model Coupling + Thread-Sticky Selection Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the provider/model 404 desync and make provider+model a coupled, provider-first, thread-sticky pair.

**Architecture:** A model id carries its provider (`provider_of_model` heuristic backstop). `config.get_agent_llm` and `TurnRunner` resolve `(provider, model)` as one coupled pair — explicit MODEL choice wins and carries its provider; otherwise provider-first (provider decides, model follows the agent pin only when compatible, else the provider default). Runner-level `provider_override`/`model_override` are persisted per-thread (`threads.json`) and restored on resume. `/model` lists the active provider's catalog; the `/settings` provider row switches provider AND lands on a compatible model.

**Tech Stack:** Python 3.12, `pytest`, `uv`, `mypy`, Textual.

## Global Constraints

- All engine source under `packages/ziro-core/src/ziro/`; frontends under `app/`; tests under `tests/`. New engine code imports `ziro.*`, never `app.*`.
- `provider_of_model(model) -> str | None` is a deterministic, **offline** heuristic (no network/catalog call): `"/" in id → "openrouter"`; `id.lower().startswith("claude") → "anthropic"`; else `None`. Never raises.
- **Provider-first coupling**: provider is authoritative when no explicit model is chosen; the agent's pinned model is used only when it belongs to the active provider (or an unknown vendor), else the provider's default model.
- **Thread choice overrides the agent pin**: a `/model` or provider switch inside a thread persists and survives `/agent` switches and thread resume, until changed. The pin is only the default for a *fresh* thread.
- Resolution logic is **shared**, not duplicated: `config.compatible_model(pinned, provider)` is the single "pin-vs-provider-default" decision, called by both `get_agent_llm` and `TurnRunner._resolve_provider_model`.
- A provider/model change does **not** alter the tool surface or MCP → use the light `_rebuild_graph`, never a full `_rebuild` (which reconnects MCP / can re-trigger OAuth). Only `/agent` (Task 3) keeps its full `_rebuild`.
- Persistence is best-effort: `threads_index` writes are atomic and never crash a turn. `thread_llm` on a missing/legacy entry → `(None, None)`.
- Test runner: `OPENROUTER_API_KEY=sk-test uv run pytest <path> -v`. Type check: `uv run mypy <paths>` (repo has pre-existing debt; only assert no NEW errors in touched files). `.vscode/launch.json` may be mutated by `test_launch_sync` (known flake) — revert it, don't commit it.
- Commit after each task; work on the current branch.

---

## File Structure

**Modify (engine):**
- `packages/ziro-core/src/ziro/llm/capabilities.py` — `provider_of_model`
- `packages/ziro-core/src/ziro/core/config.py` — `compatible_model` + `get_agent_llm` backstop
- `packages/ziro-core/src/ziro/state/threads_index.py` — `set_thread_llm`/`thread_llm` + nullable `provider`/`model`
- `packages/ziro-core/src/ziro/runtime/runner.py` — coupling (state, `_resolve_provider_model`, `_build_llm`, `switch_provider`/`switch_model`/`switch_agent`/`switch_thread`, thread restore)

**Modify (frontend):**
- `app/tui/screens/info_modals.py` — `ModelPickerModal(provider=…)`
- `app/tui/app.py` — `_model_ids` + `/model` push + `/settings` provider/model branches
- `CLAUDE.md` — note the coupling model

**Modify (tests):**
- Create: `tests/test_provider_model_coupling.py` (capabilities + config + threads_index)
- Extend: `tests/test_runner_switches.py` (or the existing runner-switch test file), `tests/test_tui.py`/`tests/test_onboarding_screens.py` as needed.

---

### Task 1: `provider_of_model` backstop + `get_agent_llm` compatibility

**Files:**
- Modify: `packages/ziro-core/src/ziro/llm/capabilities.py`, `packages/ziro-core/src/ziro/core/config.py`
- Test: `tests/test_provider_model_coupling.py` (create)

**Interfaces:**
- Produces: `capabilities.provider_of_model(model: str) -> str | None`; `config.compatible_model(pinned: str | None, provider: str) -> str`. `get_agent_llm` uses `compatible_model` so a pinned model incompatible with the active provider falls back to the provider default.

- [ ] **Step 1: Write the failing test**

Create `tests/test_provider_model_coupling.py`:

```python
"""Provider↔model coupling: inference backstop + compatible_model + get_agent_llm."""

from __future__ import annotations


def test_provider_of_model_infers_vendor():
    from ziro.llm.capabilities import provider_of_model

    assert provider_of_model("minimax/minimax-m3") == "openrouter"
    assert provider_of_model("anthropic/claude-sonnet-5") == "openrouter"  # OR proxy form
    assert provider_of_model("claude-sonnet-5") == "anthropic"
    assert provider_of_model("Claude-Opus-4-8") == "anthropic"  # case-insensitive
    assert provider_of_model("some-unknown-id") is None
    assert provider_of_model("") is None


def test_compatible_model_keeps_pin_when_it_matches(monkeypatch):
    import ziro.core.config as config

    monkeypatch.delenv("OPENROUTER_MODEL", raising=False)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    # pin belongs to the provider → kept
    assert config.compatible_model("minimax/minimax-m3", "openrouter") == "minimax/minimax-m3"
    # unknown-vendor pin → kept (we don't override an explicit-looking id)
    assert config.compatible_model("mystery", "openrouter") == "mystery"
    # pin belongs to a DIFFERENT provider → provider default instead (the bug fix)
    assert config.compatible_model("minimax/minimax-m3", "anthropic") == "claude-sonnet-5"
    # no pin → provider default
    assert config.compatible_model(None, "anthropic") == "claude-sonnet-5"


def test_get_agent_llm_pins_incompatible_model_falls_back(monkeypatch):
    import ziro.core.config as config

    captured = {}

    def _fake_get_llm(model, **kw):
        captured["model"] = model
        captured["provider"] = kw.get("provider")
        return object()

    monkeypatch.setattr(config, "get_llm", _fake_get_llm)
    monkeypatch.setattr(config, "get_default_provider", lambda: "anthropic")
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)

    class _Profile:
        provider = None
        model = "minimax/minimax-m3"  # an OpenRouter model, but default provider is anthropic
        reasoning_effort = None
        def load_compaction_config(self): 
            from ziro.compaction.models import CompactionConfig
            return CompactionConfig()
        def load_retry_config(self):
            from ziro.core.retry import RetryConfig
            return RetryConfig(enabled=False)

    config.get_agent_llm(_Profile())
    assert captured["provider"] == "anthropic"
    assert captured["model"] == "claude-sonnet-5"  # NOT minimax — the coupling backstop
```

- [ ] **Step 2: Run to verify it fails**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_provider_model_coupling.py -v`
Expected: FAIL (`ImportError: cannot import name 'provider_of_model'`).

- [ ] **Step 3: Implement**

(a) In `packages/ziro-core/src/ziro/llm/capabilities.py`, add at module level (after the existing imports/`list_models`):

```python
def provider_of_model(model: str) -> str | None:
    """Infer which provider owns a model id — the coupling backstop.

    A deterministic, offline heuristic (NOT a catalog call): OpenRouter ids are
    ``vendor/slug``; native Anthropic ids start with ``claude``. Unknown ids
    return ``None`` (the caller keeps the explicit choice / falls back to a
    default). Extend per provider as new native providers land."""
    if not model:
        return None
    if "/" in model:
        return "openrouter"
    if model.lower().startswith("claude"):
        return "anthropic"
    return None
```

(b) In `packages/ziro-core/src/ziro/core/config.py`, add near `get_default_model` (before `get_agent_llm`):

```python
def compatible_model(pinned: str | None, provider: str) -> str:
    """The model to use for ``provider``: the pinned model when it belongs to
    ``provider`` (or an unknown vendor), else the provider's default. The single
    "pin-vs-provider-default" decision shared by ``get_agent_llm`` and the runner
    — keeps provider+model from desyncing when an agent pins a model for a
    different provider than the active one."""
    from ziro.llm.capabilities import provider_of_model

    if pinned and provider_of_model(pinned) in (None, provider):
        return pinned
    return get_default_model(provider)
```

(c) In `get_agent_llm`, replace lines 573-574:

```python
    provider = profile.provider or get_default_provider()
    model = compatible_model(profile.model, provider)
```

- [ ] **Step 4: Run to verify it passes**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_provider_model_coupling.py -v`
Expected: PASS (3 passed).

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/llm/capabilities.py packages/ziro-core/src/ziro/core/config.py tests/test_provider_model_coupling.py
git commit -m "fix(llm): couple provider+model — infer provider from id, agent pin falls back to provider default"
```

---

### Task 2: Per-thread provider/model persistence (`threads_index`)

**Files:**
- Modify: `packages/ziro-core/src/ziro/state/threads_index.py`
- Test: `tests/test_provider_model_coupling.py` (extend)

**Interfaces:**
- Produces: `set_thread_llm(thread_id: str, provider: str | None, model: str | None) -> None`; `thread_llm(thread_id: str) -> tuple[str | None, str | None]`. Entry gains nullable `provider`/`model`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_provider_model_coupling.py`:

```python
def test_thread_llm_roundtrip(tmp_path, monkeypatch):
    from ziro.state import threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")

    assert ti.thread_llm("u_default_abcd1234") == (None, None)   # unset → default-following
    ti.set_thread_llm("u_default_abcd1234", "anthropic", "claude-sonnet-5")
    assert ti.thread_llm("u_default_abcd1234") == ("anthropic", "claude-sonnet-5")
    # record_turn keeps the stored pair while filling user/agent/flavour
    ti.record_turn("u_default_abcd1234", "u", "default", "hello", flavour=None)
    assert ti.thread_llm("u_default_abcd1234") == ("anthropic", "claude-sonnet-5")
    # namespaced (subagent/job) threads are never indexed
    ti.set_thread_llm("u_default_abcd1234::sub::scout::1", "anthropic", "x")
    assert ti.thread_llm("u_default_abcd1234::sub::scout::1") == (None, None)


def test_set_thread_llm_creates_flavour_aware_entry(tmp_path, monkeypatch):
    from ziro.state import threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    # a pre-first-turn switch must not create a "legacy" (flavour-less) entry that
    # _migrate_legacy_index would later archive.
    ti.set_thread_llm("u_default_ffff0000", "anthropic", "claude-sonnet-5")
    entry = ti.load_index()["u_default_ffff0000"]
    assert "flavour" in entry   # flavour key present → not seen as pre-flavour legacy
```

- [ ] **Step 2: Run to verify it fails**

Run: `uv run pytest tests/test_provider_model_coupling.py::test_thread_llm_roundtrip -v`
Expected: FAIL (`AttributeError: module '…threads_index' has no attribute 'thread_llm'`).

- [ ] **Step 3: Implement**

In `packages/ziro-core/src/ziro/state/threads_index.py`, add after `record_turn`:

```python
def set_thread_llm(thread_id: str, provider: str | None, model: str | None) -> None:
    """Persist a thread's explicit ``(provider, model)`` choice (coupling). Written
    only on a live provider/model switch. Creates a minimal, flavour-aware entry
    when the switch happens before the thread's first turn (``record_turn`` fills
    user/agent/title later); ``"flavour": None`` keeps the pre-turn entry from
    being mistaken for pre-flavour-core legacy data. Namespaced ids are never
    indexed. Best-effort atomic write; never raises."""
    if "::" in thread_id:
        return
    idx = load_index()
    entry = idx.setdefault(thread_id, {
        "user": "", "agent": "", "title": "", "created_at": monotonic_now(),
        "title_source": "fallback", "flavour": None,
    })
    entry["provider"] = provider
    entry["model"] = model
    atomic_write_json(index_path(), idx)


def thread_llm(thread_id: str) -> tuple[str | None, str | None]:
    """A thread's stored ``(provider, model)`` choice, or ``(None, None)`` when
    unset/legacy (follow the agent/global defaults)."""
    entry = load_index().get(thread_id)
    if not isinstance(entry, dict):
        return (None, None)
    return (entry.get("provider"), entry.get("model"))
```

- [ ] **Step 4: Run to verify it passes**

Run: `uv run pytest tests/test_provider_model_coupling.py -v`
Expected: PASS (all).

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/state/threads_index.py tests/test_provider_model_coupling.py
git commit -m "feat(threads): persist per-thread (provider, model) choice — set_thread_llm/thread_llm"
```

---

### Task 3: `TurnRunner` provider↔model coupling

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py`
- Test: `tests/test_runner_coupling.py` (create)

**Interfaces:**
- Consumes: `config.compatible_model`, `config.get_default_provider`, `capabilities.provider_of_model` (Task 1); `threads_index.thread_llm`/`set_thread_llm` (Task 2).
- Produces: `TurnRunner.__init__(..., provider: str | None = None)`; attrs `provider_override`, `active_provider`; `_resolve_provider_model() -> tuple[str,str]`; `switch_provider(provider, model=None)`. `switch_model`/`switch_agent`/`switch_thread`/`_build_llm` changed per below.

**Interfaces (resolution contract):**
```
_resolve_provider_model():
  if self.model_override:
      provider = provider_override ‖ provider_of_model(model_override) ‖ profile.provider ‖ get_default_provider()
      return (provider, model_override)
  provider = provider_override ‖ profile.provider ‖ get_default_provider()
  return (provider, compatible_model(profile.model, provider))
```

- [ ] **Step 1: Write the failing test**

Create `tests/test_runner_coupling.py`:

```python
"""TurnRunner provider↔model coupling (resolution + switches + persistence)."""

from __future__ import annotations

import pytest

from ziro.runtime.runner import TurnRunner


class _Profile:
    agent_id = "default"
    enabled = True
    provider = None
    model = "minimax/minimax-m3"   # OpenRouter pin, no provider pinned
    reasoning_effort = None
    def load_attachment_config(self): 
        from ziro.io.attachments import AttachmentConfig
        return AttachmentConfig()


def _runner(monkeypatch, **kw):
    # no thread storage by default
    monkeypatch.setattr("ziro.state.threads_index.thread_llm", lambda tid: (None, None))
    return TurnRunner("u", agent=None, thread_id="u_default_aaaa1111",
                      interactive=True, profile=_Profile(), **kw)


def test_resolve_provider_first_incompatible_pin(monkeypatch):
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda: "anthropic")
    monkeypatch.setattr("ziro.core.config.get_default_model", lambda p=None: "claude-sonnet-5")
    r = _runner(monkeypatch)
    # provider-first: anthropic default + OpenRouter pin → provider default, NOT the pin
    assert r._resolve_provider_model() == ("anthropic", "claude-sonnet-5")
    assert (r.active_provider, r.active_model) == ("anthropic", "claude-sonnet-5")


def test_resolve_keeps_compatible_pin(monkeypatch):
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda: "openrouter")
    r = _runner(monkeypatch)
    assert r._resolve_provider_model() == ("openrouter", "minimax/minimax-m3")


def test_explicit_model_carries_its_provider(monkeypatch):
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda: "openrouter")
    r = _runner(monkeypatch, model="claude-opus-4-8")
    # an explicit model overrides the pin AND carries its provider
    assert r._resolve_provider_model() == ("anthropic", "claude-opus-4-8")


def test_switch_provider_pairs_default_model_and_persists(monkeypatch):
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda: "openrouter")
    monkeypatch.setattr("ziro.core.config.get_default_model", lambda p=None: "claude-sonnet-5")
    saved = {}
    monkeypatch.setattr("ziro.state.threads_index.set_thread_llm",
                        lambda tid, prov, mdl: saved.update(tid=tid, prov=prov, mdl=mdl))
    r = _runner(monkeypatch)
    r._rebuild_graph = lambda: None  # avoid a real graph build
    import asyncio
    asyncio.run(r.switch_provider("anthropic"))
    assert (r.active_provider, r.active_model) == ("anthropic", "claude-sonnet-5")
    assert (saved["prov"], saved["mdl"]) == ("anthropic", "claude-sonnet-5")


def test_switch_thread_restores_stored_pair(monkeypatch):
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda: "openrouter")
    r = _runner(monkeypatch)
    r._registry = object()
    r._rebuild_graph = lambda: None
    r._build_config = lambda: {}
    monkeypatch.setattr("ziro.state.threads_index.thread_llm",
                        lambda tid: ("anthropic", "claude-sonnet-5"))
    r.switch_thread("u_default_bbbb2222")
    assert (r.active_provider, r.active_model) == ("anthropic", "claude-sonnet-5")
```

- [ ] **Step 2: Run to verify it fails**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_runner_coupling.py -v`
Expected: FAIL (`AttributeError: 'TurnRunner' object has no attribute '_resolve_provider_model'`).

- [ ] **Step 3: Implement**

(a) Add `provider` to `__init__` signature (after `model`):

```python
        model: str | None = None,
        provider: str | None = None,
        reasoning_effort: str | None = None,
```

(b) Replace the `self.model_override`/`self.active_model` block (currently lines ~197-202):

```python
        # F: provider↔model coupling. Precedence for a thread's pair: an explicit
        # --model/--provider flag, else a resumed thread's stored choice, else the
        # agent/global defaults (resolved live in _resolve_provider_model). A
        # /model or provider switch made in the thread overrides the agent pin and
        # sticks (persisted to threads.json).
        from ziro.state.threads_index import thread_llm

        stored_provider, stored_model = thread_llm(self.thread_id)
        self.model_override = model or stored_model
        self.provider_override = provider or stored_provider
        # F15: live reasoning effort (None ⇒ env / meta.yaml default).
        self.reasoning_effort = reasoning_effort
        self.active_provider, self.active_model = self._resolve_provider_model()
        self.attach_cfg = self.profile.load_attachment_config()
```

(c) Add `_resolve_provider_model` + `_persist_thread_llm` (near `_build_llm`):

```python
    def _resolve_provider_model(self) -> tuple[str, str]:
        """The coupled (provider, model) for this thread. Explicit MODEL choice
        wins and carries its provider (thread choice overrides the agent pin);
        else provider-first — provider decides, model follows (agent pin when
        compatible, else the provider default). Mirrors config.get_agent_llm."""
        from ziro.core.config import compatible_model, get_default_provider
        from ziro.llm.capabilities import provider_of_model

        if self.model_override:
            provider = (
                self.provider_override
                or provider_of_model(self.model_override)
                or self.profile.provider
                or get_default_provider()
            )
            return provider, self.model_override
        provider = self.provider_override or self.profile.provider or get_default_provider()
        return provider, compatible_model(self.profile.model, provider)

    def _persist_thread_llm(self) -> None:
        """Recompute + expose the active pair; persist it to the thread ONLY when
        it's an explicit user choice (a default-following thread stores nothing so
        it keeps tracking the defaults)."""
        provider, model = self._resolve_provider_model()
        self.active_provider, self.active_model = provider, model
        if self.provider_override or self.model_override:
            from ziro.state.threads_index import set_thread_llm

            set_thread_llm(self.thread_id, provider, model)
```

(d) Replace `_build_llm` (lines ~249-265):

```python
    def _build_llm(self) -> "BaseChatModel":
        """Injected adapter (create_agent), or the coupled (provider, model) llm.

        No runner-level override → the agent's own resolution (profile effort +
        the config-layer compatibility backstop). WITH an override, build the
        resolved pair explicitly, threading the provider — the missing link that
        sent /model + provider-switch models to the wrong API."""
        if self._injected_llm is not None:
            return self._injected_llm
        provider, model = self._resolve_provider_model()
        self.active_provider, self.active_model = provider, model
        if not self.model_override and not self.provider_override:
            return get_agent_llm(self.profile, reasoning_effort=self.reasoning_effort)
        from ziro.compaction.window import resolve_output_budget
        from ziro.core.config import get_llm

        max_out = resolve_output_budget(
            model, self.profile.load_compaction_config(), provider,
        )
        return get_llm(
            model, max_tokens=max_out, reasoning_effort=self.reasoning_effort,
            provider=provider, retry_cfg=self.profile.load_retry_config(),
        )
```

(e) Replace `switch_agent`'s override/active_model lines. Change (current lines ~429-431):

```python
        self.profile = profile
        self.model_override = None
        self.active_model = profile.model or get_default_model()
```
to:
```python
        self.profile = profile
        # Thread choice overrides the agent pin: keep any live /model or /provider
        # choice across an in-thread agent switch (recomputes active_* for the new
        # profile). The pin is only the default for a fresh thread.
        self._persist_thread_llm()
```

(f) Replace `switch_model` (current lines ~435-442):

```python
    async def switch_model(self, model: str) -> None:
        """/model <id>: override the model and rebind the graph to it. The model
        carries its provider (keeps the pair consistent even for a cross-provider
        custom id); the choice persists to the thread. Tool surface + MCP are
        profile-scoped (unchanged), so this reuses the live registry/connections."""
        self.model_override = model
        self._persist_thread_llm()
        self._rebuild_graph()

    async def switch_provider(self, provider: str, model: str | None = None) -> None:
        """/settings provider row: switch the active provider and land on a valid
        model for it (``model`` if given, else the provider's compatible default).
        A provider/model change doesn't touch the tool surface or MCP, so this
        takes the light graph-only rebind (like /model)."""
        self.provider_override = provider
        self.model_override = model
        self._persist_thread_llm()
        self._rebuild_graph()
```

(g) Replace `switch_thread` (current lines ~453-457):

```python
    def switch_thread(self, thread_id: str) -> None:
        """/thread <id>: swap the thread id and restore that thread's stored
        (provider, model) choice (the checkpointer resumes content by id). Same
        agent + tool surface, so a light graph rebind — only when the pair
        actually changed — never an MCP reconnect."""
        from ziro.state.threads_index import thread_llm

        prev = (self.active_provider, self.active_model)
        self.thread_id = thread_id
        self.provider_override, self.model_override = thread_llm(thread_id)
        provider, model = self._resolve_provider_model()
        self.active_provider, self.active_model = provider, model
        self._config = self._build_config()
        if (provider, model) != prev and self._registry is not None:
            self._rebuild_graph()
```

(h) `get_default_model` may now be an unused import in `runner.py` (switch_agent no longer calls it). Leave the import if `_build_llm`/other code still references it; otherwise remove it to keep mypy/lint clean (verify with the mypy step).

- [ ] **Step 4: Run to verify it passes**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_runner_coupling.py -v`
Expected: PASS (all).

Then the existing runner-switch suite (no regressions):
Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/ -k "runner or switch" -v`
Expected: PASS (update any test asserting `switch_agent` clears `model_override`, or that `switch_model` sets `active_model` directly — the new contract sets `active_model` via `_resolve_provider_model`).

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/runtime/runner.py tests/test_runner_coupling.py
git commit -m "feat(runner): couple provider+model — provider_override, thread-sticky, switch_provider"
```

---

### Task 4: `/model` picker lists the active provider's catalog

**Files:**
- Modify: `app/tui/screens/info_modals.py`, `app/tui/app.py`
- Test: `tests/test_tui.py` (extend, or a focused new test)

**Interfaces:**
- Consumes: `runner.active_provider` (Task 3), `capabilities.list_models(provider)`.
- Produces: `ModelPickerModal(current=None, provider=None)`; `_model_ids` uses the active provider.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_tui.py` (or create `tests/test_model_picker_provider.py`):

```python
async def test_model_picker_uses_active_provider(monkeypatch):
    from app.tui.screens.info_modals import ModelPickerModal

    seen = {}
    monkeypatch.setattr(
        "ziro.llm.capabilities.list_models",
        lambda provider=None: seen.setdefault("provider", provider) or ["claude-sonnet-5"],
    )
    modal = ModelPickerModal(current="claude-sonnet-5", provider="anthropic")
    # simulate on_mount's catalog load without a full app run
    from ziro.llm.capabilities import list_models
    modal._all_models = list_models(modal._provider)
    assert seen["provider"] == "anthropic"
    assert modal._all_models == ["claude-sonnet-5"]
```

- [ ] **Step 2: Run to verify it fails**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_tui.py::test_model_picker_uses_active_provider -v`
Expected: FAIL (`ModelPickerModal.__init__` takes no `provider`).

- [ ] **Step 3: Implement**

(a) In `app/tui/screens/info_modals.py`, `ModelPickerModal.__init__`:

```python
    def __init__(self, current: str | None = None, provider: str | None = None) -> None:
        super().__init__()
        self._current = current
        self._provider = provider
        self._all_models: list[str] = []
```

And `on_mount`:

```python
    def on_mount(self) -> None:
        from ziro.llm.capabilities import list_models

        try:
            self._all_models = list_models(self._provider)
        except Exception:  # noqa: BLE001 — offline/uncached catalog → empty list
            self._all_models = []
        self._refresh_options("")
        self.query_one("#model-filter", Input).focus()
```

(b) In `app/tui/app.py`, the `/model` no-arg push (line ~1159):

```python
                self.push_screen(
                    ModelPickerModal(self.runner.active_model, self.runner.active_provider),
                    _picked_model,
                )
```

(c) In `app/tui/app.py`, `_model_ids` (line ~377) — make the suggestion source provider-aware. Read the current body and change its `list_models()` call to `list_models(self.runner.active_provider)` (guard for `self.runner is None` as the existing code does).

- [ ] **Step 4: Run to verify it passes**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_tui.py -k model_picker -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/tui/screens/info_modals.py app/tui/app.py tests/test_tui.py
git commit -m "feat(tui): /model picker lists the active provider's catalog"
```

---

### Task 5: `/settings` provider row → `switch_provider` (fix the 404 rebind)

**Files:**
- Modify: `app/tui/app.py`
- Test: `tests/test_tui.py` (extend if a settings-callback test exists; else a focused unit test on the callback wiring)

**Interfaces:**
- Consumes: `runner.switch_provider` (Task 3), `config.get_default_provider`/`get_default_model` (Task 2 of the prior plan).
- Produces: `_settings_done`'s `provider` branch calls `switch_provider(prov, model)`; the `model` branch applies via `switch_model` even for pinned agents (thread choice wins).

- [ ] **Step 1: Implement (behavior change verified by the full suite + manual)**

In `app/tui/app.py::_settings_done`, replace the `elif section == "provider":` block (lines ~1263-1284):

```python
                elif section == "provider":
                    from ziro.core.config import get_default_model, get_default_provider

                    prov = get_default_provider()
                    model = get_default_model(prov)  # the provider's (wizard-picked) default
                    notice = f"provider → {prov} · {model}"

                    async def _apply_provider(p: str = prov, m: str = model) -> None:
                        assert self.runner is not None
                        await self.runner.switch_provider(p, m)

                    if self._defer_or_run(
                        f"[dim]{notice} — queued, applies when this turn "
                        f"finishes[/dim]",
                        notice,
                        lambda: self._switch_worker(_apply_provider(), notice, clear=False),
                    ):
                        return
                    self._switch(_apply_provider(), notice, clear=False)
```

And replace the `elif section == "model":` block (lines ~1285-1313) so a default-model change applies to the thread even for a pinned agent (thread choice overrides the pin):

```python
                elif section == "model":
                    from ziro.core.config import get_default_model

                    new_default = get_default_model()
                    if new_default and new_default != self.runner.active_model:
                        notice = f"model → {new_default}"

                        async def _apply_model(m: str = new_default) -> None:
                            assert self.runner is not None
                            await self.runner.switch_model(m)

                        if self._defer_or_run(
                            f"[dim]{notice} — queued, applies when this turn "
                            f"finishes[/dim]",
                            notice,
                            lambda: self._switch_worker(_apply_model(), notice, clear=False),
                        ):
                            return
                        self._switch(_apply_model(), notice, clear=False)
```

- [ ] **Step 2: Verify**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_tui.py tests/test_onboarding_screens.py -v`
Expected: PASS (update any test asserting the old `switch_agent`-based provider rebind).

- [ ] **Step 3: Commit**

```bash
git add app/tui/app.py tests/test_tui.py
git commit -m "fix(tui): /settings provider row switches provider AND a compatible model (no more 404)"
```

---

### Task 6: Docs + full verification

**Files:**
- Modify: `CLAUDE.md`

- [ ] **Step 1: Update CLAUDE.md**

In the "### LLM Adapter & Provider Registry" section, after the global-default-provider bullet (added by the prior plan), add:

```markdown
- **Provider↔model coupling** — provider and model resolve as ONE coupled pair,
  never independent axes (which caused a provider-switch 404). An explicit model
  choice wins and carries its provider (`capabilities.provider_of_model` — a
  `/`→openrouter, `claude-*`→anthropic heuristic backstop); otherwise
  provider-first: the provider decides and the model follows the agent pin only
  when compatible, else the provider default (`config.compatible_model`, shared
  by `get_agent_llm` + `TurnRunner`). A `/model` or `/settings` provider switch
  made in a thread overrides the agent's pinned model, persists to
  `threads.json` (`threads_index.set_thread_llm`/`thread_llm`), and is restored
  on resume. `/model` lists the *active* provider's catalog. See
  `docs/superpowers/specs/2026-07-08-provider-model-coupling-design.md`.
```

- [ ] **Step 2: Full verification**

```bash
OPENROUTER_API_KEY=sk-test uv run pytest \
  tests/test_provider_model_coupling.py tests/test_runner_coupling.py \
  tests/test_config.py tests/test_llm_factory.py tests/test_llm_capabilities.py \
  tests/test_tui.py tests/test_onboarding_screens.py tests/test_instant_tui.py -q
```
Expected: PASS (all).

Then the whole suite:
```bash
OPENROUTER_API_KEY=sk-test uv run pytest -q
```
Expected: PASS except the known `test_launch_sync` flake (revert its `.vscode/launch.json` touch; do not commit it). Any other failure tied to this branch → STOP.

Then scoped mypy:
```bash
cd packages/ziro-core && uv run mypy src/ziro/runtime/runner.py src/ziro/core/config.py src/ziro/llm/capabilities.py src/ziro/state/threads_index.py
```
Expected: clean (no NEW errors).

Confirm the coupling read stays torch-free:
```bash
uv run python -c "import sys; from ziro.llm.capabilities import provider_of_model; provider_of_model('claude-sonnet-5'); print('torch:', 'torch' in sys.modules)"
```
Expected: `torch: False`.

- [ ] **Step 3: Commit**

```bash
git add CLAUDE.md
git commit -m "docs: provider↔model coupling — coupled pair, thread-sticky, provider-aware /model"
```

---

## Deferred (tracked, not in this plan)

- **Prior plan Tasks 9-10** (console-wizard provider parity + `.env.example`) remain pending in `2026-07-08-multi-provider-selection-anthropic.md` — orthogonal to this coupling fix; do after.
- **`ChatSession` (rich-REPL) `/model` provider-threading** — the REPL's `/agent` path is already fixed by Task 1 (`get_agent_llm`); its `/model` override provider-threading + thread-sticky parity is a documented follow-up. The TUI + headless `TurnRunner` path is the primary target here.

## Self-Review

**Spec coverage** — every spec component maps to a task: `provider_of_model` + `get_agent_llm` backstop → Task 1; `threads_index` persistence → Task 2; `TurnRunner` coupling (state, `_resolve_provider_model`, `_build_llm`, `switch_*`, restore) → Task 3; `/model` provider-aware → Task 4; `/settings` provider row fix → Task 5; docs/verify → Task 6.

**Type consistency** — `provider_of_model(model) -> str | None`, `compatible_model(pinned, provider) -> str`, `set_thread_llm(thread_id, provider, model) -> None`, `thread_llm(thread_id) -> tuple[str|None,str|None]`, `_resolve_provider_model() -> tuple[str,str]`, `switch_provider(provider, model=None)`, `ModelPickerModal(current, provider)` — identical across producer (Task N) and callers.

**Placeholder scan** — no TBD/TODO; every code step is complete. The Task 4(c) and Task 3(h) instructions ("read the current body / verify with mypy") are concrete edits, not placeholders.

**Ordering** — config/capabilities backstop (1) → persistence (2) → runner coupling (3, consumes 1+2) → TUI picker (4) → TUI settings (5, consumes 3) → docs/verify (6).
