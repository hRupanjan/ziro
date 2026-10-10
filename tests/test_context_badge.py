"""Tests for F16 — Context Progress Bar.

Offline (no LLM / network): the window denominator is pinned via
``WINDOW`` so ``resolve_context_window`` never hits OpenRouter.

Covered:
- ``resolve_budget_gauge`` math + parity with ``trigger_tokens`` (load-bearing).
- ``BudgetGauge`` properties incl. the zero-budget guard.
- ``read_total_tokens`` extraction shapes + footer-parity.
- ``ContextBadge`` hidden-until-known / shown-with-count-and-tooltip behavior,
  no-re-tokenize.
"""

from __future__ import annotations

import pytest

from ziro.compaction.models import CompactionConfig
from ziro.compaction.window import (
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
    from ziro_cli.tui.widgets import read_total_tokens

    assert read_total_tokens({"usage": {"total_tokens": 100}}) == 100
    assert read_total_tokens({"token_usage": {"total": 200}}) == 200
    assert read_total_tokens({"usage_metadata": {"total_tokens": 300}}) == 300
    assert read_total_tokens({"total_tokens": 400}) == 400
    assert read_total_tokens({"usage": 500}) == 500


def test_read_total_tokens_absent_is_none():
    from ziro_cli.tui.widgets import read_total_tokens

    assert read_total_tokens({}) is None
    assert read_total_tokens("not a dict") is None
    # a k=v-only usage dict (no total) → None for the badge (footer keeps the string)
    assert read_total_tokens({"usage": {"prompt": 5, "completion": 3}}) is None


def test_read_total_tokens_extracts_numeric_total():
    # read_total_tokens is the single numerator source for the ContextBadge (the
    # footer no longer shows tokens). Verify each accepted usage shape.
    from ziro_cli.tui.widgets import read_total_tokens

    for values, expected in (
        ({"usage": {"total_tokens": 42}}, 42),
        ({"token_usage": {"total": 7}}, 7),
        ({"usage_metadata": {"total_tokens": 9}}, 9),
        ({"total_tokens": 11}, 11),
    ):
        assert read_total_tokens(values) == expected


# ===========================================================================
# ContextBadge widget — hidden/shown + no-re-tokenize
# ===========================================================================


def _badge():
    from ziro_cli.tui.widgets import ContextBadge

    b = ContextBadge()
    b.configure(model="m", cfg=_cfg())
    return b


def test_badge_hidden_below_usage():
    b = _badge()
    b.update_usage(None)
    assert b.display is False


def test_badge_shown_with_count_and_tooltip():
    b = _badge()
    usable = usable_input_budget(WINDOW, _cfg(), "m")
    b.update_usage(int(usable * 0.55))
    assert b.display is True
    assert "/" in b.last_text
    assert "%" in str(b.tooltip)


def test_badge_usage_absent_hides():
    b = _badge()
    b.update_usage(None)
    assert b.display is False


def test_badge_no_config_hides():
    from ziro_cli.tui.widgets import ContextBadge

    b = ContextBadge()  # not configured
    b.update_usage(5000)
    assert b.display is False


def test_badge_does_not_retokenize(monkeypatch):
    import ziro.compaction.tokenizer as tok

    def boom(*a, **k):
        raise AssertionError("ContextBadge must not call count_request_tokens")

    monkeypatch.setattr(tok, "count_request_tokens", boom)
    b = _badge()
    usable = usable_input_budget(WINDOW, _cfg(), "m")
    b.update_usage(int(usable * 0.80))  # would raise if it re-tokenized
    assert b.display is True


# ===========================================================================
# TUI integration — mounted badge, follows model switch
# ===========================================================================


def _usable() -> int:
    return usable_input_budget(WINDOW, _cfg(), "m")


async def test_badge_mounted_hidden_initially():
    async def body():
        from tests.test_tui import _FakeRunner
        from ziro_cli.tui.app import ZiroTUI
        from ziro_cli.tui.widgets import ContextBadge

        app = ZiroTUI(_FakeRunner())
        async with app.run_test() as pilot:
            await pilot.pause()
            badge = app.query_one(ContextBadge)
            assert badge.display is False

    await body()


async def test_badge_shows_at_known_usage():
    async def body():
        from tests.test_tui import _FakeRunner
        from ziro_cli.tui.app import ZiroTUI
        from ziro_cli.tui.widgets import ContextBadge

        app = ZiroTUI(_FakeRunner())
        async with app.run_test() as pilot:
            await pilot.pause()
            badge = app.query_one(ContextBadge)

            app._on_event({
                "type": "state",
                "values": {"usage": {"total_tokens": int(_usable() * 0.30)}},
            })
            await pilot.pause()
            assert badge.display is True
            assert "/" in badge.last_text

    await body()


async def test_badge_follows_model_switch():
    async def body():
        from tests.test_tui import _FakeRunner
        from ziro_cli.tui.app import ZiroTUI
        from ziro_cli.tui.widgets import ContextBadge

        runner = _FakeRunner()
        app = ZiroTUI(runner)
        async with app.run_test() as pilot:
            await pilot.pause()
            badge = app.query_one(ContextBadge)
            # Switch model then refresh — the badge is reconfigured with the session.
            await runner.switch_model("other/model")
            app._refresh_footer()
            await pilot.pause()
            assert badge._model == "other/model"

    await body()
