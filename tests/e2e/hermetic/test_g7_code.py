"""G7: tools called from code (F60) against the scripted model."""
from __future__ import annotations

import json
import os
import time
from importlib.util import find_spec

import pytest

from tests.e2e.hermetic.harness import Sandbox, _safe_cmdline, poll, requires_tui_test, requires_ziro_bin
from tests.e2e.hermetic.scripted_model import Match, call, say
from ziro_cli.tui.modals import UNSOLICITED_GUARD_SECONDS

pytestmark = [
    requires_ziro_bin,
    pytest.mark.skipif(find_spec("pydantic_monty") is None and not os.getenv("ZIRO_REQUIRE_CODE_EXTRA"),
                       reason="needs the `code` extra (uv sync --all-packages --extra code)"),
]

EDIT_TWO = '''\
import asyncio

found = await grep(pattern="color", path=".", output_mode="files")
files = sorted(found["text"].splitlines())
reads = await asyncio.gather(*[read_file(path=f) for f in files])
edits = []
for f, r in zip(files, reads):
    if "KEEP" not in r["text"]:
        edits.append(await edit_file(path=f, old="color", new="colour"))
{"read": len(reads), "edited": sum(e["ok"] for e in edits)}
'''


@requires_tui_test
def test_code_edits_files_after_one_approval(sandbox: Sandbox):
    """One script finds, reads and edits. The person is asked once, and sees every call it made."""
    sandbox.set_setting("code", mode="only", approvals="script")
    for name, text in {"a.txt": "color a\n", "b.txt": "color b\n", "c.txt": "color c KEEP\n"}.items():
        (sandbox.ws / name).write_text(text, encoding="utf-8")
    model = sandbox.model
    model.add(call("run_code", {"code": EDIT_TWO}, when=Match(last_user="fix the spelling")),
              say("EDITED-2", when=Match(tool_result='"edited": 2')))
    tui = sandbox.tui()
    tui.submit("fix the spelling")
    tui.wait_text("action required")
    asked = tui.screen()
    assert "called from code" in asked and "Approve this script" in asked, asked
    assert (sandbox.ws / "a.txt").read_text(encoding="utf-8") == "color a\n"  # nothing before the answer
    time.sleep(UNSOLICITED_GUARD_SECONDS)  # a prompt nobody asked for ignores Enter that long, and starts on "deny"
    tui.press("Left", "Enter")
    tui.wait_text("EDITED-2")  # a second question would hold the turn here
    assert [(sandbox.ws / n).read_text(encoding="utf-8") for n in ("a.txt", "b.txt", "c.txt")] == [
        "colour a\n", "colour b\n", "color c KEEP\n"]
    lines = [line.strip() for line in tui.screen().splitlines()]
    shown = [line.split()[0] for line in lines if line.endswith(": ok")]
    assert shown == ["fs:grep", *["fs:read_file"] * 3, *["fs_write:edit_file"] * 2], tui.screen()
    assert not {"grep", "read_file", "edit_file"} & set(model.chat_requests[0].tool_names)  # `only`
    assert tui.quit() == 0
    model.assert_consumed()


STOPPED = '''\
await read_file(path="a.txt")
await run_shell(command="touch started; sleep 300")
await write_file(path="after.txt", content="must not be there")
'''


@requires_tui_test
def test_stop_ends_a_script_and_the_session_goes_on(sandbox: Sandbox):
    """`/stop` while a script waits for a command: the command ends, no later call runs, and the next turn works."""
    sandbox.set_setting("code", mode="mixed", approvals="call")
    sandbox.set_setting("tools", core_tools=["fs:read_file", "fs_write:write_file", "shell:run_shell"])
    sandbox.set_setting("permissions", ask=[], default_action="allow")
    (sandbox.ws / "a.txt").write_text("a\n", encoding="utf-8")
    model = sandbox.model
    model.add(call("run_code", {"code": STOPPED}, when=Match(last_user="run it")),
              say("STILL-HERE", when=Match(last_user="are you there")))
    tui = sandbox.tui()
    tui.submit("run it")
    poll((sandbox.ws / "started").exists, "the command of the script to run")
    tui.wait_text("fs:read_file")
    assert "Using shell:run_shell from code" in tui.screen(), tui.screen()
    tui.submit("/stop")
    poll(lambda: not any("sleep" in " ".join(_safe_cmdline(p)) for p in sandbox.leftovers()),
         "the command to end with the script", timeout_s=10)
    tui.wait_text(tui.BUSY, gone=True)
    tui.submit("are you there")
    tui.wait_text("STILL-HERE")
    assert not (sandbox.ws / "after.txt").exists()
    assert tui.quit() == 0
    model.assert_consumed()


def test_print_mode_runs_scripts_and_lists_their_calls_in_the_json(sandbox: Sandbox):
    """Headless: what the eval arms run. Nobody can approve there, so an edit is refused and code sees why."""
    sandbox.set_setting("code", mode="only")
    (sandbox.ws / "a.txt").write_text("color a\n", encoding="utf-8")
    model = sandbox.model
    model.add(call("run_code", {"code": EDIT_TWO}, when=Match(last_user="fix the spelling")),
              say("DONE", when=Match(tool_result='"edited": 0')))
    r = sandbox.run(*sandbox.chat_args(), "-p", "fix the spelling", "--json")
    assert r.returncode == 0, r.stderr[-2000:]
    calls = json.loads(r.stdout)["code_calls"]
    assert [(c["name"], c["ok"]) for c in calls] == [
        ("fs:grep", True), ("fs:read_file", True), ("fs_write:edit_file", False)]
    assert (sandbox.ws / "a.txt").read_text(encoding="utf-8") == "color a\n"
    model.assert_consumed()
