"""G6: session fork (F44 Part A) against the scripted model."""
from __future__ import annotations

import json

from tests.e2e.hermetic.harness import Sandbox, requires_ziro_bin
from tests.e2e.hermetic.scripted_model import say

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
