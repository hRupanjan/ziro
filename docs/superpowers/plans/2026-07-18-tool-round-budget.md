# Per-Turn Tool-Round Budget Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stop a turn from looping tool calls forever by adding two optional per-turn tool-round budgets (soft advisory nudge + hard force-stop) to `tool_policy.yaml`, enforced at bind time in `make_agent_node`.

**Architecture:** A "round" is one AI message carrying `tool_calls`, counted since the last real user message (self-resetting, no persisted state). In `make_agent_node`, after the bound-tool list is assembled: at/above the hard budget the tool list is emptied so the model cannot request more tools (guaranteed termination); at/above the soft budget an advisory note is appended to the system prompt while tools stay bound. Both thresholds default `null` → zero behavior change until an agent opts in.

**Tech Stack:** Python, LangGraph, pytest. Engine package `ziro` under `packages/ziro-core/src/ziro/`. Tests at repo-root `tests/`.

## Global Constraints

- Engine source lives under `packages/ziro-core/src/ziro/`; import as `ziro.*` (never `app.*` in new code).
- Both config fields default `null`/`None`; `null`/`0`/negative disables that tier. Both unset ⇒ byte-identical to current behavior (assert this).
- A round = one AI message with `tool_calls` (parallel fan-out of N tools = 1 round).
- Round count is measured since the last real `HumanMessage`, skipping synthetic nudges marked `reprompt_nudge` or `budget_nudge` in `additional_kwargs`.
- Hard is checked before soft; if `hard <= soft` (both set) hard wins — log a `logger.warning`, do not raise.
- Never break a turn: budget logic must not raise on odd state.
- `git commit` messages end with the `Co-Authored-By` trailer used elsewhere in this repo.

---

### Task 1: Config defaults for the two budget fields

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/config.py` — `load_tool_policy` (~lines 198-208)
- Modify: `packages/ziro-core/src/ziro/core/agent_profiles.py` — `load_tool_policy` `agent_md` branch (~lines 194-199)
- Test: `tests/test_tool_round_budget.py` (new)

**Interfaces:**
- Produces: `load_tool_policy()` dict now always carries keys `soft_tool_round_budget` and `hard_tool_round_budget` (values `int | None`, default `None`).

- [ ] **Step 1: Write the failing test**

Create `tests/test_tool_round_budget.py`:

```python
from pathlib import Path

from ziro.core.config import load_tool_policy


def test_load_tool_policy_defaults_budgets_to_none(tmp_path):
    # Missing file → both budgets default None.
    missing = tmp_path / "nope.yaml"
    pol = load_tool_policy(missing)
    assert pol["soft_tool_round_budget"] is None
    assert pol["hard_tool_round_budget"] is None


def test_load_tool_policy_reads_budgets(tmp_path):
    p = tmp_path / "tool_policy.yaml"
    p.write_text("soft_tool_round_budget: 40\nhard_tool_round_budget: 60\n")
    pol = load_tool_policy(p)
    assert pol["soft_tool_round_budget"] == 40
    assert pol["hard_tool_round_budget"] == 60
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_tool_round_budget.py -v`
Expected: FAIL with `KeyError: 'soft_tool_round_budget'`.

- [ ] **Step 3: Add defaults in `config.load_tool_policy`**

In `packages/ziro-core/src/ziro/core/config.py`, the missing-file early return and the `setdefault` block both need the two keys:

```python
def load_tool_policy(path: str | Path | None = None) -> dict:
    path = Path(path) if path is not None else Path("tool_policy.yaml")
    if not path.exists():
        return {
            "core_tools": [],
            "search_k": 5,
            "max_active": 20,
            "denylist": [],
            "soft_tool_round_budget": None,
            "hard_tool_round_budget": None,
        }
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    data.setdefault("core_tools", [])
    data.setdefault("search_k", 5)
    data.setdefault("max_active", 20)
    data.setdefault("denylist", [])
    data.setdefault("soft_tool_round_budget", None)
    data.setdefault("hard_tool_round_budget", None)
    return data
```

- [ ] **Step 4: Add defaults in the `agent_md` branch**

In `packages/ziro-core/src/ziro/core/agent_profiles.py`, `load_tool_policy`, the dict returned when `self.agent_md_path is not None`:

```python
            return {
                "core_tools": core,
                "search_k": int(frontmatter.get("search_k", 5)),
                "max_active": int(frontmatter.get("max_active", 20)),
                "denylist": list(frontmatter.get("denylist", []) or []),
                "soft_tool_round_budget": frontmatter.get("soft_tool_round_budget"),
                "hard_tool_round_budget": frontmatter.get("hard_tool_round_budget"),
            }
```

- [ ] **Step 5: Run test to verify it passes**

Run: `pytest tests/test_tool_round_budget.py -v`
Expected: PASS (both tests).

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/core/config.py packages/ziro-core/src/ziro/core/agent_profiles.py tests/test_tool_round_budget.py
git commit -m "feat(tool-budget): default soft/hard tool-round budget keys in tool_policy

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 2: `tool_round_count` helper

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py` (add module-level helper near the top, after imports)
- Test: `tests/test_tool_round_budget.py`

**Interfaces:**
- Produces: `ziro.graph.nodes.tool_round_count(msgs) -> int` — number of AI messages with `tool_calls` since the last real `HumanMessage`, skipping `reprompt_nudge`/`budget_nudge`-marked human messages.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_tool_round_budget.py`:

```python
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ziro.graph.nodes import tool_round_count


def _ai_tool(name="t"):
    return AIMessage(content="", tool_calls=[{"name": name, "args": {}, "id": name}])


def test_round_count_zero_when_no_tool_calls():
    msgs = [HumanMessage(content="hi"), AIMessage(content="hello")]
    assert tool_round_count(msgs) == 0


def test_round_count_counts_tool_rounds_this_turn():
    msgs = [
        HumanMessage(content="do it"),
        _ai_tool("a"), ToolMessage(content="ok", tool_call_id="a"),
        _ai_tool("b"), ToolMessage(content="ok", tool_call_id="b"),
    ]
    assert tool_round_count(msgs) == 2


def test_round_count_resets_after_real_human_message():
    msgs = [
        HumanMessage(content="turn 1"),
        _ai_tool("a"), ToolMessage(content="ok", tool_call_id="a"),
        HumanMessage(content="turn 2"),
        _ai_tool("b"), ToolMessage(content="ok", tool_call_id="b"),
    ]
    assert tool_round_count(msgs) == 1


def test_round_count_skips_nudge_human_messages():
    nudge = HumanMessage(content="wrap up", additional_kwargs={"budget_nudge": True})
    msgs = [
        HumanMessage(content="do it"),
        _ai_tool("a"), ToolMessage(content="ok", tool_call_id="a"),
        nudge,
        _ai_tool("b"), ToolMessage(content="ok", tool_call_id="b"),
    ]
    # Both rounds belong to the same turn; the nudge is not a real boundary.
    assert tool_round_count(msgs) == 2


def test_round_count_parallel_fanout_is_one_round():
    fanout = AIMessage(
        content="",
        tool_calls=[
            {"name": "a", "args": {}, "id": "a"},
            {"name": "b", "args": {}, "id": "b"},
        ],
    )
    msgs = [HumanMessage(content="go"), fanout]
    assert tool_round_count(msgs) == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_tool_round_budget.py -v`
Expected: FAIL with `ImportError: cannot import name 'tool_round_count'`.

- [ ] **Step 3: Implement the helper**

In `packages/ziro-core/src/ziro/graph/nodes.py`, add at module level (after existing imports, before `make_agent_node`):

```python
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
            ak = getattr(m, "additional_kwargs", None) or {}
            if ak.get("reprompt_nudge") or ak.get("budget_nudge"):
                continue
            break
        if getattr(m, "type", None) == "ai" and getattr(m, "tool_calls", None):
            n += 1
    return n
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_tool_round_budget.py -v`
Expected: PASS (all round-count tests).

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/graph/nodes.py tests/test_tool_round_budget.py
git commit -m "feat(tool-budget): tool_round_count helper (rounds this turn)

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 3: Enforce budgets in `make_agent_node` + wire through `build_graph`

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py` — add two nudge constants; add `soft_budget`/`hard_budget` params to `make_agent_node`; insert the bind-time check.
- Modify: `packages/ziro-core/src/ziro/graph/graph.py` — `build_graph` reads the two policy fields and passes them into `make_agent_node` (call ~line 461).
- Test: `tests/test_tool_round_budget.py`

**Interfaces:**
- Consumes: `tool_round_count` (Task 2); `policy["soft_tool_round_budget"]` / `["hard_tool_round_budget"]` (Task 1).
- Produces: `make_agent_node(..., soft_budget: int | None = None, hard_budget: int | None = None)`. Below soft → all tools bound, no note. At/above soft (and below hard) → tools bound + advisory note in system prompt. At/above hard → `bind_tools([])` + a stronger note.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_tool_round_budget.py` (reuses the `_make_node` pattern from `tests/test_nodes.py` — inline a local copy so this file is self-contained):

```python
from unittest.mock import MagicMock

from langgraph.store.memory import InMemoryStore

from ziro.tools.registry import ToolRegistry


def _make_node(soft=None, hard=None):
    from ziro.core.agent_profiles import get_agent_profile
    import ziro.graph.nodes as nodes_mod

    store = InMemoryStore()
    fake_llm = MagicMock()
    fake_llm.bind_tools.return_value = fake_llm
    fake_llm.with_retry.return_value = fake_llm
    fake_llm.invoke.return_value = MagicMock(content="done", tool_calls=None,
                                             response_metadata={"finish_reason": "stop"})
    node = nodes_mod.make_agent_node(
        fake_llm, ToolRegistry(), [], [], store,
        profile=get_agent_profile("default"),
        soft_budget=soft, hard_budget=hard,
    )
    return node, fake_llm


def _turn_with_rounds(k):
    msgs = [HumanMessage(content="go")]
    for i in range(k):
        msgs.append(_ai_tool(f"t{i}"))
        msgs.append(ToolMessage(content="ok", tool_call_id=f"t{i}"))
    return {"messages": msgs, "active_tools": []}


def test_below_soft_binds_tools_no_note(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    node, llm = _make_node(soft=3, hard=5)
    node(_turn_with_rounds(1), {"configurable": {"user_id": "u"}})
    bound = llm.bind_tools.call_args[0][0]
    assert bound != []  # tools still bound
    sys_txt = llm.invoke.call_args[0][0][0].content
    assert "tool-call" not in sys_txt.lower()


def test_at_hard_binds_empty_tools(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    node, llm = _make_node(soft=3, hard=5)
    node(_turn_with_rounds(5), {"configurable": {"user_id": "u"}})
    bound = llm.bind_tools.call_args[0][0]
    assert bound == []  # no tools offered → model must answer
    sys_txt = llm.invoke.call_args[0][0][0].content
    assert "budget reached" in sys_txt.lower()


def test_both_none_is_noop(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    node, llm = _make_node(soft=None, hard=None)
    node(_turn_with_rounds(50), {"configurable": {"user_id": "u"}})
    bound = llm.bind_tools.call_args[0][0]
    assert bound == []  # empty ONLY because this node has no core/meta tools;
    # the point: no note injected.
    sys_txt = llm.invoke.call_args[0][0][0].content
    assert "budget" not in sys_txt.lower()
```

Note: `test_both_none_is_noop` binds `[]` because the fixture passes no core/meta tools — the real assertion is "no budget note", proving the guard was skipped.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_tool_round_budget.py -v`
Expected: FAIL — `make_agent_node` has no `soft_budget`/`hard_budget` params (`TypeError`).

- [ ] **Step 3: Add nudge constants**

In `packages/ziro-core/src/ziro/graph/nodes.py`, near the other module constants (top of file):

```python
_SOFT_BUDGET_NUDGE = (
    "\n\n## Tool-call budget\n"
    "You have made {n} tool-call rounds this turn. Wrap up and give the user "
    "your final answer now unless another tool call is truly necessary.\n"
)
_HARD_BUDGET_NUDGE = (
    "\n\n## Tool-call budget\n"
    "Tool-call budget reached ({n} rounds). No further tools are available "
    "this turn — respond now with your best answer from what you already have.\n"
)
```

- [ ] **Step 4: Add params + bind-time enforcement**

In `make_agent_node`'s signature add the two params:

```python
def make_agent_node(
    llm,
    registry: ToolRegistry,
    core_tools: list,
    meta_tools: list,
    store: BaseStore,
    profile=None,
    runner=None,
    modes_config=None,
    soft_budget: int | None = None,
    hard_budget: int | None = None,
):
```

Inside `agent_node`, replace the block that builds `tools` and binds them (currently around `tools = core_tools + meta_tools + active` … `llm_with_tools = llm.bind_tools(tools)`) so the budget is applied between them:

```python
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
```

Leave the existing observability logging + `llm_with_tools = llm.bind_tools(tools)` line as-is (they now see the possibly-emptied `tools`).

Then append the note to the assembled prompt. Just before `system = SystemMessage(content=prompt)` (~line 368):

```python
        if _budget_note:
            prompt = prompt + _budget_note

        system = SystemMessage(content=prompt)
```

- [ ] **Step 5: Wire through `build_graph`**

In `packages/ziro-core/src/ziro/graph/graph.py`, the `make_agent_node(...)` call (~line 461):

```python
    agent_node = make_agent_node(
        llm, registry, core_tools, meta_tools, store, profile, runner=runner,
        modes_config=modes_config,
        soft_budget=policy.get("soft_tool_round_budget"),
        hard_budget=policy.get("hard_tool_round_budget"),
    )
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `pytest tests/test_tool_round_budget.py -v`
Expected: PASS (all).

- [ ] **Step 7: Regression — existing node + router tests still green**

Run: `pytest tests/test_nodes.py tests/test_graph_router.py -q`
Expected: PASS (no regressions from the new params, which default `None`).

- [ ] **Step 8: Commit**

```bash
git add packages/ziro-core/src/ziro/graph/nodes.py packages/ziro-core/src/ziro/graph/graph.py tests/test_tool_round_budget.py
git commit -m "feat(tool-budget): enforce soft/hard tool-round budget in make_agent_node

Hard budget binds no tools (forces a final answer); soft budget appends an
advisory system-prompt note with tools still bound. Wired from tool_policy
through build_graph. Both None → no-op.

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 4: Turn the budget on for the default agent + document

**Files:**
- Modify: `packages/ziro-core/src/ziro/agents/default/tool_policy.yaml`
- Test: `tests/test_tool_round_budget.py`

**Interfaces:**
- Consumes: the config keys from Task 1.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_tool_round_budget.py`:

```python
def test_default_agent_ships_budgets():
    from ziro.core.agent_profiles import get_agent_profile

    pol = get_agent_profile("default").load_tool_policy()
    assert pol["soft_tool_round_budget"] == 40
    assert pol["hard_tool_round_budget"] == 60
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_tool_round_budget.py::test_default_agent_ships_budgets -v`
Expected: FAIL (`None != 40`).

- [ ] **Step 3: Add the values to the default agent policy**

Append to `packages/ziro-core/src/ziro/agents/default/tool_policy.yaml` (after `denylist: []`):

```yaml

# Per-turn tool-round budget (see docs/superpowers/specs/2026-07-18-tool-round-budget-design.md).
# A "round" = one agent turn that calls tools. Soft: at/after this many rounds,
# the agent is nudged to wrap up (tools stay available). Hard: at/after this
# many, no tools are offered so it MUST answer — a backstop against a runaway
# loop (e.g. minimax-m3 thrashing a cosmetic fix, langfuse session test-139).
# Set either to null to disable that tier. 40/60 is generous for a chat turn
# yet still stops an unattended loop.
soft_tool_round_budget: 40
hard_tool_round_budget: 60
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_tool_round_budget.py::test_default_agent_ships_budgets -v`
Expected: PASS.

- [ ] **Step 5: Full-file regression**

Run: `pytest tests/test_tool_round_budget.py tests/test_nodes.py tests/test_agent_profiles.py -q`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/agents/default/tool_policy.yaml tests/test_tool_round_budget.py
git commit -m "feat(tool-budget): ship 40/60 tool-round budget on the default agent

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Self-Review

**Spec coverage:**
- Two `tool_policy.yaml` fields, default null → Task 1. ✓
- Round counting since last user message, skip nudges, fan-out = 1 → Task 2. ✓
- Soft = nudge + tools bound; hard = bind [] → Task 3. ✓
- Wired via `build_graph` from policy → Task 3, Step 5. ✓
- Both null = no-op → Task 3, `test_both_none_is_noop`. ✓
- Empty-reply fallback backstops a blank hard-forced answer → existing behavior, unchanged (noted in spec; no new code needed). ✓
- Default agent gets values → Task 4 (added per user request, beyond the original spec which left shipped agents off). ✓
- `hard <= soft` logs, doesn't raise → Task 3, Step 4. ✓

**Placeholder scan:** none — every step carries real code/commands.

**Type consistency:** `tool_round_count(msgs) -> int`, `make_agent_node(..., soft_budget, hard_budget)`, `_SOFT_BUDGET_NUDGE`/`_HARD_BUDGET_NUDGE`, policy keys `soft_tool_round_budget`/`hard_tool_round_budget` — used identically across Tasks 1–4. ✓

## Out of scope (this plan)
- Mode-badge repaint bug (`[PLAN]` after plan approval) — separate task.
- Cross-turn / token-based budgets.
