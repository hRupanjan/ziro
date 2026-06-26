"""Tests for F16 — Context Progress Bar.

Offline (no LLM / network): the window denominator is pinned via
``WINDOW`` so ``resolve_context_window`` never hits OpenRouter.

Covered:
- ``resolve_budget_gauge`` math + parity with ``trigger_tokens`` (load-bearing).
- ``BudgetGauge`` properties incl. the zero-budget guard.
- ``read_total_tokens`` extraction shapes + footer-parity.
- ``ContextMeter`` reveal threshold, color ramp, trip-line cell, no-re-tokenize,
  usage-absent fail-safe.
"""

from __future__ import annotations

import pytest

from app.compaction.models import CompactionConfig
from app.compaction.window import (
    BudgetGauge,
    resolve_budget_gauge,
    trigger_tokens,
    usable_input_budget,
)


WINDOW = 10000


def _cfg(**kw: object) -> CompactionConfig:
    base: dict[str, object] = dict(
        model_context_window=WINDOW, reserved_output_tokens=1000,
        schema_headroom_pct=0.05, trigger_pct=0.75, target_pct=0.50,
    )
    base.update(kw)
    return CompactionConfig.model_validate(base)


# ===========================================================================
# resolve_budget_gauge — math + parity
# ===========================================================================


def test_gauge_usable_and_trigger_match_window_functions():
    cfg = _cfg()
    g = resolve_budget_gauge(5000, "m", cfg)
    window = WINDOW
    assert g.window == window
    assert g.usable == usable_input_budget(window, cfg, "m")
    assert g.trigger == trigger_tokens(window, cfg, "m")
    assert g.used == 5000


@pytest.mark.parametrize(
    "kw",
    [
        dict(trigger_pct=0.75, reserved_output_tokens=1000, schema_headroom_pct=0.05),
        dict(trigger_pct=0.60, reserved_output_tokens=2000, schema_headroom_pct=0.10),
        dict(trigger_pct=0.90, reserved_output_tokens=512, schema_headroom_pct=0.0),
        dict(trigger_pct=0.80, reserved_output_tokens=4096, schema_headroom_pct=0.05,
             absolute_trigger_cap=3000),
    ],
)
def test_parity_with_real_trigger(kw):
    """The gauge's trigger IS trigger_tokens for the same (window, cfg, model)."""
    cfg = _cfg(**kw)
    window = WINDOW
    g = resolve_budget_gauge(1234, "m", cfg)
    assert g.trigger == trigger_tokens(window, cfg, "m")
    assert g.usable == usable_input_budget(window, cfg, "m")


def test_gauge_used_pct_and_trigger_pct():
    cfg = _cfg()
    window = WINDOW
    usable = usable_input_budget(window, cfg, "m")
    g = resolve_budget_gauge(usable // 2, "m", cfg)
    assert g.used_pct == pytest.approx(0.5, abs=0.01)
    # trigger_pct == cfg.trigger_pct (no absolute cap) within rounding.
    assert g.trigger_pct == pytest.approx(0.75, abs=0.01)


def test_gauge_zero_usable_no_zero_division():
    g = BudgetGauge(used=10, usable=0, trigger=0, window=0)
    assert g.used_pct == 0.0
    assert g.trigger_pct == 0.0


# ===========================================================================
# read_total_tokens — extraction parity
# ===========================================================================


def test_read_total_tokens_shapes():
    from app.tui.widgets import read_total_tokens

    assert read_total_tokens({"usage": {"total_tokens": 100}}) == 100
    assert read_total_tokens({"token_usage": {"total": 200}}) == 200
    assert read_total_tokens({"usage_metadata": {"total_tokens": 300}}) == 300
    assert read_total_tokens({"total_tokens": 400}) == 400
    assert read_total_tokens({"usage": 500}) == 500


def test_read_total_tokens_absent_is_none():
    from app.tui.widgets import read_total_tokens

    assert read_total_tokens({}) is None
    assert read_total_tokens("not a dict") is None
    # a k=v-only usage dict (no total) → None for the meter (footer keeps the string)
    assert read_total_tokens({"usage": {"prompt": 5, "completion": 3}}) is None


def test_read_total_tokens_matches_footer_numeric_path():
    from app.tui.widgets import StatusFooter, read_total_tokens

    for values in (
        {"usage": {"total_tokens": 42}},
        {"token_usage": {"total": 7}},
        {"usage_metadata": {"total_tokens": 9}},
        {"total_tokens": 11},
    ):
        assert StatusFooter._read_usage(values) == read_total_tokens(values)


# ===========================================================================
# ContextMeter widget — reveal / ramp / trip-line / fail-safe
# ===========================================================================


def _meter():
    from app.tui.widgets import ContextMeter

    m = ContextMeter()
    m.configure(model="m", cfg=_cfg())
    return m


def test_meter_hidden_below_reveal():
    m = _meter()
    usable = usable_input_budget(WINDOW, _cfg(), "m")
    m.update_usage(int(usable * 0.49))
    assert m.display is False


def test_meter_revealed_at_and_above_reveal():
    m = _meter()
    usable = usable_input_budget(WINDOW, _cfg(), "m")
    m.update_usage(int(usable * 0.50) + 1)
    assert m.display is True
    assert "%" in m.last_text


def test_meter_pct_increases_with_usage():
    m = _meter()
    usable = usable_input_budget(WINDOW, _cfg(), "m")
    m.update_usage(int(usable * 0.55))
    text_low = m.last_text
    m.update_usage(int(usable * 0.90))
    text_high = m.last_text
    # extract NN% from each
    import re

    pct_low = int(re.search(r"(\d+)%", text_low).group(1))
    pct_high = int(re.search(r"(\d+)%", text_high).group(1))
    assert pct_high > pct_low


def test_meter_color_ramp():
    from app.tui.theme import active

    m = _meter()
    cfg = _cfg()
    usable = usable_input_budget(WINDOW, cfg, "m")
    trigger = trigger_tokens(WINDOW, cfg, "m")
    p = active()

    # Comfortably below the line (just above reveal) → secondary.
    m.update_usage(int(usable * 0.55))
    assert p.secondary in m.last_text

    # At/over the trigger → error.
    m.update_usage(trigger + 10)
    assert p.error in m.last_text


def test_meter_trip_line_cell_marked():
    m = _meter()
    cfg = _cfg()
    usable = usable_input_budget(WINDOW, cfg, "m")
    m.update_usage(int(usable * 0.80))
    # the trip-line glyph is present in the rendered bar
    assert "▏" in m.last_text  # ▏ trip-line cell


def test_meter_usage_absent_hides():
    m = _meter()
    m.update_usage(None)
    assert m.display is False


def test_meter_no_config_hides():
    from app.tui.widgets import ContextMeter

    m = ContextMeter()  # not configured
    m.update_usage(5000)
    assert m.display is False


def test_meter_does_not_retokenize(monkeypatch):
    import app.compaction.tokenizer as tok

    def boom(*a, **k):
        raise AssertionError("ContextMeter must not call count_request_tokens")

    monkeypatch.setattr(tok, "count_request_tokens", boom)
    m = _meter()
    usable = usable_input_budget(WINDOW, _cfg(), "m")
    m.update_usage(int(usable * 0.80))  # would raise if it re-tokenized
    assert m.display is True


# ===========================================================================
# TUI integration — mounted meter, reveal via stream events, switch-follows
# ===========================================================================


def _usable() -> int:
    return usable_input_budget(WINDOW, _cfg(), "m")


async def test_meter_mounted_hidden_initially():
    async def body():
        from tests.test_tui import _FakeRunner
        from app.tui.app import DeepAgentTUI
        from app.tui.widgets import ContextMeter

        app = DeepAgentTUI(_FakeRunner())
        async with app.run_test() as pilot:
            await pilot.pause()
            meter = app.query_one(ContextMeter)
            assert meter.display is False

    await body()


async def test_meter_hidden_at_30pct_visible_at_80pct():
    async def body():
        from tests.test_tui import _FakeRunner
        from app.tui.app import DeepAgentTUI
        from app.tui.widgets import ContextMeter

        app = DeepAgentTUI(_FakeRunner())
        async with app.run_test() as pilot:
            await pilot.pause()
            meter = app.query_one(ContextMeter)

            # 30% of usable → hidden
            app._on_event({
                "type": "state",
                "values": {"usage": {"total_tokens": int(_usable() * 0.30)}},
            })
            await pilot.pause()
            assert meter.display is False

            # 80% of usable → visible with a bar
            app._on_event({
                "type": "state",
                "values": {"usage": {"total_tokens": int(_usable() * 0.80)}},
            })
            await pilot.pause()
            assert meter.display is True
            assert "%" in meter.last_text

    await body()


async def test_meter_follows_model_switch():
    async def body():
        from tests.test_tui import _FakeRunner
        from app.tui.app import DeepAgentTUI
        from app.tui.widgets import ContextMeter

        runner = _FakeRunner()
        app = DeepAgentTUI(runner)
        async with app.run_test() as pilot:
            await pilot.pause()
            meter = app.query_one(ContextMeter)
            # Switch model then refresh — the meter is reconfigured with the session.
            await runner.switch_model("other/model")
            app._refresh_footer()
            await pilot.pause()
            assert meter._model == "other/model"

    await body()
