"""G6: session fork (F44 Part A) and /side (Part C) against the scripted model."""
from __future__ import annotations

import json

from tests.e2e.hermetic.harness import Sandbox, requires_tui_test, requires_ziro_bin
from tests.e2e.hermetic.scripted_model import Match, say

pytestmark = requires_ziro_bin


def test_print_fork_session_writes_only_to_the_fork(sandbox: Sandbox):
    sandbox.model.add(say("ONE"))
    r = sandbox.run(*sandbox.chat_args(thread="t1"), "-p", "first")
    assert r.returncode == 0, r.stderr[-2000:]
    sandbox.model.add(say("TWO"))
    r = sandbox.run(*sandbox.chat_args(thread="t1"), "-p", "second", "--fork-session", "--json")
    assert r.returncode == 0, r.stderr[-2000:]
    assert json.loads(r.stdout)["thread_id"] != "t1"
    second = sandbox.model.chat_requests[-1].all_text
    assert "first" in second and "ONE" in second
    sandbox.model.add(say("THREE"))
    r = sandbox.run(*sandbox.chat_args(thread="t1"), "-p", "third")
    assert r.returncode == 0, r.stderr[-2000:]
    third = sandbox.model.chat_requests[-1].all_text
    assert "second" not in third and "TWO" not in third
    sandbox.model.assert_consumed()


@requires_tui_test
def test_tui_side_question_sends_no_tools_and_saves_nothing(sandbox: Sandbox):
    model = sandbox.model
    model.add(say("NOTED-1", when=Match(last_user="my cat is Miso")))
    tui = sandbox.tui()
    tui.submit("my cat is Miso")
    tui.wait_text("NOTED-1")
    model.add(say("SIDE-MISO", when=Match(last_user="what is my cat")))
    tui.submit("/side what is my cat?")
    tui.wait_text("SIDE-MISO")
    req = model.chat_requests[-1]
    assert req.tool_names == []
    assert any("my cat is Miso" in t for t in req.all_text.split("\n"))
    tui.press("Escape")
    model.add(say("NEXT", when=Match(last_user="next")))
    tui.submit("next")
    tui.wait_text("NEXT")
    last = model.chat_requests[-1].all_text
    assert "what is my cat" not in last and "SIDE-MISO" not in last
    assert tui.quit() == 0
    model.assert_consumed()
