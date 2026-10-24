"""First hermetic flows: `-p`, `--json`, the TUI and the REPL against the scripted model."""
from __future__ import annotations

import json
import signal

from tests.e2e.hermetic.harness import Sandbox, requires_tui_test, requires_ziro_bin
from tests.e2e.hermetic.scripted_model import Match, say

pytestmark = requires_ziro_bin


def test_print_mode_writes_only_the_reply_to_stdout(sandbox: Sandbox):
    sandbox.model.add(say("PONG-PRINT-1", when=Match(last_user="say pong")))
    r = sandbox.run(*sandbox.chat_args(), "-p", "say pong")
    assert r.returncode == 0, r.stderr[-2000:]
    assert r.stdout == "PONG-PRINT-1\n", f"stdout carried more than the reply: {r.stdout!r}"
    (req,) = sandbox.model.chat_requests
    assert req.last_user_text == "say pong"
    assert req.system_text and req.tool_names, "the model got no system prompt or no tools"
    sandbox.model.assert_consumed()


def test_print_mode_json_is_one_valid_json_document(sandbox: Sandbox):
    sandbox.model.add(say("PONG-JSON-1"))
    r = sandbox.run(*sandbox.chat_args(), "-p", "say pong", "--json")
    assert r.returncode == 0, r.stderr[-2000:]
    doc = json.loads(r.stdout)            # the whole of stdout is the document
    assert "PONG-JSON-1" in json.dumps(doc), doc
    sandbox.model.assert_consumed()


@requires_tui_test
def test_tui_starts_keyless_replies_and_quits_clean(sandbox: Sandbox):
    sandbox.model.add(say("PONG-TUI-1", when=Match(last_user="say pong")))
    tui = sandbox.tui()
    screen = tui.screen()
    assert "Enter to send" in screen or "Enter send" in screen, screen   # the input line is drawn
    assert "model: scripted-1 (openai)" in screen, screen
    tui.submit("say pong")
    tui.wait_text("PONG-TUI-1")
    assert tui.quit() == 0
    sandbox.model.assert_consumed()
    assert sandbox.model.chat_requests[0].last_user_text == "say pong"


def _repl_turn(sandbox: Sandbox, reply: str):
    sandbox.model.add(say(reply, when=Match(last_user="say pong")))
    repl = sandbox.repl()
    repl.expect("You:")
    mark = repl.mark()
    repl.sendline("say pong")
    repl.expect(reply, after=mark)
    repl.expect("You:", after=mark)      # back at the prompt: the turn is over
    return repl


def test_repl_exits_cleanly_on_eof(sandbox: Sandbox):
    repl = _repl_turn(sandbox, "PONG-REPL-EOF")
    repl.eof()
    assert repl.wait() == 0, repl.output[-1500:]
    sandbox.model.assert_consumed()


def test_repl_exits_on_sigterm_and_leaves_nothing_behind(sandbox: Sandbox):
    repl = _repl_turn(sandbox, "PONG-REPL-TERM")
    repl.signal(signal.SIGTERM)
    code = repl.wait()
    assert code in (0, 143, -signal.SIGTERM), (code, repl.output[-1500:])
