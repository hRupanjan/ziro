# Context Progress Bar Plan

> Plan **16** · Track **E** · **Wave 5** · Hard deps: none · Size: **S/M**
> Soft (rendered, never blocking): [`12-cli-revamp.md`](12-cli-revamp.md) (F12 TUI,
> shipped — this plan adds one read-only widget to its layout and one line to its
> stream sink). No graph topology, no `AgentState`, no compaction-policy change.
> Roadmap card: [`../../ROADMAP.md`](../../ROADMAP.md) **F16** (Track E, Wave 5).

## Context

DeepAgent already knows, with precision, *when* it is going to compact a thread. The
compaction node runs once per turn at a clean boundary and fires when the whole
request crosses a model-aware high-water mark computed in
[`app/compaction/window.py`](../../app/compaction/window.py): the request is
measured against `trigger_tokens(window, cfg, model)`
([`window.py:113`](../../app/compaction/window.py)), itself a fraction
(`cfg.trigger_pct`, default `0.75`) of `usable_input_budget(window, cfg, model)`
([`window.py:104`](../../app/compaction/window.py)) — the window minus the reserved
output and schema headroom. The window itself is resolved per model by
`resolve_context_window(model, cfg)` ([`window.py:41`](../../app/compaction/window.py)),
which prefers the OpenRouter `/models` catalog and falls back to
`cfg.default_context_window`. In other words, the denominator and the trip-line are
**already a single, tested source of truth** that the agent loop honours every turn.

What the user cannot see is *how close* a thread is to that line. The TUI's
[`StatusFooter`](../../app/tui/widgets.py) (`StatusFooter`,
[`widgets.py:318-364`](../../app/tui/widgets.py)) already surfaces an **absolute**
token figure: `update_usage(values)` reads the stream's `values` payload through
`_read_usage`, which tolerates the `usage` / `token_usage` / `usage_metadata` shapes
and pulls `total_tokens` ([`widgets.py:347-364`](../../app/tui/widgets.py)). That
number is informative but contextless — "tokens: 41213" tells a user nothing about
whether they are at 20% or 90% of the budget, and nothing about the compaction
trip-line. The footer is a *counter*, not a *gauge*.

### The enabling observation

**The gauge needs no new data and no new tokenizing.** The numerator already flows
through the exact stream event the footer reads (`{"type": "state", "values": ...}`
in [`app/tui/app.py:506-520`](../../app/tui/app.py)); the denominator and the
trip-line already exist as pure functions in `window.py`. F16 is therefore a
**presentation feature**: take the token total the footer already extracts, divide
it by `usable_input_budget(...)` from the *same* module compaction consults, and
paint a docked corner bar that ramps toward `trigger_pct`. Because both the meter
and the real compaction node call `usable_input_budget` / `trigger_tokens` with the
same `(window, cfg, model)`, the bar can never disagree with when compaction
actually fires — the single-source-of-truth invariant is structural, not a value we
copy and risk drifting.

This mirrors how F12 itself was built: the TUI did not re-invent the resume loop,
it *read* the state the graph already produced. F16 does not re-invent token
accounting; it *reads* the count the stream already carries and the budget math the
compaction layer already owns.

## Goals / Non-Goals

**Goals**

1. A live **context-usage meter** docked **bottom-right** of the TUI that is
   **hidden below 50%** of the usable input budget and **appears at/above 50%**,
   color-ramping amber → red as usage approaches `trigger_pct`.
2. Drive the meter from the **same** budget math compaction uses
   (`usable_input_budget` / `trigger_tokens` in
   [`app/compaction/window.py`](../../app/compaction/window.py)), so the bar's
   trip-line marker and the moment compaction fires are the same number by
   construction.
3. **Reuse the already-counted request tokens** — read the total the footer's
   `_read_usage` already extracts from each stream `values` tick; never re-tokenize
   the transcript per render.
4. A small **budget-resolver seam** the TUI can call to get `(used_pct, trigger_pct,
   usable_budget)` for the active model + compaction config, *without* changing
   compaction topology or `CompactionConfig`.
5. **Resize-safe** docked-corner layout (the meter must not overlap the footer or
   the side pane on a narrow terminal).
6. Decide and document how the meter **reconciles with the footer** (the footer
   keeps the absolute count; the meter shows the percentage of budget — they
   complement, they do not duplicate).

**Non-Goals**

- **No `AgentState` change.** The meter is a pure reader of stream `values`,
  exactly like the footer and side pane (F12's read-only discipline).
- **No graph / compaction-policy change.** `app/graph/graph.py`, the compaction node
  ([`app/compaction/node.py`](../../app/compaction/node.py)), and `CompactionConfig`
  ([`app/compaction/models.py`](../../app/compaction/models.py)) are untouched. F16
  only *reads* `window.py`'s pure functions.
- **No per-tick re-tokenizing.** The bar must not call `count_request_tokens`
  ([`tokenizer.py:70`](../../app/compaction/tokenizer.py)) on every render — that is
  the compaction node's job, once per turn. The meter consumes the cheap usage total
  the stream already carries.
- **No REPL / headless surface.** This is a TUI widget. The plain `rich` REPL and
  the `-p` headless path are unchanged (no docked corner exists there).
- **No cost meter.** Token-budget percentage only; dollar cost is out of scope.

## Key abstractions

Two pieces. A tiny **budget-resolver** function that turns "the token count the
stream reported" into "the fraction of the usable budget, plus the trip-line", and a
**`ContextMeter`** widget that paints it docked bottom-right and hides itself below
the reveal threshold.

### The budget resolver (`app/compaction/window.py` — additive)

The meter needs the denominator (`usable_input_budget`) and the trip-line fraction
(`trigger_pct`) for the *active model + the agent's compaction config*. Both inputs
already exist; the only new thing is a single convenience function that bundles them
so the TUI never reaches across into compaction internals. It lives **in
`window.py`** precisely so it shares the file (and therefore the resolution order)
with the real trigger — there is no second copy of the math.

```python
# app/compaction/window.py  (new, additive — sits beside trigger_tokens at :113)

from dataclasses import dataclass


@dataclass(frozen=True)
class BudgetGauge:
    """A read-only snapshot of where a turn sits relative to the compaction line.

    Everything here is derived from the SAME functions the compaction node uses, so
    the meter and the real trigger can never disagree.
    """
    used: int            # tokens currently in the request (from stream usage)
    usable: int          # usable_input_budget(window, cfg, model)
    trigger: int         # trigger_tokens(window, cfg, model) — the compaction line
    window: int          # resolved context window for the active model

    @property
    def used_pct(self) -> float:
        """Fraction of the usable input budget consumed (0.0–…; may exceed 1.0)."""
        return self.used / self.usable if self.usable > 0 else 0.0

    @property
    def trigger_pct(self) -> float:
        """The compaction line as a fraction of the usable budget (== cfg.trigger_pct
        unless absolute_trigger_cap is in play)."""
        return self.trigger / self.usable if self.usable > 0 else 0.0


def resolve_budget_gauge(
    used_tokens: int, model: str | None, cfg: CompactionConfig
) -> BudgetGauge:
    """Bundle the meter's denominator + trip-line for `used_tokens`.

    Pure + cheap: one window resolution (cached after first lookup via
    model_specs) + arithmetic. NO tokenizing — `used_tokens` is supplied by the
    caller (the stream's usage total). Safe to call once per stream tick.
    """
    window = resolve_context_window(model or "", cfg)
    usable = usable_input_budget(window, cfg, model)
    trigger = trigger_tokens(window, cfg, model)
    return BudgetGauge(used=used_tokens, usable=usable, trigger=trigger, window=window)
```

> Why a function and not inline TUI math: `resolve_context_window`
> ([`window.py:41`](../../app/compaction/window.py)) has a three-step resolution
> order (explicit override → OpenRouter lookup → default) and `usable_input_budget`
> ([`window.py:104`](../../app/compaction/window.py)) subtracts the reserved output
> and `schema_headroom_pct`. Re-deriving any of that in the TUI would be the drift
> the README warns about. `resolve_budget_gauge` keeps every byte of that logic in
> the file compaction already trusts; the TUI passes a count and reads back a
> percentage.

### `ContextMeter` widget (`app/tui/widgets.py`)

A read-only `Static` (no `ProgressBar` dependency — a single composed Unicode bar
gives us the trip-line marker and color-ramp control that `ProgressBar` does not).
It hides itself below the reveal threshold, docks bottom-right via the stylesheet,
and color-ramps amber → red as `used_pct → trigger_pct`. It reads the active theme
exactly like the other widgets (`active()` from
[`app/tui/theme.py`](../../app/tui/theme.py)), so a `/theme` switch recolors it for
free.

```python
# app/tui/widgets.py  (new widget, joins TranscriptLog/SidePane/StatusFooter)

from app.compaction.models import CompactionConfig
from app.compaction.window import BudgetGauge, resolve_budget_gauge
from app.tui.theme import active


class ContextMeter(Static):
    """Bottom-right context-usage gauge. Hidden under REVEAL_PCT of the usable
    input budget; revealed at/above it, ramping amber→red toward the compaction
    trigger. Read-only: it paints a count the stream already produced against the
    budget math the compaction layer already owns."""

    #: Below this fraction of the usable budget the meter is hidden entirely.
    REVEAL_PCT = 0.50
    #: Rendered bar width in cells (kept small so the docked corner is resize-safe).
    WIDTH = 14

    last_text: str = ""  # exposed for tests/inspection (matches the other widgets)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._cfg: CompactionConfig | None = None
        self._model: str | None = None

    def on_mount(self) -> None:
        self.display = False  # nothing to show until usage is known and >= 50%

    def configure(self, *, model: str | None, cfg: CompactionConfig) -> None:
        """Bind the active model + the agent's compaction config (called on mount and
        on every /agent or /model switch, so the denominator tracks the session)."""
        self._model = model
        self._cfg = cfg

    def update_usage(self, used_tokens: int | None) -> None:
        """Recompute + repaint from a usage total (or hide if usage is unknown).

        `used_tokens` is the figure StatusFooter._read_usage already extracted — we
        do NOT re-tokenize. Cheap enough to call on every stream `values` tick."""
        if used_tokens is None or self._cfg is None:
            self.display = False
            return
        gauge = resolve_budget_gauge(used_tokens, self._model, self._cfg)
        if gauge.used_pct < self.REVEAL_PCT:
            self.display = False
            return
        self.display = True
        self._set(self._render(gauge))

    def _set(self, text: str) -> None:
        self.last_text = text
        self.update(text)

    def _render(self, g: BudgetGauge) -> str:
        p = active()
        # Color ramp: amber from REVEAL_PCT, hot-amber as it nears the trigger, error
        # red once at/over the trigger line. The compaction line is `trigger_pct`.
        ratio = g.used_pct
        if ratio >= g.trigger_pct:
            color = p.error
        elif ratio >= g.trigger_pct * 0.85:
            color = p.primary       # hot amber: about to compact
        else:
            color = p.secondary     # steel→amber band: comfortably below the line
        filled = min(self.WIDTH, round(ratio * self.WIDTH))
        # Mark the trigger cell so the user can SEE the compaction line on the bar.
        trig_cell = min(self.WIDTH - 1, round(g.trigger_pct * self.WIDTH))
        cells = []
        for i in range(self.WIDTH):
            ch = "▏" if i == trig_cell else ("█" if i < filled else "░")
            cells.append(ch)
        bar = "".join(cells)
        pct = round(ratio * 100)
        return f"[{color}]▕{bar}▏ {pct}%[/{color}]"
```

> The `▕…▏ NN%` shape matches the prompt's sketch; the trip-line cell (`▏`) makes the
> compaction line *visible on the bar itself*, not just implied by the color ramp.
> `WIDTH = 14` keeps the corner footprint tiny so it survives a narrow terminal (see
> Risks → resize). `REVEAL_PCT` and `WIDTH` are class constants — trivially tunable,
> trivially testable.

## Architecture

No graph edges change; no `AgentState` field is added. F16 adds **one widget** to
the existing F12 layout and **one call** to the existing stream sink. The data path
is the path that already feeds the footer.

```
   graph.astream(stream_mode=["messages","values"])        (UNCHANGED — F12)
            │
            ▼  ("values", full_state)  →  runner on_event sink
   app/tui/app.py :: _on_event(ev)            (app.py:506-520)
            │  ev["type"] == "state"
            ├─────────────► StatusFooter.update_usage(values)      (existing: absolute count)
            │                       └─ _read_usage(values) → total_tokens   (widgets.py:347)
            └─────────────► ContextMeter.update_usage(total)       (NEW: % of budget)
                                    │
                                    ▼
                       resolve_budget_gauge(total, model, cfg)     (window.py — NEW, additive)
                          = resolve_context_window  (window.py:41)
                          + usable_input_budget     (window.py:104)   ← SAME math the
                          + trigger_tokens          (window.py:113)     compaction node uses
                                    │
                                    ▼
                       used_pct < 50% ? ── hide ──┐
                          else                    │
                       paint ▕███░░▏ NN% (amber→red), trigger cell marked
                                    │             │
                                    ▼             ▼
                          dock bottom-right (styles.tcss)   (resize-safe; offset above footer)

   Compaction node (UNCHANGED): request > trigger_tokens(window,cfg,model) → compact
                                 (the meter's red line IS this same number)
```

The single new coupling is that the meter and the compaction node both call the
same three `window.py` functions with the same `(window, cfg, model)`. That is the
whole correctness story: the bar's red threshold is `trigger_tokens` computed
exactly as the node computes it.

The stream usage total is the **same figure** the footer already shows. Extract it
once (the footer's `_read_usage` is already a static method — see Integration) and
hand the same integer to both the footer and the meter, so they can never disagree
on the numerator.

## File-level changes

```
app/compaction/window.py   # CHANGED — add BudgetGauge dataclass + resolve_budget_gauge()
app/tui/widgets.py         # CHANGED — add ContextMeter; expose _read_usage as a reusable helper
app/tui/app.py             # CHANGED — mount ContextMeter; configure() on mount + on switch; feed it in _on_event
app/tui/styles.tcss        # CHANGED — #context-meter dock bottom-right, offset above the footer
tests/test_context_meter.py    # NEW — gauge math + reveal threshold + ramp + parity-with-trigger
tests/test_tui.py          # CHANGED — snapshot: meter hidden < 50%, visible >= 50%
```

### `app/compaction/window.py`

Add `BudgetGauge` + `resolve_budget_gauge` (sketched above) directly beneath
`trigger_tokens` ([`window.py:113`](../../app/compaction/window.py)). Pure, offline,
no new import beyond `dataclasses`. It reuses `resolve_context_window`
([`:41`](../../app/compaction/window.py)), `usable_input_budget`
([`:104`](../../app/compaction/window.py)), and `trigger_tokens`
([`:113`](../../app/compaction/window.py)) verbatim — this is the single-source-of-
truth guarantee made concrete.

### `app/tui/widgets.py`

1. Add the `ContextMeter(Static)` widget (sketched above).
2. Promote the footer's usage extraction to a **shared** helper so the meter reuses
   the exact same parsing (no second copy of the `usage` / `token_usage` /
   `usage_metadata` → `total_tokens` logic at
   [`widgets.py:347-364`](../../app/tui/widgets.py)):

```python
# app/tui/widgets.py — lift the body of StatusFooter._read_usage into a module
# function, then have BOTH the footer and the meter call it.

def read_total_tokens(values: dict) -> int | None:
    """Extract the total-token count from a stream `values` payload, tolerant of the
    usage / token_usage / usage_metadata shapes. Single source of the numerator for
    the footer (absolute) and the ContextMeter (% of budget)."""
    if not isinstance(values, dict):
        return None
    for key in ("usage", "token_usage", "usage_metadata"):
        u = values.get(key)
        if isinstance(u, dict):
            total = u.get("total_tokens") or u.get("total")
            if total is not None:
                return int(total)
        if isinstance(u, int):
            return u
    total = values.get("total_tokens")
    return int(total) if total is not None else None


class StatusFooter(Static):
    ...
    @staticmethod
    def _read_usage(values: dict) -> Any:
        # Preserve the footer's existing string-fallback behaviour for non-numeric
        # usage dicts; delegate the numeric extraction to read_total_tokens.
        total = read_total_tokens(values)
        if total is not None:
            return total
        # ... existing "k=v" join fallback for dict-shaped usage with no total ...
```

> The footer keeps its richer string fallback (it prints `k=v` pairs when there is
> no `total_tokens`); the meter only acts on a real integer total (it cannot draw a
> percentage from a `k=v` string), so `read_total_tokens` returns `None` in that
> case and the meter simply stays hidden — fail-safe.

### `app/tui/app.py`

Three touch points, all tiny:

1. **Compose** — yield the meter inside the main column (it docks via CSS, so its
   position in the tree only needs to be on-screen):

```python
# app/tui/app.py :: compose() — add beside the footer (app.py:108-122)
        ...
            yield SidePane(id="side")
        yield StatusFooter(id="footer")
        yield ContextMeter(id="context-meter")   # NEW — docks bottom-right via CSS
```

2. **Configure on mount + on every switch** — bind the active model + the agent's
   compaction config so the denominator tracks the session. `_refresh_footer`
   ([`app.py:166-174`](../../app/tui/app.py)) already runs on mount and after every
   `/agent` / `/model` switch, so it is the natural home:

```python
# app/tui/app.py :: _refresh_footer() — extend (app.py:166-174)
    def _refresh_footer(self) -> None:
        agent = self.runner.profile.agent_id
        model = self.runner.active_model or "env default"
        self.query_one(HeaderBar).set_session(agent=agent, model=model)
        self.query_one(StatusFooter).set_session(
            agent=agent, thread=self.runner.thread_id, model=model,
        )
        # F16: re-bind the meter's denominator to the (possibly new) model + config.
        self.query_one(ContextMeter).configure(
            model=self.runner.active_model,
            cfg=self.runner.profile.load_compaction_config(),
        )
```

> `self.runner.active_model` and `self.runner.profile.load_compaction_config()` are
> already exposed on `TurnRunner` ([`app/cli/runner.py:100,131`](../../app/cli/runner.py)),
> so no runner change is needed. After a `/model` switch the runner updates
> `active_model` ([`runner.py:192`](../../app/cli/runner.py)) and `_refresh_footer`
> reconfigures the meter with it — the budget denominator follows the live model.

3. **Feed it from the stream sink** — one line in `_on_event`
   ([`app.py:506-520`](../../app/tui/app.py)), extracting the total *once* and
   handing it to both widgets:

```python
# app/tui/app.py :: _on_event() — the state branch (app.py:515-520)
        elif kind == "state":
            values = ev.get("values") or {}
            self.query_one(SidePane).update_state(
                values.get("todos", []), values.get("active_tools", [])
            )
            self.query_one(StatusFooter).update_usage(values)
            # F16: same numerator, shown as % of the usable budget.
            from app.tui.widgets import read_total_tokens
            self.query_one(ContextMeter).update_usage(read_total_tokens(values))
```

Import `ContextMeter` alongside the other widgets at the top of `app.py`
([`app.py:28-35`](../../app/tui/app.py)).

### `app/tui/styles.tcss`

Dock the meter bottom-right, **offset one row above the footer** so the two never
overlap, and keep it `auto`-width so a short bar does not reserve dead space. The
footer already docks bottom at height 1 ([`styles.tcss:60-66`](../../app/tui/styles.tcss));
the meter docks bottom too but is layered above it with an `offset` and a fixed
width that fits inside the main column without colliding with the `#side` pane
(width 32, [`styles.tcss:52-58`](../../app/tui/styles.tcss)):

```css
/* F16: context-usage gauge — bottom-right, one row above the footer. Hidden by the
   widget (display:none) until usage >= REVEAL_PCT, so it costs nothing when idle. */
#context-meter {
    dock: bottom;
    layer: overlay;          /* float above the transcript, not in the column flow */
    offset: 0 -1;            /* lift one row so the docked footer stays visible */
    width: auto;             /* only as wide as "▕███░░▏ NN%" needs */
    height: 1;
    align-horizontal: right; /* bottom-RIGHT */
    padding: 0 2;
    background: transparent;  /* sit over the transcript without a panel block */
}
```

> Using `layer: overlay` + `offset: 0 -1` keeps the meter visually pinned to the
> bottom-right without stealing a row from the transcript or fighting the docked
> footer; `width: auto` + a 14-cell bar means even an 80-column terminal has room
> beside the 32-wide side pane. See Risks → resize for the narrow-terminal path.

## Config examples

F16 adds **no new config file and no new `CompactionConfig` field.** The reveal
threshold (`REVEAL_PCT = 0.50`) and bar width (`WIDTH = 14`) are widget constants,
and the trip-line is read straight from the agent's existing
`compaction_policy.yaml`. The meter simply *visualises* what that file already
declares:

```yaml
# app/agents/<id>/compaction_policy.yaml  (EXISTING — F16 reads, never writes)
enabled: true
trigger_pct: 0.75      # the meter's RED line is exactly this fraction
target_pct: 0.50
schema_headroom_pct: 0.05
# model_context_window: 200000   # if set, the meter's denominator uses it verbatim
default_context_window: 32000    # the meter's fallback denominator when offline
```

The mapping is deliberately one-to-one:

| `compaction_policy.yaml` field | Effect on the meter |
|---|---|
| `trigger_pct` | The red trip-line cell + the ratio at which the bar turns `error` red. |
| `model_context_window` / `default_context_window` | The denominator (via `resolve_context_window`). |
| `reserved_output_tokens` / `schema_headroom_pct` | Shrink the *usable* denominator (via `usable_input_budget`), so the meter reflects real headroom, not the raw window. |
| `enabled: false` | Compaction never fires — the meter still shows usage % (informational), but its red line marks a threshold that will not trigger a drop. (See Risks.) |

## Integration points

| Where | File:line (current) | Change |
|---|---|---|
| Budget denominator | [`app/compaction/window.py:104`](../../app/compaction/window.py) (`usable_input_budget`) | **Reused** by `resolve_budget_gauge`; no change to the function. |
| Compaction trip-line | [`app/compaction/window.py:113`](../../app/compaction/window.py) (`trigger_tokens`) | **Reused** by `resolve_budget_gauge`; this is the same number the node trips on. |
| Window resolution | [`app/compaction/window.py:41`](../../app/compaction/window.py) (`resolve_context_window`) | **Reused** verbatim (override → OpenRouter → default). |
| New resolver | [`app/compaction/window.py`](../../app/compaction/window.py) (after `:118`) | **Added** — `BudgetGauge` + `resolve_budget_gauge`. |
| Usage extraction | [`app/tui/widgets.py:347-364`](../../app/tui/widgets.py) (`StatusFooter._read_usage`) | **Refactored** — numeric path lifted into module-level `read_total_tokens`; footer keeps its string fallback. |
| New widget | [`app/tui/widgets.py`](../../app/tui/widgets.py) | **Added** — `ContextMeter(Static)`. |
| Stream sink | [`app/tui/app.py:515-520`](../../app/tui/app.py) (`_on_event` state branch) | **+2 lines** — feed `read_total_tokens(values)` to the meter. |
| Session binding | [`app/tui/app.py:166-174`](../../app/tui/app.py) (`_refresh_footer`) | **+1 call** — `ContextMeter.configure(model, cfg)` on mount + every switch. |
| Compose | [`app/tui/app.py:108-122`](../../app/tui/app.py) (`compose`) | **+1 yield** — `ContextMeter(id="context-meter")`. |
| Runner exposure | [`app/cli/runner.py:100,131`](../../app/cli/runner.py) (`active_model`, `load_compaction_config`) | **Reused** — already public on `TurnRunner`; no change. |
| Theme | [`app/tui/theme.py`](../../app/tui/theme.py) (`active()` palette) | **Reused** — the meter reads `active().primary/secondary/error`, so `/theme` recolors it. |
| Layout | [`app/tui/styles.tcss:52-66`](../../app/tui/styles.tcss) (`#side`, `#footer`) | **+1 rule** — `#context-meter` docked bottom-right, layered above the footer. |
| `AgentState` | [`app/graph/state.py`](../../app/graph/state.py) | **No change** — no field, no reducer. |
| Graph topology | [`app/graph/graph.py`](../../app/graph/graph.py) | **No change.** |

## Risks

| Risk | Mitigation |
|------|-----------|
| **Token-count drift vs. the real trigger** — the bar shows "almost there" but compaction fires earlier/later (or vice-versa). | **Single source of truth, structural.** `resolve_budget_gauge` calls the *same* `resolve_context_window` / `usable_input_budget` / `trigger_tokens` ([`window.py:41,104,113`](../../app/compaction/window.py)) the compaction node calls, with the same `(window, cfg, model)`. A parity test asserts the meter's `trigger` equals `trigger_tokens(...)` for several configs. The only residual gap is numerator *source*: the node trips on `count_request_tokens` ([`tokenizer.py:70`](../../app/compaction/tokenizer.py)) computed for the *next* request, while the meter shows the *last reported* usage total — these differ by one turn's growth. The bar is therefore a faithful *trailing* indicator; we accept and document that one-turn lag (it can never claim 100% while compaction has not yet considered the request). |
| **Per-tick recompute cost** | `resolve_budget_gauge` does **zero** tokenizing — it consumes the usage total the stream already carries and does one cached window lookup (`model_specs` caches the OpenRouter catalog once per process, [`window.py:36-38`](../../app/compaction/window.py)) + arithmetic. Safe on every `values` tick; the heavy `count_request_tokens` path is never on the render hot path. |
| **Terminal-resize layout** — the docked corner overlaps the footer or the 32-wide side pane on a narrow terminal. | `width: auto` + a 14-cell bar (`WIDTH`) keeps the footprint ~22 cells, which fits beside the side pane down to ~60 columns; `layer: overlay` + `offset: 0 -1` floats it one row above the docked footer so they never share a cell. A snapshot test at a narrow width guards regressions. If a terminal is pathologically narrow the meter overlays the transcript tail harmlessly (transparent background, one row) rather than corrupting the footer. |
| **Usage metadata absent / non-numeric** — some models/streams omit `total_tokens`. | `read_total_tokens` returns `None`; `ContextMeter.update_usage(None)` hides the meter (fail-safe). The footer's richer string fallback is unaffected. No crash, no misleading bar. |
| **Footer/meter duplication confusion** | **They complement, by design.** The footer keeps the **absolute** count (`tokens: 41213`); the meter shows the **percentage of the usable budget** with the compaction line marked. Documented in the widget docstrings and `/help`. The meter does not supersede the footer number — a power user wants both the raw figure and the gauge. |
| **`enabled: false` makes the red line meaningless** — compaction is off, so the trip-line will not fire. | The meter still informs (how full the window is), which is useful regardless. We optionally dim the trip-line marker when `cfg.enabled` is false (a one-line check in `_render`) so the bar reads as "informational, no auto-compaction" — deferred polish, noted not required. |
| **`absolute_trigger_cap` skews `trigger_pct`** | `trigger_tokens` already folds in `absolute_trigger_cap` ([`window.py:116-118`](../../app/compaction/window.py)); because the gauge derives `trigger_pct` from the *returned* `trigger` value (not from `cfg.trigger_pct` directly), the marked line tracks the *effective* cap automatically. |

## Acceptance criteria

1. **Hidden below 50%.** With a usage total under `REVEAL_PCT` of
   `usable_input_budget(...)`, the `ContextMeter` has `display = False` and paints
   nothing — no bottom-right artefact.
2. **Revealed at/above 50%.** Crossing 50% sets `display = True` and renders
   `▕…▏ NN%` docked **bottom-right**, above the footer, without overlapping the
   footer or the side pane.
3. **Tracks toward the trigger.** As the usage total grows, the filled cells and the
   `NN%` increase; the bar color ramps `secondary → primary → error` as
   `used_pct → trigger_pct`, and the trip-line cell is marked at `trigger_pct`.
4. **Matches when compaction fires.** The meter's `trigger` equals
   `trigger_tokens(window, cfg, model)` for the active model/config (parity test),
   so the red line is the real compaction line — they cannot disagree.
5. **No re-tokenizing.** The render path calls `resolve_budget_gauge` (arithmetic +
   cached window lookup) only; `count_request_tokens` is never invoked by the meter
   (asserted by a spy/monkeypatch in the test).
6. **Resize-safe.** At a narrow width the meter stays in the bottom-right corner and
   does not corrupt the footer (snapshot test at ~70 columns).
7. **Follows the session.** After a `/model` or `/agent` switch the meter's
   denominator reflects the new model/config (its `configure(...)` ran in
   `_refresh_footer`).
8. **No state/graph change.** `git diff` touches no file under `app/graph/`;
   `AgentState` is unchanged; `CompactionConfig` is unchanged; `mypy .` is clean and
   the existing compaction + TUI suites pass.

## Testing

`tests/test_context_meter.py` (logic; offline, no LLM, no network — `model_specs`
window lookup is monkeypatched or the config sets `model_context_window`) +
additions to `tests/test_tui.py` (snapshot):

- **Gauge math (`resolve_budget_gauge`).** For a config with a fixed
  `model_context_window`, `usable` equals `usable_input_budget(window, cfg, model)`
  and `trigger` equals `trigger_tokens(window, cfg, model)` exactly; `used_pct` and
  `trigger_pct` compute correctly; `usable == 0` yields `0.0` (no ZeroDivision).
- **Parity with the real trigger (the load-bearing test).** Across several
  `(trigger_pct, reserved_output_tokens, schema_headroom_pct, default_context_window)`
  combinations, `resolve_budget_gauge(...).trigger == trigger_tokens(window, cfg, model)`
  — proving the bar's red line is the compaction line.
- **Reveal threshold.** `update_usage(total)` with `used_pct` at 0.49 → `display
  False`; at 0.50 and 0.90 → `display True` with increasing `NN%`.
- **Color ramp + trip-line cell.** Below `trigger_pct*0.85` → `secondary`; in the
  hot band → `primary`; at/over `trigger_pct` → `error`; the trip-line cell index is
  `round(trigger_pct * WIDTH)`.
- **No re-tokenize.** Monkeypatch `app.compaction.tokenizer.count_request_tokens`
  to raise; `update_usage` still renders (proving the meter never calls it).
- **Usage-absent fail-safe.** `read_total_tokens({})` is `None`;
  `update_usage(None)` hides the meter; a `k=v`-only usage dict still leaves the
  meter hidden while the footer's string fallback is unaffected.
- **`read_total_tokens` parity.** It extracts the same integer the footer's
  `_read_usage` returned for `usage` / `token_usage` / `usage_metadata` /
  bare-`total_tokens` shapes (the refactor preserves behaviour).
- **TUI snapshot (`pytest-textual-snapshot`).** (a) initial layout — meter hidden;
  (b) after a stubbed `values` event at 30% — meter still hidden; (c) at 80% — meter
  visible bottom-right with the bar + `80%`; (d) narrow-width snapshot — meter does
  not overlap the footer.
- **Switch-follows.** After `runner.switch_model(...)` + `_refresh_footer`, the
  meter's bound config/model reflect the new session (denominator changes).
- **No-regression.** `mypy .` clean; existing compaction (`window.py` /
  `tokenizer.py`) and `test_tui.py` suites pass unchanged; `git diff` shows no edit
  under `app/graph/` and none to `CompactionConfig`.

## Phased task checklist

- [ ] **Phase 1 — Expose the budget math (offline, no UI).**
  - [ ] `app/compaction/window.py` — add `BudgetGauge` (dataclass with `used_pct`
        / `trigger_pct`) + `resolve_budget_gauge(used_tokens, model, cfg)` beneath
        `trigger_tokens` ([`window.py:113`](../../app/compaction/window.py)),
        reusing `resolve_context_window` / `usable_input_budget` / `trigger_tokens`.
  - [ ] `tests/test_context_meter.py` — gauge math + the **parity-with-`trigger_tokens`**
        test. `mypy .` clean.

- [ ] **Phase 2 — `ContextMeter` widget + styles.**
  - [ ] `app/tui/widgets.py` — add `ContextMeter(Static)` (reveal threshold, ramp,
        trip-line cell, theme-aware via `active()`); lift the numeric usage parse
        into module-level `read_total_tokens` and have `StatusFooter._read_usage`
        delegate to it.
  - [ ] `app/tui/styles.tcss` — `#context-meter` docked bottom-right
        (`layer: overlay`, `offset: 0 -1`, `width: auto`, `align-horizontal: right`).
  - [ ] Widget unit tests — reveal threshold, color ramp, no-re-tokenize spy,
        usage-absent fail-safe.

- [ ] **Phase 3 — Wire to the TUI stream events.**
  - [ ] `app/tui/app.py` — import + `yield ContextMeter(id="context-meter")` in
        `compose`; `configure(model, cfg)` in `_refresh_footer` (mount + every
        switch); feed `read_total_tokens(values)` to the meter in `_on_event`'s
        state branch.
  - [ ] Switch-follows test (denominator tracks `/model` / `/agent`).

- [ ] **Phase 4 — Snapshot tests + polish.**
  - [ ] `tests/test_tui.py` — snapshots: hidden < 50%, visible >= 50%, narrow-width
        resize-safe.
  - [ ] Optional: dim the trip-line marker when `cfg.enabled` is false; document the
        footer-vs-meter split (absolute vs %) in the widget docstrings + `/help`.
  - [ ] `mypy .` clean; full compaction + TUI suites green; manual smoke on Windows
        Terminal (fill a thread past 50% and watch the corner ramp to the red line).
```
