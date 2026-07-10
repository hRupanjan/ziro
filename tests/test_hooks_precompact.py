"""Test for the F30 ``pre_compact`` hook fire-site in the compaction node.

Mirrors the fire pattern already proven in ``test_hooks_session_end.py``: a
Python-dotted-path hook registered on ``HookEvent.pre_compact``, run through a
real ``HookRunner``, and observed via a module-level sink function.
"""

from __future__ import annotations

import sys

from ziro.hooks.models import HookDecision, HookEvent


def test_make_compaction_node_accepts_runner_and_fires(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from ziro.compaction.models import CompactionConfig
    from ziro.compaction.node import make_compaction_node
    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.models import HooksConfig, HookSpec
    from ziro.llm.providers.openrouter import catalog as catalog_mod

    # Hermetic: pin the model catalog empty so the output-budget lookup inside
    # the node never reaches OpenRouter (mirrors tests/test_compaction.py).
    monkeypatch.setattr(catalog_mod, "_CATALOG", {})

    fired: list[tuple[str, int | None]] = []

    def note(ctx):
        fired.append((ctx.event.value, (ctx.tool_result or {}).get("drop_count")))
        return HookDecision.allow()

    setattr(sys.modules[__name__], "_note_precompact", note)
    runner = HookRunner(
        HookRegistry.from_config(
            HooksConfig(
                hooks=[
                    HookSpec(
                        name="pc",
                        event=HookEvent.pre_compact,
                        python=f"{__name__}:_note_precompact",
                    ),
                ]
            )
        )
    )

    # Force a guaranteed drop: a tiny window (50) makes the auto output
    # reservation (catalog-miss -> DEFAULT_RESERVED_OUTPUT=4096) alone exceed the
    # window, so usable_input_budget floors to 0 and trigger/target both become 0
    # -> any non-empty request trips the trigger and pick_split drops down to
    # keep_recent_min every time (real CompactionConfig defaults otherwise).
    cfg = CompactionConfig(enabled=True, keep_recent_min=1, strategy="trim")
    node = make_compaction_node(
        summarizer=None,
        cfg=cfg,
        model="test/model",
        window=50,
        schema_bytes_fn=lambda names: 0,
        store=None,
        runner=runner,
    )
    msgs = [
        HumanMessage(content="a" * 400, id="m1"),
        AIMessage(content="b" * 400, id="m2"),
        HumanMessage(content="c" * 400, id="m3"),
    ]
    node({"messages": msgs}, {"configurable": {"user_id": "u", "agent_id": "a"}})
    assert fired and fired[0][0] == "pre_compact"
    assert fired[0][1] is not None and fired[0][1] >= 1


def test_make_compaction_node_runner_none_default_unchanged():
    """``runner=None`` (the default) is the pre-existing fast path — a disabled
    config still returns ``{}`` exactly as before this task."""
    from langchain_core.messages import HumanMessage

    from ziro.compaction.models import CompactionConfig
    from ziro.compaction.node import make_compaction_node

    cfg = CompactionConfig(enabled=False)
    node = make_compaction_node(
        summarizer=None,
        cfg=cfg,
        model="test/model",
        window=1000,
        schema_bytes_fn=lambda names: 0,
    )
    out = node({"messages": [HumanMessage(content="hi", id="m1")]}, {})
    assert out == {}
