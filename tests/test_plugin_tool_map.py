from ziro.plugins.tool_map import (
    CC_TOOL_MAP,
    INHERIT_CORE,
    cc_to_ziro,
    cc_tool_input,
    ziro_to_cc,
    ziro_tool_args,
)


def test_feature_dev_read_tools_map_in_order_deduped():
    got = cc_to_ziro(["Glob", "Grep", "LS", "Read", "NotebookRead", "WebFetch",
                      "TodoWrite", "WebSearch", "KillShell", "BashOutput"])
    assert got == ["fs:glob_files", "fs:grep", "fs:read_file", "webfetch:web_fetch",
                   "tasks:write_todos", "tasks:update_todo", "websearch:web_search",
                   "shell:kill_shell", "shell:read_shell"]


def test_unknown_and_always_dropped_names_fail_closed():
    assert cc_to_ziro(["read", "NotebookEdit", "AskUserQuestion", "EnterPlanMode",
                       "ExitPlanMode", "ScheduleWakeup", "Workflow", "Bogus"]) == []


def test_parentheses_ignored_agent_and_task_map_to_subagent():
    assert cc_to_ziro(["Bash(git add:*)", "Agent(explorer, reviewer)", "Task"]) == [
        "shell:run_shell", "subagent:*"]


def test_mcp_names():
    assert cc_to_ziro(["mcp__github__list_issues", "mcp__plugin_telegram_telegram__reply",
                       "mcp__srv", "mcp__other__*"]) == [
        "github:list_issues", "telegram:telegram:reply", "srv:*", "other:*"]
    assert cc_to_ziro(["mcp__", "mcp__github__", "mcp__plugin_a_b"]) == []


def test_inherit_core_covers_every_target_namespace():
    assert INHERIT_CORE == (
        "fs:*", "fs_write:*", "lsp:*", "rag:*", "shell:*", "subagent:*",
        "tasks:*", "webfetch:*", "websearch:*",
    )


def test_ziro_to_cc():
    assert ziro_to_cc("fs:read_file") == "Read"
    assert ziro_to_cc("shell:run_shell") == "Bash"
    assert ziro_to_cc("subagent:spawn_subagent") == "Agent"
    assert ziro_to_cc("lsp:hover") == "LSP"
    assert ziro_to_cc("github:list_issues") == "mcp__github__list_issues"
    assert ziro_to_cc("telegram:telegram:reply") == "mcp__plugin_telegram_telegram__reply"
    assert ziro_to_cc("memory:save_memory") is None
    assert ziro_to_cc("a:b:c:d") is None
    assert ziro_to_cc(":x") is None
    assert ziro_to_cc("fs:") is None


def test_tool_input_roundtrip():
    cc = cc_tool_input("fs_write:edit_file", {"path": "a.py", "old": "x", "new": "y", "count": 0})
    assert cc == {"file_path": "a.py", "old_string": "x", "new_string": "y", "replace_all": True}
    assert ziro_tool_args("Edit", cc) == {"path": "a.py", "old": "x", "new": "y", "count": 0}
    assert ziro_tool_args("Edit", {"file_path": "a", "old_string": "o", "new_string": "n",
                                   "replace_all": False})["count"] == 1
    assert cc_tool_input("fs:grep", {"pattern": "p", "output_mode": "files"})["output_mode"] == "files_with_matches"
    assert ziro_tool_args("Bash", {"command": "ls", "run_in_background": True}) == {
        "command": "ls", "background": True}
    assert cc_tool_input("shell:run_shell", {"command": "ls", "cwd": "x"}) == {"command": "ls"}
    assert cc_tool_input("github:list_issues", {"q": 1}) == {"q": 1}
    assert ziro_tool_args("Unknown", {"q": 1}) == {"q": 1}
