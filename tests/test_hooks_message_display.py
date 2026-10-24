import time

from ziro.hooks import HookRegistry, HookRunner
from ziro.hooks.display import MAX_DISPLAY_CHARS, display_text
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec

seen: list = []


def _replace(ctx):
    seen.append(dict(ctx.event_data))
    return HookDecision(verb="modify", payload={"display_content": "SHOWN"})


def _boom(ctx):
    raise RuntimeError("x")


def _hostile(ctx):
    return HookDecision(verb="modify", payload={"display_content": "a\x1b[2Jb\r\n[red]c[/red] café ‮"})


def _huge(ctx):
    return HookDecision(verb="modify", payload={"display_content": "x" * (MAX_DISPLAY_CHARS + 50)})


def _not_a_string(ctx):
    return HookDecision(verb="modify", payload={"display_content": 7})


def _empty(ctx):
    return HookDecision(verb="modify", payload={"display_content": ""})


def _blank(ctx):
    return HookDecision(verb="modify", payload={"display_content": " \n\x1b "})


def _tabbed(ctx):
    return HookDecision(verb="modify", payload={"display_content": "a\tb\n\tc\x1b\td"})


def _runner(fn):
    return HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        HookSpec(name="d", event=HookEvent.message_display, python=f"{__name__}:{fn}")])))


def test_display_replaces_printed_text_only():
    seen.clear()
    assert display_text(_runner("_replace"), {"configurable": {"thread_id": "t"}}, "ORIGINAL",
                        message_id="m1", turn_id="u1") == "SHOWN"
    assert seen == [{"index": 0, "final": True, "delta": "ORIGINAL", "turn_id": "u1", "message_id": "m1"}]


def test_failure_or_no_runner_shows_original():
    assert display_text(_runner("_boom"), {"configurable": {}}, "ORIGINAL", message_id="", turn_id="") == "ORIGINAL"
    assert display_text(None, {"configurable": {}}, "ORIGINAL", message_id="", turn_id="") == "ORIGINAL"
    assert display_text(_runner("_replace"), {"configurable": {}}, "", message_id="", turn_id="") == ""
    assert display_text(_runner("_not_a_string"), {"configurable": {}}, "ORIGINAL", message_id="", turn_id="") == "ORIGINAL"


def test_plugin_text_is_sanitised_and_capped():
    cfg = {"configurable": {}}
    shown = display_text(_runner("_hostile"), cfg, "ORIGINAL", message_id="", turn_id="")
    assert shown == "a[2Jb\n[red]c[/red] caf\\xe9 \\u202e"  # ESC and CR gone, newline kept, non-ASCII escaped
    assert len(display_text(_runner("_huge"), cfg, "ORIGINAL", message_id="", turn_id="")) == MAX_DISPLAY_CHARS


def test_tabs_are_kept():
    assert display_text(_runner("_tabbed"), {"configurable": {}}, "ORIGINAL", message_id="", turn_id="") == "a\tb\n\tc\td"


def test_empty_replacement_is_no_change():
    cfg = {"configurable": {}}
    for fn in ("_empty", "_blank"):  # `_blank` is empty only after sanitising
        assert display_text(_runner(fn), cfg, "ORIGINAL", message_id="", turn_id="") == "ORIGINAL"
