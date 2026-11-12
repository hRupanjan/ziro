"""Tests for conversation compaction (app/compaction)."""

import pytest
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    RemoveMessage,
    ToolMessage,
)

from ziro.compaction import node as node_mod
from ziro.compaction.models import CompactionConfig
from ziro.compaction.node import make_compaction_node, pick_split
from ziro.compaction.window import (
    DEFAULT_RESERVED_OUTPUT,
    resolve_context_window,
    resolve_output_budget,
    resolve_tool_message_cap,
    target_tokens,
    trigger_tokens,
    usable_input_budget,
)
from ziro.llm.providers.openrouter import catalog as model_specs_mod
from ziro.llm.providers.openrouter.catalog import ModelSpec


# --------------------------------------------------------------------------- #
# Deterministic token counter: 1 token per character of text content. Patched
# into the node module so split/threshold behaviour is reproducible offline.
# --------------------------------------------------------------------------- #
def _char_count(messages, model):
    if isinstance(messages, str):
        return len(messages)
    total = 0
    for m in messages:
        c = m.content
        total += len(c if isinstance(c, str) else str(c))
    return total


def _char_request(system, schema_bytes, messages, model):
    return len(system) + (schema_bytes // 4) + _char_count(messages, model)


@pytest.fixture(autouse=True)
def _patch_counter(monkeypatch):
    monkeypatch.setattr(node_mod, "count_tokens", _char_count)
    monkeypatch.setattr(node_mod, "count_request_tokens", _char_request)


@pytest.fixture(autouse=True)
def _no_network_catalog(monkeypatch):
    """Pin the model catalog to empty so budget math never hits OpenRouter.

    Per-test stubbing (``_seed_catalog``) overrides this when a spec is needed.
    """
    monkeypatch.setattr(model_specs_mod, "_CATALOG", {})


def _seed_catalog(monkeypatch, **specs):
    """Install fake ModelSpecs keyed by model id for the duration of a test."""
    catalog = {
        mid: ModelSpec(
            id=mid,
            context_length=s.get("context_length"),
            max_completion_tokens=s.get("max_completion_tokens"),
            supported_parameters=frozenset(s.get("supported_parameters", [])),
        )
        for mid, s in specs.items()
    }
    monkeypatch.setattr(model_specs_mod, "_CATALOG", catalog)


def _msgs(spec):
    """Build messages from compact specs. Each id is its index."""
    out = []
    for i, (kind, text) in enumerate(spec):
        if kind == "h":
            out.append(HumanMessage(content=text, id=str(i)))
        elif kind == "a":
            out.append(AIMessage(content=text, id=str(i)))
        elif kind == "atc":  # AIMessage with a tool call
            out.append(
                AIMessage(
                    content=text,
                    id=str(i),
                    tool_calls=[{"name": "t", "args": {}, "id": f"call{i}"}],
                )
            )
        elif kind == "t":
            out.append(ToolMessage(content=text, id=str(i), tool_call_id=f"call{i-1}"))
    return out


# --------------------------------------------------------------------------- #
# CompactionConfig band validation
# --------------------------------------------------------------------------- #
def test_band_validator_rejects_inverted_band():
    with pytest.raises(ValueError):
        CompactionConfig(trigger_pct=0.5, target_pct=0.75)


def test_band_validator_rejects_equal_band():
    with pytest.raises(ValueError):
        CompactionConfig(trigger_pct=0.6, target_pct=0.6)


def test_band_validator_accepts_valid_band():
    cfg = CompactionConfig(trigger_pct=0.8, target_pct=0.4)
    assert cfg.trigger_pct == 0.8


# --------------------------------------------------------------------------- #
# Window + budget math
# --------------------------------------------------------------------------- #
def test_resolve_window_uses_override():
    cfg = CompactionConfig(model_context_window=12345)
    assert resolve_context_window("any/model", cfg) == 12345


def test_resolve_window_falls_back_to_default(monkeypatch):
    # Force the OpenRouter lookup to return nothing → default.
    monkeypatch.setattr(
        "ziro.compaction.window._lookup_openrouter_window",
        lambda model, provider=None: None,
    )
    cfg = CompactionConfig(default_context_window=9000)
    assert resolve_context_window("any/model", cfg) == 9000


def test_usable_input_budget_subtracts_output_and_headroom():
    cfg = CompactionConfig(reserved_output_tokens=1000, schema_headroom_pct=0.10)
    # 10000 - 1000 - ceil(10000*0.10)=1000 → 8000
    assert usable_input_budget(10000, cfg) == 8000


def test_trigger_and_target_tokens():
    cfg = CompactionConfig(
        reserved_output_tokens=0,
        schema_headroom_pct=0.0,
        trigger_pct=0.75,
        target_pct=0.50,
    )
    assert trigger_tokens(1000, cfg) == 750
    assert target_tokens(1000, cfg) == 500


def test_absolute_trigger_cap_clamps():
    cfg = CompactionConfig(
        reserved_output_tokens=0,
        schema_headroom_pct=0.0,
        trigger_pct=0.75,
        absolute_trigger_cap=300,
    )
    # pct budget = 750, capped to 300
    assert trigger_tokens(1000, cfg) == 300
    # The target follows the cap (300 * 0.5/0.75); at the window percentage (500)
    # it sat above the trigger and compaction could never drop anything.
    assert target_tokens(1000, cfg) == 200


# --------------------------------------------------------------------------- #
# Output-budget resolution (max_completion_tokens driven)
# --------------------------------------------------------------------------- #
def test_output_budget_explicit_unknown_model():
    cfg = CompactionConfig(reserved_output_tokens=3000)
    assert resolve_output_budget(None, cfg) == 3000


def test_output_budget_explicit_clamped_to_model_cap(monkeypatch):
    _seed_catalog(monkeypatch, m={"max_completion_tokens": 2000})
    cfg = CompactionConfig(reserved_output_tokens=9000)
    # explicit asks 9000 but the model only allows 2000 → clamp down.
    assert resolve_output_budget("m", cfg) == 2000


def test_output_budget_auto_from_model_capped_by_ceiling(monkeypatch):
    _seed_catalog(monkeypatch, big={"max_completion_tokens": 65535})
    cfg = CompactionConfig(reserved_output_tokens=None, auto_output_ceiling=8192)
    # auto: min(model 65535, ceiling 8192) = 8192
    assert resolve_output_budget("big", cfg) == 8192


def test_output_budget_auto_small_model_below_ceiling(monkeypatch):
    _seed_catalog(monkeypatch, small={"max_completion_tokens": 4096})
    cfg = CompactionConfig(reserved_output_tokens=None, auto_output_ceiling=8192)
    assert resolve_output_budget("small", cfg) == 4096


def test_output_budget_default_ceiling_leaves_a_reasoning_model_room(monkeypatch):
    _seed_catalog(monkeypatch, r={"max_completion_tokens": 393216, "context_length": 1048576})
    # 8192 left DeepSeek V4.1 Flash nothing to answer with after it reasoned
    assert resolve_output_budget("r", CompactionConfig()) == 32768


def test_output_budget_auto_never_takes_more_than_a_quarter_of_the_window(monkeypatch):
    _seed_catalog(monkeypatch, small={"max_completion_tokens": 65535, "context_length": 32768})
    assert resolve_output_budget("small", CompactionConfig()) == 8192
    explicit = CompactionConfig(reserved_output_tokens=20000)  # an explicit value is the user's call
    assert resolve_output_budget("small", explicit) == 20000


def test_output_budget_auto_unknown_model_falls_back():
    cfg = CompactionConfig(reserved_output_tokens=None)
    assert resolve_output_budget("ghost", cfg) == DEFAULT_RESERVED_OUTPUT


def test_usable_budget_uses_model_when_auto(monkeypatch):
    _seed_catalog(monkeypatch, m={"max_completion_tokens": 4096})
    cfg = CompactionConfig(reserved_output_tokens=None, schema_headroom_pct=0.0,
                           auto_output_ceiling=8192)
    # window 10000 - reserved 4096 (auto from model) - 0 headroom = 5904
    assert usable_input_budget(10000, cfg, "m") == 5904


# --------------------------------------------------------------------------- #
# Per-model tool-message cap
# --------------------------------------------------------------------------- #
def test_tool_cap_min_of_fixed_and_pct():
    # usable budget = 10000 - 0 - 0 = 10000; pct 0.15 → 1500 < fixed 4000.
    cfg = CompactionConfig(reserved_output_tokens=0, schema_headroom_pct=0.0,
                           max_tool_message_tokens=4000, max_tool_message_pct=0.15)
    assert resolve_tool_message_cap(10000, cfg) == 1500


def test_tool_cap_fixed_only_when_pct_unset():
    cfg = CompactionConfig(max_tool_message_tokens=4000, max_tool_message_pct=None)
    assert resolve_tool_message_cap(1_000_000, cfg) == 4000


def test_tool_cap_none_when_both_off():
    cfg = CompactionConfig(max_tool_message_tokens=None, max_tool_message_pct=None)
    assert resolve_tool_message_cap(10000, cfg) is None


def test_tool_cap_pct_invalid_rejected():
    with pytest.raises(ValueError):
        CompactionConfig(max_tool_message_pct=1.5)


# --------------------------------------------------------------------------- #
# pick_split
# --------------------------------------------------------------------------- #
def test_pick_split_keeps_recent_min():
    msgs = _msgs([("h", "x" * 10)] * 10)
    cfg = CompactionConfig(keep_recent_min=4)
    # target tiny → wants to drop everything, but must keep >= 4
    split = pick_split(msgs, cfg, target=1, model="m")
    assert len(msgs) - split == 4


def test_pick_split_drops_minimum_to_reach_target():
    # 10 human messages, 10 chars each = 100 total. target=50 → keep last 5.
    msgs = _msgs([("h", "x" * 10)] * 10)
    cfg = CompactionConfig(keep_recent_min=1)
    split = pick_split(msgs, cfg, target=50, model="m")
    assert split == 5  # drop 5, keep 5 (=50 tokens)


def test_pick_split_returns_zero_when_nothing_droppable():
    msgs = _msgs([("h", "x" * 10)] * 3)
    cfg = CompactionConfig(keep_recent_min=6)  # more than available
    assert pick_split(msgs, cfg, target=1, model="m") == 0


def test_pick_split_never_orphans_tool_message():
    # h, atc, t, h, h, h, h  → a naive split at index 2 would keep ToolMessage
    # (index 2) without its parent AIMessage (index 1). Snap must move earlier.
    spec = [("h", "a"), ("atc", "b"), ("t", "c")] + [("h", "d")] * 6
    msgs = _msgs(spec)
    cfg = CompactionConfig(keep_recent_min=1)
    split = pick_split(msgs, cfg, target=2, model="m")
    # First kept message must never be a ToolMessage.
    if split < len(msgs):
        assert msgs[split].type != "tool"
    # Last dropped message must never be an AIMessage with pending tool_calls.
    if split > 0:
        assert not getattr(msgs[split - 1], "tool_calls", None)


# --------------------------------------------------------------------------- #
# Compaction node mechanics
# --------------------------------------------------------------------------- #
def _stub_summarizer(existing, dropped):
    return (existing + " | " if existing else "") + f"summary-of-{len(dropped)}"


def _node(cfg, summarizer=_stub_summarizer, window=1000):
    return make_compaction_node(
        summarizer, cfg, model="m", window=window, schema_bytes_fn=lambda a: 0
    )


def firing_compaction_fixture(runner=None):
    """(node, state, cfg) for a compaction that always fires: a tiny window floors the budget to 0,
    so any request trips the trigger and ``pick_split`` drops down to ``keep_recent_min``.
    The caller pins the model catalog empty (``_no_network_catalog``)."""
    from langchain_core.messages import AIMessage, HumanMessage

    node = make_compaction_node(
        None, CompactionConfig(enabled=True, keep_recent_min=1, strategy="trim"), model="test/model",
        window=50, schema_bytes_fn=lambda a: 0, runner=runner)
    state = {"messages": [HumanMessage(content="a" * 400, id="m1"), AIMessage(content="b" * 400, id="m2"),
                          HumanMessage(content="c" * 400, id="m3")]}
    return node, state, {"configurable": {"thread_id": "t1", "user_id": "u", "agent_id": "a"}}


def test_node_disabled_is_noop():
    cfg = CompactionConfig(enabled=False, model_context_window=1000)
    out = _node(cfg)({"messages": _msgs([("h", "x" * 999)] * 5)}, {})
    assert out == {}


def test_node_defers_mid_tool_cycle():
    cfg = CompactionConfig(model_context_window=1000)
    spec = [("h", "x" * 400)] * 5 + [("atc", "pending")]
    out = _node(cfg)({"messages": _msgs(spec)}, {})
    assert out == {}


def test_node_under_threshold_is_noop():
    cfg = CompactionConfig(
        model_context_window=10000, reserved_output_tokens=0, schema_headroom_pct=0.0
    )
    out = _node(cfg, window=10000)({"messages": _msgs([("h", "tiny")] * 3)}, {})
    assert out == {}


def test_node_over_threshold_drops_and_summarizes():
    cfg = CompactionConfig(
        model_context_window=1000,
        reserved_output_tokens=0,
        schema_headroom_pct=0.0,
        trigger_pct=0.75,
        target_pct=0.50,
        keep_recent_min=2,
    )
    # 10 messages * 100 chars = 1000 tokens > trigger 750.
    msgs = _msgs([("h", "x" * 100)] * 10)
    out = _node(cfg)({"messages": msgs, "running_summary": ""}, {})
    removals = [m for m in out["messages"] if isinstance(m, RemoveMessage)]
    assert len(removals) > 0
    assert out["running_summary"].startswith("summary-of-")
    assert out["last_compaction_index"] == len(removals)


def test_node_summarizer_failure_falls_back_to_trim():
    def boom(existing, dropped):
        raise RuntimeError("summary model down")

    cfg = CompactionConfig(
        model_context_window=1000,
        reserved_output_tokens=0,
        schema_headroom_pct=0.0,
        keep_recent_min=2,
    )
    msgs = _msgs([("h", "x" * 100)] * 10)
    out = _node(cfg, summarizer=boom)({"messages": msgs, "running_summary": "prev"}, {})
    # Turn still succeeds: removals emitted, summary unchanged (trim fallback).
    assert any(isinstance(m, RemoveMessage) for m in out["messages"])
    assert out["running_summary"] == "prev"


def test_node_running_summary_folds():
    cfg = CompactionConfig(
        model_context_window=1000,
        reserved_output_tokens=0,
        schema_headroom_pct=0.0,
        keep_recent_min=2,
    )
    msgs = _msgs([("h", "x" * 100)] * 10)
    out = _node(cfg)({"messages": msgs, "running_summary": "EARLIER"}, {})
    assert out["running_summary"].startswith("EARLIER | summary-of-")


def test_node_trim_strategy_drops_without_summary():
    cfg = CompactionConfig(
        model_context_window=1000,
        reserved_output_tokens=0,
        schema_headroom_pct=0.0,
        keep_recent_min=2,
        strategy="trim",
    )
    msgs = _msgs([("h", "x" * 100)] * 10)
    # strategy=trim → summarizer ignored; build node with no summarizer.
    node = make_compaction_node(
        None, cfg, model="m", window=1000, schema_bytes_fn=lambda a: 0
    )
    out = node({"messages": msgs, "running_summary": ""}, {})
    assert any(isinstance(m, RemoveMessage) for m in out["messages"])
    assert out["running_summary"] == ""


def test_cap_tool_text_truncates_oversized_output():
    from ziro.graph.nodes import _cap_tool_text

    text = "y" * 100
    capped = _cap_tool_text(text, max_tokens=5)  # 5 tokens → 20 char cap
    assert capped.startswith("y" * 20)
    assert "truncated" in capped
    assert "max_tool_message_tokens=5" in capped


def test_cap_tool_text_passes_small_output_and_disabled():
    from ziro.graph.nodes import _cap_tool_text

    assert _cap_tool_text("small", max_tokens=100) == "small"  # under cap → verbatim
    assert _cap_tool_text("x" * 1000, max_tokens=None) == "x" * 1000  # disabled → verbatim
    assert _cap_tool_text("x" * 1000, max_tokens=0) == "x" * 1000  # 0/None both disable


def test_node_base_system_tokens_counted_in_trigger():
    """The fixed persona/system-prompt cost must count toward the trigger.

    Two identical message sets: with a large ``base_system_tokens`` the request
    crosses the trigger and compacts; with zero it stays a no-op. Guards the
    'count the whole request' contract — the system prompt is the largest fixed
    component and omitting it makes the trigger fire late (overflow risk).
    """
    cfg = CompactionConfig(
        model_context_window=1000,
        reserved_output_tokens=0,
        schema_headroom_pct=0.0,
        trigger_pct=0.75,
        target_pct=0.50,
        keep_recent_min=2,
    )
    # 5 msgs * 100 chars = 500 tokens — well under trigger 750 on its own.
    msgs = _msgs([("h", "x" * 100)] * 5)

    no_base = make_compaction_node(
        _stub_summarizer, cfg, model="m", window=1000,
        schema_bytes_fn=lambda a: 0, base_system_tokens=0,
    )
    assert no_base({"messages": msgs, "running_summary": ""}, {}) == {}

    with_base = make_compaction_node(
        _stub_summarizer, cfg, model="m", window=1000,
        schema_bytes_fn=lambda a: 0, base_system_tokens=400,
    )
    out = with_base({"messages": msgs, "running_summary": ""}, {})
    # 400 + 500 = 900 > trigger 750 → must fire.
    assert any(isinstance(m, RemoveMessage) for m in out["messages"])


def test_node_no_orphan_with_interleaved_tools():
    cfg = CompactionConfig(
        model_context_window=1000,
        reserved_output_tokens=0,
        schema_headroom_pct=0.0,
        keep_recent_min=2,
    )
    # Interleaved tool cycles straddling the likely split point. 15 msgs *
    # 100 chars = 1500 tokens > trigger 750, so compaction definitely fires.
    spec = []
    for _ in range(5):
        spec += [("h", "x" * 100), ("atc", "y" * 100), ("t", "z" * 100)]
    msgs = _msgs(spec)
    out = _node(cfg)({"messages": msgs, "running_summary": ""}, {})
    assert "messages" in out  # node fired
    assert out["context_reset"] is True
    dropped_ids = {m.id for m in out["messages"] if isinstance(m, RemoveMessage)}
    kept = [m for m in msgs if m.id not in dropped_ids]
    # No kept ToolMessage may precede its parent: first kept is not a tool msg.
    if kept:
        assert kept[0].type != "tool"
    # Every kept ToolMessage has its parent AIMessage (immediately before) kept.
    kept_ids = {m.id for m in kept}
    for m in kept:
        if m.type == "tool":
            parent_idx = int(m.id) - 1
            assert str(parent_idx) in kept_ids


def test_count_tokens_builds_no_client_for_non_gpt_models(monkeypatch):
    """Counting must not construct ChatOpenAI (SSL + httpx clients, ~0.5 s) for
    models it can't apply the chat formula to anyway: strings go straight to
    tiktoken, message lists to the chars/4 count."""
    from langchain_core.messages import HumanMessage

    import ziro.compaction.tokenizer as tk

    def boom(model):
        raise AssertionError(f"built a ChatOpenAI to count for {model}")

    monkeypatch.setattr(tk, "_openai_counter", boom)
    model = "deepseek/deepseek-v4.1-flash"
    assert tk.count_tokens("hello world", model) == 2  # cl100k, not chars/4 (3)
    assert tk.count_tokens([HumanMessage("abcdefgh")], model) == 2  # 8 chars / 4


# --------------------------------------------------------------------------- #
# Mid-turn compaction (docs/planning/31): one long coding turn must be able to
# compact its own earlier tool rounds, and must keep the request verbatim.
# --------------------------------------------------------------------------- #
def _long_turn(rounds=10):
    spec = [("h", "fix all twenty modules")]
    for _ in range(rounds):
        spec += [("atc", "x" * 40), ("t", "y" * 60)]
    return _msgs(spec)


def _mid_cfg():
    return CompactionConfig(model_context_window=1000, reserved_output_tokens=0,
                            schema_headroom_pct=0.0, trigger_pct=0.75, target_pct=0.50,
                            keep_recent_min=2)


def test_mid_turn_compaction_keeps_the_request_and_never_orphans():
    msgs = _long_turn()  # 1 human + 10 rounds x 100 chars > trigger 750
    node = _node(_mid_cfg())
    assert node.needs_compaction({"messages": msgs}) is True
    out = node({"messages": msgs, "running_summary": ""}, {})
    dropped = {m.id for m in out["messages"] if isinstance(m, RemoveMessage)}
    assert dropped and "0" not in dropped  # the human request (id 0) is pinned
    kept = [m for m in msgs if m.id not in dropped]
    assert kept[0].type == "human"
    # Every kept tool result still has its parent call (no orphan either way).
    kept_ids = {m.id for m in kept}
    for i, m in enumerate(msgs):
        if m.type == "tool" and m.id in kept_ids:
            assert msgs[i - 1].id in kept_ids
        if getattr(m, "tool_calls", None) and m.id in kept_ids and i + 1 < len(msgs):
            assert msgs[i + 1].id in kept_ids


def test_needs_compaction_false_under_trigger_or_mid_call():
    node = _node(_mid_cfg())
    assert node.needs_compaction({"messages": _long_turn(2)}) is False
    pending = _long_turn() + _msgs([("atc", "pending")])
    assert node.needs_compaction({"messages": pending}) is False


def test_pick_split_counts_the_pinned_message():
    msgs = _msgs([("h", "x" * 50)] + [("a", "y" * 10)] * 10)
    cfg = CompactionConfig(keep_recent_min=1)
    # Without the pin, keeping the last 5 (=50) meets target 60; with the 50-char
    # pinned request also kept, only the last 1 (=10) fits.
    assert pick_split(msgs, cfg, target=60, model="m") == 5
    assert pick_split(msgs, cfg, target=60, model="m", pinned=0) == 10


def test_summary_never_carries_the_step_limit_notice():
    """Review S3 on PR #124: the notice is kept out of the model input, and the
    compaction summary is the other route into the prompt."""
    from ziro.compaction.summarizer import _render_transcript
    from ziro.graph.state import STEP_LIMIT_NOTICE_PREFIX

    msgs = [HumanMessage(content="fix all", id="h"),
            AIMessage(content="I stopped at the step limit for one turn", id=f"{STEP_LIMIT_NOTICE_PREFIX}1"),
            HumanMessage(content="continue", id="h2")]
    out = _render_transcript(msgs)
    assert "step limit" not in out and "fix all" in out and "continue" in out
