import pytest

from ziro.hooks.cc import (
    CC_EVENT_MAP, cc_event_name, cc_handler, cc_hook_grants, cc_hook_import_notes, cc_hook_matches,
    cc_matcher_note, cc_tool_name, effective_timeout, if_rule_matches, match_cc_matcher,
)
from ziro.hooks.models import HookContext, HookEvent, HookSpec


def test_event_map_rows():
    assert CC_EVENT_MAP["PostToolUseFailure"] is HookEvent.post_tool
    assert CC_EVENT_MAP["PermissionRequest"] is HookEvent.permission_request
    assert CC_EVENT_MAP["Setup"] is HookEvent.setup and CC_EVENT_MAP["PostModelSwitch"] is HookEvent.post_model_switch
    assert "TeammateIdle" not in CC_EVENT_MAP and len(CC_EVENT_MAP) == 24


def test_handler_type_matrix_d79():
    from ziro.hooks.cc import CC_HANDLER_TYPES

    assert set(CC_HANDLER_TYPES) == set(CC_EVENT_MAP)
    assert CC_HANDLER_TYPES["Setup"] == {"command"} and CC_HANDLER_TYPES["SessionStart"] == {"command", "mcp_tool"}
    assert "prompt" not in CC_HANDLER_TYPES["MessageDisplay"] and "prompt" in CC_HANDLER_TYPES["TaskCreated"]
    assert cc_handler("SessionStart", {"type": "prompt", "prompt": "p"}, plugin_root="") is None
    assert cc_handler("Setup", {"type": "http", "url": "https://h"}, plugin_root="") is None
    assert cc_handler("Setup", {"command": "x"}, plugin_root="") is not None


@pytest.mark.parametrize("matcher,value,ok", [
    (None, "Bash", True), ("", "Bash", True), ("*", "x", True),
    ("Bash", "Bash", True), ("Bash", "BashX", False),
    ("Edit|Write|MultiEdit", "Write", True), ("Edit, Write", "Write", True),
    ("startup|resume", "compact", False),
    ("Read|^Bash$|^mcp__.+__memory_search$", "mcp__srv__memory_search", True),
    ("^Bash$", "Bash2", False), ("(", "x", False),
])
def test_matcher_semantics(matcher, value, ok):
    assert match_cc_matcher(matcher, value) is ok


@pytest.mark.parametrize("matcher", [
    "(a+)+$", "(a*)*b", "(.*a){20}x", "(a|aa)+$", "(x+x+)+y", "^" + "a" * 300, "(" * 5000, "[", "a{2,1}",
    ".*.*.*.*x",
])
def test_hostile_matchers_never_match_and_never_raise(matcher):
    assert match_cc_matcher(matcher, "a" * 40) is False
    assert cc_matcher_note(matcher) is not None


def test_backtracking_pattern_returns_fast():
    import time

    start = time.monotonic()
    assert match_cc_matcher("(a+)+$", "a" * 40 + "!") is False
    assert time.monotonic() - start < 1


def test_overlong_value_never_matches_a_regex():
    assert match_cc_matcher("^a", "a" * 1000) is False
    assert match_cc_matcher("a", "a" * 1000) is False  # simple list: exact name only


def test_matcher_note_only_for_unusable_patterns():
    assert cc_matcher_note("^Bash$") is None and cc_matcher_note("Edit|Write") is None
    assert cc_matcher_note(None) is None and cc_matcher_note("*") is None
    assert "\x1b" not in cc_matcher_note("(\x1b[31m")


def test_mcp_and_plugin_mcp_names():
    assert cc_tool_name("github:create_issue", "mcp") == "mcp__github__create_issue"
    assert cc_tool_name("caveman:mem:search", "mcp") == "mcp__plugin_caveman_mem__search"
    assert cc_tool_name("shell:run_shell", "local") == "Bash"
    assert cc_tool_name("fs:read_file", "mcp") == "mcp__fs__read_file"  # an MCP server may be named like a namespace


@pytest.mark.parametrize("name,source", [
    ("github:", "mcp"), (":tool", "mcp"), ("a:b:", "mcp"), ("a:b:c:d", "mcp"), ("nocolon", "mcp"), ("", "mcp"),
    (None, "mcp"), ("zz:nothing_like_cc", "local"), ("zz:nothing_like_cc", None),
])
def test_no_cc_name_never_widens(name, source):
    assert cc_tool_name(name, source) is None


def test_if_rule():
    assert if_rule_matches("Bash(git*commit*)", "Bash", {"command": "git commit -m x"})
    assert not if_rule_matches("Bash(git*push*)", "Bash", {"command": "git commit"})
    assert if_rule_matches("Bash", "Bash", {"command": "ls"})
    assert not if_rule_matches("Read", "Bash", {"command": "ls"})
    assert if_rule_matches("", "Bash", {})
    assert not if_rule_matches("Bash(a", "Bash", {"command": "a"})
    assert not if_rule_matches("Bash(" + "x" * 2000 + ")", "Bash", {"command": "x"})


def test_handler_parse_and_defaults():
    h = cc_handler("PreToolUse", {"type": "command", "command": "node", "args": ["a.js"],
                                  "async": True, "statusMessage": "s", "onFailure": "block"}, plugin_root="/p")
    assert (h.args, h.run_async, h.status_message, h.on_failure, h.plugin_root) == (["a.js"], True, "s", "block", "/p")
    assert effective_timeout(h) == 600
    assert effective_timeout(cc_handler("UserPromptSubmit", {"command": "x"}, plugin_root="")) == 30
    assert effective_timeout(cc_handler("Stop", {"type": "prompt", "prompt": "p"}, plugin_root="")) == 30
    assert effective_timeout(cc_handler("MessageDisplay", {"command": "x"}, plugin_root="")) == 10
    assert effective_timeout(cc_handler("Stop", {"command": "x", "timeout": 7}, plugin_root="")) == 7
    assert cc_handler("TeammateIdle", {"command": "x"}, plugin_root="") is None
    assert cc_handler("Stop", {"type": "agent", "prompt": "p"}, plugin_root="") is None
    assert cc_handler("Stop", {"command": "x", "if": "Bash(a"}, plugin_root="") is None
    assert cc_handler("Stop", {"command": "x", "asyncRewake": True}, plugin_root="").run_async is True


def test_handler_survives_malformed_fields():
    h = cc_handler("Stop", {"command": "x", "shell": "zsh", "timeout": True, "args": "no", "headers": [1],
                            "input": 3, "allowedEnvVars": {"a": 1}, "once": "yes"}, plugin_root="")
    assert (h.shell, h.timeout, h.args, h.headers, h.input, h.allowed_env_vars, h.once) == (
        None, None, None, {}, {}, [], False)
    assert cc_handler("Stop", {"type": ["command"], "command": "x"}, plugin_root="") is None
    assert cc_handler("Stop", {"command": 5}, plugin_root="") is None
    assert cc_handler("Stop", {"command": "x", "if": 5}, plugin_root="") is None
    assert cc_handler("Stop", {"type": "mcp_tool", "server": "s"}, plugin_root="") is None
    assert cc_handler("Stop", {"type": "http"}, plugin_root="") is None


def test_import_notes_wording():
    assert cc_hook_import_notes("TeammateIdle", {"command": "x"}) == ["hook event TeammateIdle is not supported in Ziro"]
    assert cc_hook_import_notes("Stop", {"type": "agent"}) == [
        "agent hooks are not run in Ziro; use a prompt hook for a model decision"]
    assert cc_hook_import_notes("SessionStart", {"type": "prompt", "prompt": "p"}) == [
        "prompt hooks are not supported on SessionStart"]
    assert cc_hook_import_notes("Stop", {"type": "weird"}) == ['hook type "weird" is not supported in Ziro']
    assert cc_hook_import_notes("Setup", {"command": "echo $CLAUDE_ENV_FILE"}) == [
        "CLAUDE_ENV_FILE is not provided to Setup hooks in Ziro"]
    assert cc_hook_import_notes("Stop", {"command": "x", "asyncRewake": True}) == [
        "asyncRewake is not supported in Ziro; the hook runs as async"]
    assert cc_hook_import_notes("PostToolUse", {"command": "x", "if": "Bash(a"}) == [
        'hook "if" rule Bash(a is not supported in Ziro; the hook is skipped']
    assert cc_hook_import_notes("Stop", {"command": "x", "commandWindows": "y"}) == []


def test_import_notes_strip_control_characters():
    (note,) = cc_hook_import_notes("Evil\x1b[2J", {"command": "x"})
    assert "\x1b" not in note
    (note,) = cc_hook_import_notes("Stop", {"type": "ev\x1bil"})
    assert "\x1b" not in note


def test_grants():
    assert [(g.kind, g.detail) for g in cc_hook_grants({"type": "http", "url": "https://h/" + "x" * 80})] == [
        ("network", ("https://h/" + "x" * 80)[:60])]
    assert cc_hook_grants({"command": "run.sh"})[0].kind == "shell_exec"
    assert cc_hook_grants({"type": "mcp_tool", "tool": "t"})[0].detail == "t"


def _spec(event, cc_event, matcher="*", **raw):
    return HookSpec(name="p:x:0", event=event, matcher=matcher, plugin_id="cc/p",
                    cc=cc_handler(cc_event, {"command": "x", **raw}, plugin_root="/p"))


def test_post_tool_success_failure_split_and_unknown_tool():
    ok = HookContext(event=HookEvent.post_tool, state={}, config={}, qualified_name="shell:run_shell",
                     tool_source="local", tool_args={"command": "ls"})
    bad = ok.model_copy(update={"tool_error": True})
    assert cc_hook_matches(_spec(HookEvent.post_tool, "PostToolUse", "Bash"), ok)
    assert not cc_hook_matches(_spec(HookEvent.post_tool, "PostToolUse", "Bash"), bad)
    assert cc_hook_matches(_spec(HookEvent.post_tool, "PostToolUseFailure"), bad)
    assert not cc_hook_matches(_spec(HookEvent.post_tool, "PostToolUseFailure"), ok)
    assert cc_event_name(bad) == "PostToolUseFailure" and cc_event_name(ok) == "PostToolUse"
    odd = ok.model_copy(update={"qualified_name": "zz:nothing_like_cc"})
    assert not cc_hook_matches(_spec(HookEvent.post_tool, "PostToolUse", ".*"), odd)
    assert cc_hook_matches(_spec(HookEvent.post_tool, "PostToolUse", "*"), odd)


def test_tool_result_status_error_counts_as_failure():
    class R:
        status = "error"

    ctx = HookContext(event=HookEvent.post_tool, state={}, config={}, qualified_name="shell:run_shell",
                      tool_source="local", tool_result=R())
    assert cc_hook_matches(_spec(HookEvent.post_tool, "PostToolUseFailure"), ctx)


def test_if_rule_applies_on_tool_events_and_unnamed_tools_fail_it():
    ctx = HookContext(event=HookEvent.pre_tool, state={}, config={}, qualified_name="shell:run_shell",
                      tool_source="local", tool_args={"command": "git commit -m x"})
    assert cc_hook_matches(_spec(HookEvent.pre_tool, "PreToolUse", "Bash", **{"if": "Bash(git*commit*)"}), ctx)
    assert not cc_hook_matches(_spec(HookEvent.pre_tool, "PreToolUse", "Bash", **{"if": "Bash(git*push*)"}), ctx)
    odd = ctx.model_copy(update={"qualified_name": "zz:nothing_like_cc"})
    assert not cc_hook_matches(_spec(HookEvent.pre_tool, "PreToolUse", "*", **{"if": "Bash"}), odd)


def test_mcp_tool_event_matches_cc_name():
    ctx = HookContext(event=HookEvent.pre_tool, state={}, config={}, qualified_name="github:create_issue",
                      tool_source="mcp", tool_args={"title": "t"})
    assert cc_hook_matches(_spec(HookEvent.pre_tool, "PreToolUse", "mcp__github__.*"), ctx)
    assert not cc_hook_matches(_spec(HookEvent.pre_tool, "PreToolUse", "mcp__gitlab__.*"), ctx)


def test_session_start_source_matcher():
    ctx = HookContext(event=HookEvent.session_start, state={}, config={}, event_data={"source": "resume"})
    assert cc_hook_matches(_spec(HookEvent.session_start, "SessionStart", "startup|resume"), ctx)
    assert not cc_hook_matches(_spec(HookEvent.session_start, "SessionStart", "startup"), ctx)
    assert cc_hook_matches(_spec(HookEvent.session_start, "SessionStart", "startup"),
                           ctx.model_copy(update={"event_data": {}}))


@pytest.mark.parametrize("event,cc_event,data,tool_name,matcher,ok", [
    (HookEvent.pre_compact, "PreCompact", {}, None, "auto", True),
    (HookEvent.post_compact, "PostCompact", {"trigger": "manual"}, None, "auto", False),
    (HookEvent.subagent_start, "SubagentStart", {}, "reviewer", "reviewer", True),
    (HookEvent.notification, "Notification", {"notification_type": "permission_prompt"}, None, "permission_prompt", True),
    (HookEvent.setup, "Setup", {"trigger": "init"}, None, "maintenance", False),
    (HookEvent.prompt_expansion, "UserPromptExpansion", {"command_name": "plug:cmd"}, None, "plug:.*", True),
    (HookEvent.stop_failure, "StopFailure", {"error": "rate_limit"}, None, "rate_limit", True),
    (HookEvent.instructions_loaded, "InstructionsLoaded", {"load_reason": "session_start"}, None, "compact", False),
    (HookEvent.pre_model_switch, "PreModelSwitch", {"to_model": "claude-opus[1m]"}, None, "claude-opus", True),
    (HookEvent.post_model_switch, "PostModelSwitch", {"to_model": "gpt-5"}, None, "claude-opus", False),
    (HookEvent.post_tool_batch, "PostToolBatch", {}, None, "nothing", True),
    (HookEvent.message_display, "MessageDisplay", {}, None, "nothing", True),
    (HookEvent.task_created, "TaskCreated", {}, None, "nothing", True),
])
def test_event_targets(event, cc_event, data, tool_name, matcher, ok):
    ctx = HookContext(event=event, state={}, config={}, tool_name=tool_name, event_data=data)
    assert cc_hook_matches(_spec(event, cc_event, matcher), ctx) is ok


def test_cc_field_is_hidden_from_the_schema():
    assert "cc" not in HookSpec.model_json_schema()["properties"]
