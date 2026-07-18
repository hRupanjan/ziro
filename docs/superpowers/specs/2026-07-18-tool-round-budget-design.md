# Per-Turn Tool-Round Budget

**Date:** 2026-07-18
**Status:** design approved, pending spec review
**Branch:** feature/modes (stacked)

## Problem

A model can loop tool calls within a single user turn without ever
delivering a final answer. Observed in langfuse session `test-139`:
`minimax/minimax-m3`, asked for a Kolkata restaurant plan, generated a PDF
then thrashed on a cosmetic fix (₹ glyph → `Rs.`): render → verify → `sed` →
re-render → verify … Each step was a legitimate tool call, so nothing in the
existing loop stopped it. The turn only ended after a human manually nudged
"wrap up."

Existing guards do not cover this:
- **Empty-reply reprompt/fallback** (`graph.py`) fires only when an AI message
  has *no* tool calls *and* no visible text. A turn that keeps emitting tool
  calls never trips it.
- **`shell_loop_guard` / `verification_loop_guard`** (`hooks/guards.py`) key on
  repeated/failed *shell* signatures. A render→sed→render loop is neither a
  repeated identical command nor a failure signature, so it slips under both.

Two distinct usage contexts pull the fix in opposite directions:

- **Attended long coding** — a legitimate deep turn can do 50–100+ tool rounds
  (read → edit → test → fix → re-run). A low cap would nag constantly. Wants
  the guard **off or very high**.
- **Unattended / scheduled coding** (F13 background jobs, cron) — nobody is
  watching, so a runaway burns tokens indefinitely. A *soft* nudge cannot save
  this: the model ignores it (exactly the observed failure). Wants a **hard
  stop**.

One knob cannot serve both. The design ships two.

## Design

Two independent, optional thresholds in `tool_policy.yaml`, both **default
`null` (off)** — zero behavior change until an agent opts in. Enforced entirely
at **bind time inside `make_agent_node`**; the router and graph topology are
untouched.

### Config (`tool_policy.yaml`)

| Field | Type | Default | Meaning |
|---|---|---|---|
| `soft_tool_round_budget` | `int \| null` | `null` | At/after N tool rounds this turn, inject an ephemeral advisory nudge into the system prompt each further round. Tools stay bound — advisory only. |
| `hard_tool_round_budget` | `int \| null` | `null` | At/after M rounds (M ≫ N), bind **no** tools for the agent step, forcing a text answer. Guarantees termination. |

Rules:
- Both optional, both default off. A missing `tool_policy.yaml` → both `null`
  (`config.load_tool_policy` missing-file dict + `setdefault`s).
- `null`/`0`/negative → that tier disabled.
- If both set and `hard <= soft`, hard wins at its threshold (hard is checked
  first); no validation error — a misordered pair just means "hard only". (A
  one-line `logger.warning` notes the overlap; we do not raise.)
- Also defaulted in the `agent_md` branch of `AgentProfile.load_tool_policy`
  (subagents may declare them in frontmatter; absent → `null`).

Recommended settings (documentation, not enforced):
- Attended coding agent: both off, or `hard: 200` as a pure safety net.
- Background/queue agent: `soft: 40`, `hard: 60`.

### Counting a "round"

A **round** = one AI message carrying `tool_calls` (a parallel fan-out of 3
tools is **one** round). Counted **since the last real user message** in the
current turn, so the counter self-resets per turn with no persisted state —
same approach as the existing `_empty_reply_streak`.

New pure helper in `graph/nodes.py` (or a shared `graph/_turn.py`):

```python
def tool_round_count(msgs) -> int:
    """AI messages with tool_calls since the last real HumanMessage.
    Skips synthetic reprompt/budget nudges (additional_kwargs markers)."""
    n = 0
    for m in reversed(msgs):
        if getattr(m, "type", None) == "human":
            ak = getattr(m, "additional_kwargs", None) or {}
            if ak.get("reprompt_nudge") or ak.get("budget_nudge"):
                continue          # our injected nudge, not a real turn boundary
            break                 # real user message → turn boundary
        if getattr(m, "type", None) == "ai" and getattr(m, "tool_calls", None):
            n += 1
    return n
```

### Enforcement (`make_agent_node`)

`build_graph` reads `policy["soft_tool_round_budget"]` /
`["hard_tool_round_budget"]` and passes them to `make_agent_node`. Inside the
node, after the current `tools = core_tools + meta_tools + active` line and
before `llm.bind_tools(tools)`:

```python
rounds = tool_round_count(msgs)
budget_note = ""
if hard_budget and rounds >= hard_budget:
    tools = []                    # no tools offered → model must answer
    budget_note = _HARD_BUDGET_NUDGE.format(n=rounds)
elif soft_budget and rounds >= soft_budget:
    budget_note = _SOFT_BUDGET_NUDGE.format(n=rounds)
llm_with_tools = llm.bind_tools(tools)
```

`budget_note`, when non-empty, is appended as a labelled block to the system
prompt assembled later in the node (alongside persona / memories / project
instructions) — ephemeral, this invocation only, never written to state.

- **Soft:** tools stay bound; the model *may* ignore the nudge (accepted
  tradeoff — the user chose "nudge, still allow tools").
- **Hard:** `tools=[]` means the LLM is offered no tools, so its reply cannot
  contain `tool_calls`. It returns text → router's `final` path → END. If it
  returns a *blank* reasoning-only message, the **existing** empty-reply
  reprompt/fallback handles it (and since `rounds` is still ≥ hard on the
  reprompt loop, tools stay unbound → converges to the fallback message). No
  stranded `tool_calls`, because tools are removed *before* the model is asked,
  never after it has requested them.

Nudge text (final wording during implementation):
- `_SOFT_BUDGET_NUDGE`: "You have made {n} tool-call rounds this turn. Wrap up
  and give the user your final answer now unless another tool call is truly
  necessary."
- `_HARD_BUDGET_NUDGE`: "Tool-call budget reached ({n} rounds). No further tools
  are available this turn — respond now with your best answer from what you
  already have."

## Components touched

| File | Change |
|---|---|
| `ziro/core/config.py` | `load_tool_policy`: `setdefault` both fields to `None` in the missing-file dict and the parsed dict. |
| `ziro/core/agent_profiles.py` | `load_tool_policy` `agent_md` branch: include both keys (frontmatter → `None`). |
| `ziro/graph/nodes.py` | `tool_round_count` helper; two nudge constants; `make_agent_node` gains `soft_budget`/`hard_budget` params + the bind-time check. |
| `ziro/graph/graph.py` | `build_graph` reads the two policy fields, passes them to `make_agent_node`. |
| `docs/` + a shipped agent's `tool_policy.yaml` | Optional: document the fields; leave shipped agents off (or set the queue agent's hard budget). |

## Testing

- `tool_round_count`: 0 with no tool rounds; counts across a multi-round turn;
  resets after a real HumanMessage; skips `budget_nudge`/`reprompt_nudge`
  markers; parallel fan-out counts as 1.
- `make_agent_node` binding: below soft → all tools, no note; ≥ soft → tools
  intact + note present; ≥ hard → `bind_tools([])` and note present. (Assert on
  the tools passed to a fake `llm.bind_tools`.)
- Both `null` → byte-identical to today (no note, full tools) — the
  no-behavior-change guarantee.
- Integration: a scripted runner that keeps requesting a tool terminates within
  `hard + reprompt` steps instead of looping unbounded.

## Out of scope

- Cross-turn / whole-session budgets (this is per user turn only).
- Token-based budgets (round count is the chosen unit).
- The separate mode-badge repaint bug (`[PLAN]` not updating after plan
  approval) — tracked independently.
