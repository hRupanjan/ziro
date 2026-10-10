from __future__ import annotations


def test_demo_runner_accepts_outside_media():
    # The TUI passes outside_media=True for typed input; the demo runner must take it.
    from ziro_cli.tui.demo import ScriptedRunner

    human, refs = ScriptedRunner().make_human("hi", None, outside_media=True)
    assert refs == []
