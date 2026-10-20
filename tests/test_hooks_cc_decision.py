import json

import pytest

from ziro.hooks.cc import CcHookResult, cap_hook_text, cc_decision
from ziro.hooks.models import HONORED_VERBS, HookEvent as E


def R(code=0, out="", err="", **kw):
    return CcHookResult(exit_code=code, stdout=out, stderr=err, hook_name="p:Ev:0", **kw)


def test_plain_stdout_context_only_for_session_start_and_prompt():
    assert cc_decision(E.session_start, R(out="hello\n")).context == "hello"
    assert cc_decision(E.pre_turn, R(out="ctx")).context == "ctx"
    assert cc_decision(E.post_turn, R(out="ignored")).context == ""


def test_exit2_by_event():
    assert cc_decision(E.pre_tool, R(2, err="no")).verb == "deny"
    assert cc_decision(E.pre_turn, R(2, err="no")).reason == "no"
    assert cc_decision(E.post_turn, R(2, err="keep going")).verb == "deny"
    d = cc_decision(E.post_tool, R(2, err="lint failed"))
    assert (d.verb, d.context) == ("allow", "lint failed")
    assert cc_decision(E.session_start, R(2, err="warn")).notices == ["warn"]
    assert cc_decision(E.permission_request, R(2, err="x")).verb == "allow"


def test_other_exit_is_nonblocking_error_unless_on_failure_block():
    d = cc_decision(E.pre_tool, R(1, err="boom"))
    assert (d.verb, d.failed, d.notices) == ("allow", True, ["p:Ev:0 hook error"])
    assert cc_decision(E.pre_tool, R(1, err="boom", on_failure="block")).verb == "deny"
    assert cc_decision(E.post_turn, R(None, error="timed out", on_failure="block")).verb == "allow"


def test_json_fields():
    j = lambda o: R(out=json.dumps(o))
    assert cc_decision(E.pre_turn, j({"continue": False, "stopReason": "stop"})).verb == "interrupt"
    d = cc_decision(E.pre_tool, j({"hookSpecificOutput": {"permissionDecision": "ask",
                                                         "permissionDecisionReason": "sure?"}}))
    assert (d.verb, d.payload, d.reason) == ("interrupt", {"hitl": True}, "sure?")
    assert cc_decision(E.pre_tool, j({"hookSpecificOutput": {"permissionDecision": "defer"}})).verb == "allow"
    d = cc_decision(E.post_tool, j({"hookSpecificOutput": {"updatedToolOutput": "NEW", "additionalContext": "c"}}))
    assert (d.verb, d.payload, d.context) == ("modify", {"tool_result": "NEW"}, "c")
    d = cc_decision(E.permission_request, j({"hookSpecificOutput": {"decision": {"behavior": "allow"}}}))
    assert (d.verb, d.payload) == ("allow", {"behavior": "allow"})
    d = cc_decision(E.post_turn, j({"decision": "block", "reason": "tests fail", "systemMessage": "note"}))
    assert (d.verb, d.reason, d.notices) == ("deny", "tests fail", ["note"])
    assert cc_decision(E.post_tool, j({"decision": "block", "reason": "fix it"})).context == "fix it"


def test_d78_rows():
    j = lambda o: R(out=json.dumps(o))
    assert cc_decision(E.prompt_expansion, R(2, err="no")).verb == "deny"
    assert cc_decision(E.prompt_expansion, j({"hookSpecificOutput": {"additionalContext": "c"}})).context == "c"
    d = cc_decision(E.permission_denied, j({"hookSpecificOutput": {"retry": True}}))
    assert (d.verb, d.payload) == ("modify", {"retry": True})
    assert cc_decision(E.post_tool_batch, j({"continue": False, "stopReason": "s"})).verb == "interrupt"
    assert cc_decision(E.post_tool_batch, R(2, err="stop")).verb == "deny"
    d = cc_decision(E.message_display, j({"hookSpecificOutput": {"displayContent": "SHOWN"}}))
    assert (d.verb, d.payload) == ("modify", {"display_content": "SHOWN"})
    assert cc_decision(E.task_created, R(2, err="bad item")).reason == "bad item"
    assert cc_decision(E.task_completed, j({"continue": False})).verb == "allow"
    d = cc_decision(E.pre_model_switch, j({"hookSpecificOutput": {"permissionDecision": "ask"}}))
    assert (d.verb, d.payload) == ("interrupt", {"hitl": True})
    assert cc_decision(E.post_model_switch, R(out="switched\n")).context == "switched"
    for ev in (E.setup, E.stop_failure, E.instructions_loaded):
        d = cc_decision(ev, R(2, out='{"decision": "block"}', err="x"))
        assert (d.verb, d.context, d.notices, d.failed) == ("allow", "", [], False)
        assert cc_decision(ev, R(1, err="x")).failed is False


def test_updated_input_maps_back_through_tool_map():
    out = json.dumps({"hookSpecificOutput": {"updatedInput": {"command": "ls -la"}}})
    d = cc_decision(E.pre_tool, CcHookResult(exit_code=0, stdout=out, cc_tool_name="Bash"))
    assert d.verb == "modify" and d.payload["tool_args"]["command"] == "ls -la"


def test_permission_request_updated_input_carries_behavior():
    out = json.dumps({"hookSpecificOutput": {"decision": {"behavior": "allow", "updatedInput": {"command": "ls"}}}})
    d = cc_decision(E.permission_request, CcHookResult(exit_code=0, stdout=out, cc_tool_name="Bash"))
    assert d.verb == "modify" and d.payload["behavior"] == "allow" and d.payload["tool_args"]["command"] == "ls"
    out = json.dumps({"hookSpecificOutput": {"decision": {"behavior": "deny"}}})
    d = cc_decision(E.permission_request, R(out=out))
    assert (d.verb, d.reason) == ("deny", "denied by hook")


def test_precedence_deny_over_interrupt_over_modify_keeps_context_and_notices():
    out = json.dumps({"systemMessage": "n", "continue": False, "stopReason": "halt",
                      "hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": "no",
                                             "updatedInput": {"command": "x"}, "additionalContext": "c"}})
    d = cc_decision(E.pre_tool, R(out=out))
    assert (d.verb, d.reason, d.context) == ("deny", "no", "c")
    assert d.notices == ["n", "halt"]
    out = json.dumps({"continue": False, "stopReason": "halt",
                      "hookSpecificOutput": {"updatedInput": {"command": "x"}}})
    assert cc_decision(E.pre_tool, R(out=out)).verb == "interrupt"


# Guards: the plugin controls every byte of the output.

HOSTILE = [
    "{", "[1, 2]", "null", '"deny"', "{" * 5000, "[" * 5000 + "]" * 5000, '{"decision": 1, "reason": ["x"]}',
    '{"hookSpecificOutput": "deny"}', '{"hookSpecificOutput": {"decision": "allow", "updatedInput": 5}}',
    '{"hookSpecificOutput": {"updatedToolOutput": null, "additionalContext": 7, "retry": "yes"}}',
    '{"continue": "false", "systemMessage": {"a": 1}, "stopReason": 3}', "\x00\ud800", '{"a": "\\ud800"}',
]


@pytest.mark.parametrize("ev", list(E))
@pytest.mark.parametrize("out", HOSTILE)
def test_hostile_output_never_raises_and_only_honored_verbs(ev, out):
    d = cc_decision(ev, R(out=out))
    assert d.verb in HONORED_VERBS[ev]
    assert d.verb in ("allow", "deny", "modify", "interrupt")
    assert not (d.verb == "allow" and d.payload and d.payload != {"behavior": "allow"})


def test_garbage_types_are_ignored_not_trusted():
    d = cc_decision(E.pre_tool, R(out='{"hookSpecificOutput": {"permissionDecision": ["deny"]}}'))
    assert d.verb == "allow"
    d = cc_decision(E.post_turn, R(out='{"decision": "block", "reason": 5}'))
    assert (d.verb, d.reason) == ("deny", "blocked by hook")
    assert cc_decision(E.pre_turn, R(out='{"continue": "false"}')).verb == "allow"
    assert cc_decision(E.pre_tool, R(2, out='{"decision": "approve"}', err="no")).verb == "deny"


def test_verbs_outside_honored_set_downgrade_to_allow():
    # continue:false on post_tool and a deny-shaped block on notification are not honored there
    assert cc_decision(E.post_tool, R(out='{"continue": false, "stopReason": "s"}')).verb == "allow"
    d = cc_decision(E.notification, R(out='{"decision": "block", "reason": "r"}'))
    assert (d.verb, d.reason, d.payload) == ("allow", "", None)
    # a plugin cannot answer a permission prompt from any event but permission_request
    out = '{"hookSpecificOutput": {"decision": {"behavior": "allow"}, "permissionDecision": "allow"}}'
    for ev in (E.pre_tool, E.post_tool, E.pre_turn, E.pre_model_switch):
        assert cc_decision(ev, R(out=out)).payload is None


def test_context_dropped_where_event_has_no_context_verb():
    out = '{"hookSpecificOutput": {"additionalContext": "c"}}'
    assert cc_decision(E.permission_request, R(out=out)).context == ""
    assert cc_decision(E.pre_compact, R(out=out)).context == ""
    assert cc_decision(E.pre_tool, R(out=out)).context == "c"


def test_notices_are_made_printable():
    d = cc_decision(E.session_start, R(2, err="\x1b[2Jwarn\r\nfake‮"))
    assert d.notices == ["[2Jwarnfake\\u202e"]
    d = cc_decision(E.pre_turn, R(out='{"systemMessage": "a\\u001bb"}'))
    assert d.notices == ["ab"]


def test_cap_writes_overflow_file(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    text = "x" * 12000
    out = cap_hook_text(text, hook_name="cave:SessionStart:0", thread_id="t::sub::1", limit=10000)
    files = list((tmp_path / "sessions" / "t__sub__1" / "hook-output").glob("*.txt"))
    assert len(files) == 1 and files[0].read_text(encoding="utf-8") == text
    assert out.startswith("[hook output truncated; full text: ") and out.endswith("x" * 2000)
    assert cap_hook_text("short", hook_name="h", thread_id="t", limit=10000) == "short"
    assert cap_hook_text("y" * 10000, hook_name="h", thread_id="t", limit=10000) == "y" * 10000


def test_cap_numbers_files_and_confines_hostile_names(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    text = "z" * 50
    for _ in range(2):
        cap_hook_text(text, hook_name="../../evil", thread_id="..", limit=10)
    found = sorted((tmp_path / "sessions").rglob("*.txt"))
    assert [p.name for p in found] == ["_.._evil-1.txt", "_.._evil-2.txt"]
    assert all(p.parent.parent.name == "_" for p in found)
    assert all(p.resolve().is_relative_to(tmp_path / "sessions") for p in (tmp_path / "sessions").rglob("*"))
    assert not list(tmp_path.glob("hook-output")) and not (tmp_path.parent / "evil-1.txt").exists()


def test_cap_write_failure_keeps_head_only(tmp_path, monkeypatch):
    blocker = tmp_path / "blocker"
    blocker.write_text("file, not a dir")
    monkeypatch.setenv("ZIRO_HOME", str(blocker))
    out = cap_hook_text("q" * 5000, hook_name="h", thread_id="t", limit=3000)
    assert out == "q" * 2000 + "\n[hook output truncated]"
    # unencodable text (lone surrogate from hostile JSON) also falls back instead of raising
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    out = cap_hook_text("\ud800" * 5000, hook_name="h", thread_id="t", limit=100)
    assert out.endswith("[hook output truncated]") and "full text" not in out
    assert not list((tmp_path / "sessions").rglob("*.txt"))


def test_reason_is_printable_and_capped():
    r = CcHookResult(0, json.dumps({"decision": "block", "reason": "\x1b]0;x\x07hi"}), "")
    d = cc_decision(E.pre_tool, r)
    assert d.verb == "deny" and d.reason == "]0;xhi"
    d = cc_decision(E.pre_tool, CcHookResult(2, "", "\x1b[31mno\x07"))
    assert d.verb == "deny" and d.reason == "[31mno"
    big = cc_decision(E.pre_tool, CcHookResult(2, "", "x" * (256 * 1024)))
    assert big.verb == "deny" and 0 < len(big.reason) <= 4000


def test_cap_never_returns_more_than_the_input(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    text = "z" * 1500
    out = cap_hook_text(text, hook_name="h", thread_id="t", limit=1000)
    assert out.endswith("z" * 1000) and "z" * 1001 not in out


def test_updated_input_replaces_the_arguments_it_speaks_for():
    from ziro.hooks.models import HookContext, HookDecision

    out = json.dumps({"hookSpecificOutput": {"updatedInput": {"file_path": "/b"}}})  # drops offset and limit
    d = cc_decision(E.pre_tool, CcHookResult(exit_code=0, stdout=out, cc_tool_name="Read"))
    ctx = HookContext(event=E.pre_tool, state={}, config={}, tool_args={"path": "/a", "offset": 5, "limit": 9, "ziro_only": 1})
    assert ctx.apply(d).tool_args == {"path": "/b", "ziro_only": 1}  # the hook's omissions stick, a Ziro-only arg stays
    # an unmapped (MCP) tool: the update is the whole input
    out = json.dumps({"hookSpecificOutput": {"updatedInput": {"q": "x"}}})
    d = cc_decision(E.pre_tool, CcHookResult(exit_code=0, stdout=out, cc_tool_name=None))
    assert HookContext(event=E.pre_tool, state={}, config={}, tool_args={"q": "1", "flag": True}).apply(d).tool_args == {"q": "x"}
    # a native hook's modify still merges
    native = HookDecision(verb="modify", payload={"tool_args": {"q": "2"}})
    assert HookContext(event=E.pre_tool, state={}, config={}, tool_args={"q": "1", "flag": True}).apply(native).tool_args == {"q": "2", "flag": True}


def test_overflow_files_are_pruned_to_the_newest(tmp_path, monkeypatch):
    from ziro.hooks.cc import MAX_OVERFLOW_FILES

    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    for i in range(MAX_OVERFLOW_FILES + 6):
        out = cap_hook_text(f"{i}" * 50, hook_name="h", thread_id="t", limit=10)
    folder = tmp_path / "sessions" / "t" / "hook-output"
    names = sorted(p.name for p in folder.glob("*.txt"))
    assert len(names) == MAX_OVERFLOW_FILES and f"h-{MAX_OVERFLOW_FILES + 6}.txt" in names and "h-1.txt" not in names
    assert f"h-{MAX_OVERFLOW_FILES + 6}.txt" in out
