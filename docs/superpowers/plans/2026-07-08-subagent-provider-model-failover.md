# Subagent Active-Provider + Ordered-Model Failover Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Subagents run on the session's active provider, pick their model from a per-provider env list (best-first), and auto-fail-over to the next model on an API error; top-level agents pin `provider:`.

**Architecture:** `config.subagent_models(provider)` yields an ordered candidate list from `<PROVIDER>_SUBAGENT_MODELS`. The session's `active_provider` rides in `RunnableConfig["configurable"]["provider"]`. `run_subagent` reads it, and loops the candidates — building the child graph per `(provider, model)` and re-running the task on the next model when a call errors.

**Tech Stack:** Python 3.12, LangGraph, `pytest`, `uv`, `mypy`.

## Global Constraints

- Engine source under `packages/ziro-core/src/ziro/`; tests under `tests/`. New engine code imports `ziro.*`.
- Reuse shipped primitives: `config.get_default_provider`/`get_default_model`/`get_llm`, `compaction.window.resolve_output_budget`. Env naming: provider-specific → `<PROVIDER>_*` (so `OPENROUTER_SUBAGENT_MODELS`).
- `subagent_models(provider)` ALWAYS returns ≥1 model (unset → `[get_default_model(provider)]`); strips blank entries.
- Failover: `GraphRecursionError` → return `status="recursion"` (no failover); `GraphBubbleUp` → re-raise (interrupts propagate); any other Exception → try the next candidate; all fail → one `status="error"` result. Each attempt uses a FRESH child thread id (`{run_id}::m{i}`).
- Config threading is backward-compatible: a config without `"provider"` falls back to `get_default_provider()` (subagent child configs never set it — grandchildren/legacy unchanged).
- Test runner: `OPENROUTER_API_KEY=sk-test uv run pytest <path> -v`. mypy: `cd packages/ziro-core && uv run mypy <paths>` — no NEW errors. `.vscode/launch.json` flake — revert, don't commit. Don't commit `.gitignore`.
- Commit after each task; current branch.

---

### Task 1: `config.subagent_models(provider)`

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/config.py`
- Test: `tests/test_subagent_models.py` (create)

**Interfaces:**
- Produces: `subagent_models(provider: str | None = None) -> list[str]`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_subagent_models.py`:
```python
"""Per-provider ordered subagent model list (env-driven, always >=1)."""

from __future__ import annotations


def test_subagent_models_parses_env_ordered(monkeypatch):
    import ziro.core.config as config

    monkeypatch.setenv("OPENROUTER_SUBAGENT_MODELS", "a/one, b/two ,c/three")
    assert config.subagent_models("openrouter") == ["a/one", "b/two", "c/three"]


def test_subagent_models_unset_falls_back_to_provider_default(monkeypatch):
    import ziro.core.config as config

    monkeypatch.delenv("ANTHROPIC_SUBAGENT_MODELS", raising=False)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    assert config.subagent_models("anthropic") == ["claude-sonnet-5"]


def test_subagent_models_defaults_to_global_provider(monkeypatch):
    import ziro.core.config as config

    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_SUBAGENT_MODELS", "x/y")
    assert config.subagent_models() == ["x/y"]  # provider=None → global default
```

- [ ] **Step 2: Run to verify it fails**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_subagent_models.py -v`
Expected: FAIL (`AttributeError: … has no attribute 'subagent_models'`).

- [ ] **Step 3: Implement**

In `packages/ziro-core/src/ziro/core/config.py`, add near `get_default_model`:
```python
def subagent_models(provider: str | None = None) -> list[str]:
    """Ordered candidate models for a subagent under ``provider`` (default: the
    global default provider), best-first. Reads ``<PROVIDER>_SUBAGENT_MODELS``
    (comma-separated) from env; empty/unset → ``[get_default_model(provider)]`` so
    there is always at least one. This list is both the model preference and the
    failover chain the orchestrator walks."""
    prov = provider or get_default_provider()
    raw = os.getenv(f"{prov.upper()}_SUBAGENT_MODELS", "")
    models = [m.strip() for m in raw.split(",") if m.strip()]
    return models or [get_default_model(prov)]
```

- [ ] **Step 4: Run to verify it passes**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_subagent_models.py -v`
Expected: PASS (3 passed).

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/core/config.py tests/test_subagent_models.py
git commit -m "feat(config): subagent_models(provider) — ordered per-provider candidate list"
```

---

### Task 2: Thread `active_provider` into the RunnableConfig

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py`, `app/commands/session.py`
- Test: `tests/test_runner_coupling.py` (extend), `tests/test_session_coupling.py` (extend)

**Interfaces:**
- Produces: `configurable["provider"]` == the session's `active_provider` on both `TurnRunner` and `ChatSession` configs.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_runner_coupling.py`:
```python
def test_build_config_carries_active_provider(monkeypatch):
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda: "anthropic")
    monkeypatch.setattr("ziro.core.config.get_default_model", lambda p=None: "claude-sonnet-5")
    r = _runner(monkeypatch)  # the file's helper; default agent, no override
    cfg = r._build_config()
    assert cfg["configurable"]["provider"] == r.active_provider
```

Append to `tests/test_session_coupling.py` (build a minimal ChatSession like the existing test, set `active_provider`, assert `_make_config()["configurable"]["provider"]` matches). Follow the existing `_FakeProfile`/bypass-`__init__` pattern in that file.

- [ ] **Step 2: Run to verify they fail**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_runner_coupling.py::test_build_config_carries_active_provider -v`
Expected: FAIL (`KeyError: 'provider'`).

- [ ] **Step 3: Implement**

In `runner.py::_build_config`, add to the `configurable` dict (next to `agent_id`/`flavour`):
```python
                # Subagents inherit the session's live provider (they never pin one).
                "provider": self.active_provider,
```

In `session.py::_make_config`, add the same key to its `configurable` dict:
```python
                "provider": self.active_provider,
```

- [ ] **Step 4: Run to verify they pass**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_runner_coupling.py tests/test_session_coupling.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/runtime/runner.py app/commands/session.py tests/test_runner_coupling.py tests/test_session_coupling.py
git commit -m "feat(config): carry the session's active_provider in the RunnableConfig (subagent inheritance)"
```

---

### Task 3: Orchestrator — active provider + ordered-model failover

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py`, `packages/ziro-core/src/ziro/agents/.subagents/scout.agent.md`, `.../reflector.agent.md`
- Test: `tests/test_subagent_failover.py` (create)

**Interfaces:**
- Consumes: `config.subagent_models` (Task 1), `configurable["provider"]` (Task 2).
- Produces: `get_child_graph(agent_id, parent_rights, *, store, checkpointer, registry, provider, model)` (drops the unused `llm` param, adds `provider`/`model`); `run_subagent` loops the candidates with per-attempt threads + failover.

- [ ] **Step 1: Write the failing test**

Create `tests/test_subagent_failover.py`:
```python
"""Subagent model failover: first candidate errors → next is used; all error → status=error."""

from __future__ import annotations

import pytest

from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import SpawnContext, run_subagent


class _Graph:
    def __init__(self, model, boom): self.model, self.boom = model, boom
    async def ainvoke(self, state, config):
        if self.boom:
            raise RuntimeError(f"model {self.model} unavailable")
        from langchain_core.messages import AIMessage
        return {"messages": [AIMessage(content=f"done by {self.model}")]}


@pytest.fixture
def _wire(monkeypatch):
    built = []
    def _fake_child_graph(agent_id, parent_rights, *, store, checkpointer, registry, provider, model):
        built.append((provider, model))
        # first model errors, the rest succeed
        return _Graph(model, boom=(model == "m/fail"))
    monkeypatch.setattr("ziro.subagents.orchestrator.get_child_graph", _fake_child_graph)
    monkeypatch.setattr("ziro.subagents.orchestrator.resolve_parent_rights", lambda *a, **k: set())
    monkeypatch.setattr("ziro.subagents.orchestrator._is_allowed_child", lambda *a, **k: True)
    monkeypatch.setattr("ziro.subagents.orchestrator.get_subagent_profile",
                        lambda aid: type("P", (), {"skills": []})())
    monkeypatch.setattr("ziro.subagents.orchestrator._persist_transcript", lambda *a, **k: None)
    return built


async def test_failover_to_second_model(_wire, monkeypatch):
    monkeypatch.setattr("ziro.core.config.subagent_models", lambda prov: ["m/fail", "m/ok"])
    ctx = SpawnContext(llm=None, store=object(), checkpointer=None, registry=object(), parent_core=[])
    cfg = {"configurable": {"thread_id": "t", "provider": "openrouter"}}
    res = await run_subagent("scout", "do it", state={}, config=cfg,
                             spawn_ctx=ctx, policy=SpawnPolicy())
    assert res.status == "completed"
    assert "m/ok" in res.summary            # the second model produced the answer
    assert _wire == [("openrouter", "m/fail"), ("openrouter", "m/ok")]


async def test_all_models_fail_returns_error(_wire, monkeypatch):
    monkeypatch.setattr("ziro.core.config.subagent_models", lambda prov: ["m/fail", "m/fail"])
    ctx = SpawnContext(llm=None, store=object(), checkpointer=None, registry=object(), parent_core=[])
    cfg = {"configurable": {"thread_id": "t", "provider": "openrouter"}}
    res = await run_subagent("scout", "do it", state={}, config=cfg,
                             spawn_ctx=ctx, policy=SpawnPolicy())
    assert res.status == "error"
```

(If `SpawnPolicy()` defaults would gate the spawn — `enabled`/`max_depth`/`max_spawns_per_thread` — pass explicit args so the spawn proceeds: `SpawnPolicy(enabled=True, max_depth=1, max_spawns_per_thread=5)`; check the real defaults and adjust so the test reaches the failover loop.)

- [ ] **Step 2: Run to verify it fails**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_subagent_failover.py -v`
Expected: FAIL (`get_child_graph` still takes `llm=`, not `provider=/model=`; no failover).

- [ ] **Step 3: Implement**

(a) In `orchestrator.py`, rewrite `get_child_graph`:
```python
def get_child_graph(
    agent_id: str,
    parent_rights: set[str],
    *,
    store: "BaseStore",
    checkpointer,
    registry: "ToolRegistry",
    provider: str | None,
    model: str,
):
    """An already-compiled child graph (cached) for ``agent_id`` under
    ``parent_rights``, built on the ACTIVE ``provider`` + a specific ``model``
    (the orchestrator walks the candidate list and rebuilds per model on failover).
    Reuses the SINGLE ``build_graph`` entry point. Cache key includes provider+model."""
    from ziro.compaction.window import resolve_output_budget
    from ziro.core.config import get_llm

    fp = _fingerprint(parent_rights)
    key = (agent_id, fp, provider, model)
    if key not in _GRAPH_CACHE:
        profile = get_subagent_profile(agent_id)
        allowed = resolve_child_allowed(registry, profile.load_tool_policy(), parent_rights)
        child_registry = registry.view(allowed)
        max_out = resolve_output_budget(model, profile.load_compaction_config(), provider)
        child_llm = get_llm(
            model, max_tokens=max_out,
            reasoning_effort=getattr(profile, "reasoning_effort", None),
            provider=provider, retry_cfg=profile.load_retry_config(),
        )
        _GRAPH_CACHE[key] = build_graph(
            child_llm, store, checkpointer, registry=child_registry, profile=profile,
            model=model, provider=provider,
        )
    return _GRAPH_CACHE[key]
```
Remove the module-level `from ziro.core.config import get_agent_llm` import if it becomes unused (grep — it may still be used elsewhere in the file; only remove if truly unused).

(b) Rewrite `run_subagent`'s tail (from the `child_graph = get_child_graph(...)` at line ~259 through the current `except Exception` return at ~294) into the failover loop. Add `from langgraph.errors import GraphBubbleUp, GraphRecursionError` at the top of the file (GraphRecursionError is already imported). Keep the gating + `parent_rights` resolution above unchanged. Replace with:
```python
    from ziro.core.config import get_default_provider, subagent_models

    active_provider = cfg.get("provider") or get_default_provider()
    candidates = subagent_models(active_provider)
    child_skills = list(getattr(get_subagent_profile(agent_id), "skills", []) or [])
    last_error: Exception | None = None
    for i, model in enumerate(candidates):
        child_graph = get_child_graph(
            agent_id, parent_rights, store=spawn_ctx.store,
            checkpointer=spawn_ctx.checkpointer, registry=spawn_ctx.registry,
            provider=active_provider, model=model,
        )
        child_config: "RunnableConfig" = {
            "configurable": {
                "thread_id": f"{run_id}::m{i}",   # FRESH thread per attempt — no cross-attempt resume
                "user_id": cfg.get("user_id", "default"),
                "agent_id": agent_id,
                "subagent_depth": depth + 1,
                "scoped_skills": child_skills,
            },
            "recursion_limit": policy.child_recursion_count_default,
            "callbacks": config.get("callbacks", []),
            "metadata": {**config.get("metadata", {}), "subagent_run_id": run_id,
                         "subagent_depth": depth + 1},
        }
        try:
            final = await child_graph.ainvoke({"messages": [HumanMessage(content=task)]}, child_config)
        except GraphRecursionError:
            return SubagentRunResult(
                run_id=run_id, agent_id=agent_id, status="recursion",
                summary="Child hit its step limit before finishing.",
            )
        except GraphBubbleUp:
            raise   # HITL interrupt / command — propagate, never fail over
        except Exception as exc:  # noqa: BLE001 — a provider/model error → try the next candidate
            last_error = exc
            logger.warning("subagent run {} on model {} failed: {}; failing over", run_id, model, exc)
            continue

        messages = final.get("messages", []) if isinstance(final, dict) else []
        last = messages[-1] if messages else None
        summary, artifacts = _extract_handoff(last)
        _persist_transcript(spawn_ctx.store, parent_thread, run_id, agent_id, messages)
        return SubagentRunResult(
            run_id=run_id, agent_id=agent_id, status="completed",
            summary=summary, artifacts=artifacts,
        )

    return SubagentRunResult(
        run_id=run_id, agent_id=agent_id, status="error",
        summary=f"All {len(candidates)} candidate model(s) failed.",
        error=str(last_error) if last_error else "unknown",
    )
```
(`run_id` is still computed once above this block; keep it. Delete the OLD single-shot `child_graph = get_child_graph(... llm=...)`, the old `child_config`, and the old try/except that this replaces. The `child_skills` line moves into this block — remove its old occurrence to avoid duplication.)

(c) Remove the `model:` line from `packages/ziro-core/src/ziro/agents/.subagents/scout.agent.md` and `reflector.agent.md` frontmatter (leave everything else). Add a one-line comment where it was, e.g. `# model: inherited — subagents run on the active provider's <PROVIDER>_SUBAGENT_MODELS list`.

- [ ] **Step 4: Run to verify it passes**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_subagent_failover.py -v`
Expected: PASS. Then no-regression: `OPENROUTER_API_KEY=sk-test uv run pytest tests/ -k "subagent" -q` — update any existing subagent test that constructed `get_child_graph(... llm=...)` or asserted the old single-model behavior.

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/subagents/orchestrator.py \
        packages/ziro-core/src/ziro/agents/.subagents/scout.agent.md \
        packages/ziro-core/src/ziro/agents/.subagents/reflector.agent.md \
        tests/test_subagent_failover.py
git commit -m "feat(subagents): inherit active provider + ordered-model failover from <PROVIDER>_SUBAGENT_MODELS"
```

---

### Task 4: Agent YAML providers + `.env.example` + CLAUDE.md

**Files:**
- Modify: `packages/ziro-core/src/ziro/agents/{default,life_coach,researcher,researcher_docker}/meta.yaml`, `.env.example`, `CLAUDE.md`

- [ ] **Step 1: Add `provider: openrouter` to the four top-level agents**

In each of the four `meta.yaml`, add below the `model:` line:
```yaml
# LLM provider for this agent (ziro.llm.registry). Omit to use ZIRO_LLM_PROVIDER.
provider: openrouter
```
(These agents all use OpenRouter models, so this makes the pin self-consistent.)

- [ ] **Step 2: `.env.example`** — under the OpenRouter section, add:
```dotenv
# Ordered (best-first) model list subagents run on for this provider; the
# orchestrator fails over to the next on an API error. Unset → the provider default.
OPENROUTER_SUBAGENT_MODELS=deepseek/deepseek-v4-flash,google/gemini-2.5-flash,minimax/minimax-m3
```
And under the Anthropic section, a commented example: `# ANTHROPIC_SUBAGENT_MODELS=claude-haiku-4-5,claude-sonnet-5`.

- [ ] **Step 3: CLAUDE.md** — in the Subagents (F09) section, add a bullet:
```markdown
- **Provider-inherited model + failover** — a subagent runs on the session's
  ACTIVE provider (carried in `RunnableConfig["configurable"]["provider"]`), not a
  hardcoded/global one, and picks its model from `config.subagent_models(provider)`
  (the ordered `<PROVIDER>_SUBAGENT_MODELS` env list, best-first; unset → the
  provider default). `run_subagent` walks that list — building the child graph per
  `(provider, model)` on a fresh per-attempt thread and **failing over** to the
  next model when a call errors (`GraphRecursionError`/`GraphBubbleUp` excepted).
  `.agent.md` files no longer pin `model:`.
```

- [ ] **Step 4: Verify + commit**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/ -k "agent_profile or subagent or manage_agents" -q` (agent profiles still load with the new `provider:` field).
```bash
git add packages/ziro-core/src/ziro/agents/*/meta.yaml .env.example CLAUDE.md
git commit -m "docs+config: agents pin provider: openrouter; document + seed subagent model failover"
```

---

## Self-Review

**Coverage:** subagent_models → Task 1; config threading → Task 2; orchestrator active-provider + failover + remove pins → Task 3; agent providers + docs → Task 4.
**Type consistency:** `subagent_models(provider=None) -> list[str]`, `get_child_graph(..., provider, model)`, `configurable["provider"]`, all consistent across producer/consumer.
**Ordering:** helper (1) + config carrier (2) precede the orchestrator (3) that consumes both; docs/config (4) last.
