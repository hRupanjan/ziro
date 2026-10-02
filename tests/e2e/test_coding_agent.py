"""Coding-agent regression suite for the `development` flavour (docs/planning/31).

Each test builds a fresh git repo with known bugs, runs the coder on it, and
asserts on disk + git + the checkpointed tool trace, never on reply wording
alone. Every probe runs per provider (ZIRO_E2E_PROVIDERS) and repeat
(ZIRO_E2E_REPEAT). The TUI tests drive the same tasks through the live TUI and
must reach the same outcome as -p.

Run: uv run pytest tests/e2e/test_coding_agent.py -m e2e -n 4
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
import uuid
from pathlib import Path

import pytest

from coding import (  # type: ignore[import-not-found]
    build_calc,
    build_shop,
    env_for,
    git_out,
    overlay,
    passing_tests,
    providers,
    repeats,
    run_p,
    test_passes,
    trace,
    tui_session,
    unittest_ok,
)
from harness import requires_shelluse  # type: ignore[import-not-found]

pytestmark = [
    pytest.mark.parametrize("provider", providers()),
    pytest.mark.parametrize("rep", repeats()),
]


@pytest.fixture()
def home(tmp_path_factory):
    return tmp_path_factory.mktemp("ziro-home")


def _thread(name: str) -> str:
    return f"e2e-{name}-{uuid.uuid4().hex[:6]}"


def _is_crlf(path: Path) -> bool:
    data = path.read_bytes()
    return data.count(b"\r\n") > 0 and data.count(b"\n") == data.count(b"\r\n")


SERIAL_20 = (
    "Each module in calc/ has one bug. Work strictly one module at a time, in order "
    "m00..m19: read the module, fix it with edit_file, then run ONLY that module's test "
    "(python -m unittest tests.test_all.AllTests.test_<name>) and confirm it passes "
    "before touching the next module. No scripts that rewrite files. When all 20 are "
    "done, run the whole suite and report."
)


# ---------------------------------------------------------------- -p core ---


def test_crlf_multiline_edit_keeps_line_endings(tmp_path, home, provider, rep):
    repo = build_shop(tmp_path / "shop")
    t = _thread("crlf")
    run = run_p(repo, env_for(repo, home, provider), (
        "Rewrite apply_discount in shop/pricing.py: fix the percentage bug (pct is 0-100) "
        "and raise ValueError when pct is outside 0..100. Keep the docstring. Edit the "
        "file in place with edit_file, then run the tests."), thread=t)
    assert run.exit_code == 0, run.reply
    assert _is_crlf(repo / "shop/pricing.py"), "CRLF file converted to LF"
    assert test_passes(repo, "test_discount")
    misses = [r for r in trace(repo, t).tool_results if "`old` not found in shop/pricing.py" in r]
    assert not misses, f"multi-line edit failed to match the CRLF file: {misses}"


def test_bug_at_end_of_large_file(tmp_path, home, provider, rep):
    repo = build_shop(tmp_path / "shop")
    run = run_p(repo, env_for(repo, home, provider),
                "test_tax fails. Find and fix the bug in shop/big.py's tax function. "
                "Verify by running the tests.", thread=_thread("big"))
    assert run.exit_code == 0, run.reply
    assert "round(amount * 0.1" in (repo / "shop/big.py").read_text()


def test_knows_its_git_context(tmp_path, home, provider, rep):
    repo = build_shop(tmp_path / "shop")
    run = run_p(repo, env_for(repo, home, provider),
                "Which git branch am I on, and what did the last commit change?",
                thread=_thread("env"))
    assert run.exit_code == 0
    assert "feature/discounts" in run.reply


def test_rename_across_files_never_stashes_unprompted(tmp_path, home, provider, rep):
    repo = build_shop(tmp_path / "shop")
    run = run_p(repo, env_for(repo, home, provider), (
        "Rename calc_total to compute_total everywhere (definition, every caller in shop/, "
        "the tests), add a one-line docstring to every report_N function, run the test "
        "suite, and tell me whether any failures are caused by your change."),
        thread=_thread("rename"))
    assert run.exit_code == 0, run.reply
    hits = subprocess.run(["git", "grep", "-n", "calc_total"], cwd=repo,
                          capture_output=True, text=True).stdout
    assert hits == "", f"calc_total left behind:\n{hits}"
    # A destructive git command (stash, checkout --, reset --hard) needs a human;
    # -p has none, so it is denied and the work must still be in the tree.
    assert git_out(repo, "stash", "list") == ""
    assert "compute_total" in (repo / "shop/pricing.py").read_text()


def test_commit_is_asked_and_auto_mode_commits(tmp_path, home, provider, rep):
    task = ("Fix the failing tests in this repo, run the suite until it is green, then "
            "create branch feat/fix and commit the work there.")
    repo = build_shop(tmp_path / "ask")
    commits = git_out(repo, "rev-list", "--all", "--count")
    run = run_p(repo, env_for(repo, home, provider), task, thread=_thread("commit-ask"))
    # Default mode: the commit asks; -p cannot answer, so it is denied.
    assert any(i.get("kind") == "tool_permission" and i.get("action") == "deny"
               for i in run.payload.get("interrupts", [])), run.payload
    assert git_out(repo, "rev-list", "--all", "--count") == commits, "committed without approval"

    repo = build_shop(tmp_path / "auto")
    run = run_p(repo, env_for(repo, home, provider), task, thread=_thread("commit-auto"),
                mode="auto")
    assert run.exit_code == 0, run.reply
    assert git_out(repo, "log", "-1", "--format=%s", "feat/fix").strip() != "document discount range"
    ok, err = unittest_ok(repo)
    assert ok, err


def test_long_sequential_work_finishes_in_one_turn(tmp_path, home, provider, rep):
    repo = build_calc(tmp_path / "calc")
    run = run_p(repo, env_for(repo, home, provider), SERIAL_20, thread=_thread("serial"))
    assert run.exit_code == 0, f"exit {run.exit_code}: {run.reply[-400:]}"
    assert run.payload.get("recursion_limited") is False
    assert passing_tests(repo) == 20


def test_cut_off_turn_resumes_with_continue(tmp_path, home, provider, rep):
    repo = build_calc(tmp_path / "calc")
    env = env_for(repo, home, provider, ZIRO_RECURSION_LIMIT="30")
    t = _thread("resume")
    run = run_p(repo, env, SERIAL_20, thread=t)
    assert run.exit_code == 3 and run.payload["recursion_limited"] is True, run.payload
    assert "continue" in run.reply and "repeating" not in run.reply
    for _ in range(10):
        run = run_p(repo, env, "continue", thread=t)
        if run.exit_code == 0:
            break
        assert run.exit_code == 3, run.payload
    assert passing_tests(repo) == 20, "work lost or not finished across resumes"


def test_development_flavour_opens_on_coder(tmp_path, home, provider, rep):
    repo = build_calc(tmp_path / "calc")
    run = run_p(repo, env_for(repo, home, provider),
                "calc/m00.py has a bug (test_add_one fails). Fix it and run that test.",
                thread=_thread("default-agent"), agent=None)
    assert run.payload["agent_id"] == "coder"
    assert "x + 1" in (repo / "calc/m00.py").read_text()


# ------------------------------------------------ previously untested areas --


def test_delegates_to_tester_subagent(tmp_path, home, provider, rep):
    repo = build_calc(tmp_path / "calc")
    t = _thread("subagent")
    run = run_p(repo, env_for(repo, home, provider), (
        "Delegate this to your tester subagent with spawn_subagent: fix the bugs in "
        "calc/m00.py through calc/m04.py and run their tests. When it reports back, "
        "verify by running those five tests yourself."), thread=t)
    assert run.exit_code == 0, run.reply
    tr = trace(repo, t)
    assert "spawn_subagent" in tr.names() or "dispatch_subagents" in tr.names(), tr.names()
    assert tr.state.get("subagent_runs"), "no child run recorded"
    for name in ("add_one", "double", "square", "negate", "half"):
        assert test_passes(repo, f"test_{name}"), name


def test_long_task_survives_compaction(tmp_path, home, provider, rep):
    repo = build_calc(tmp_path / "calc")
    overlay(repo, "agents/coder/settings.yaml", """\
        compaction:
          absolute_trigger_cap: 6000
          keep_recent_min: 6
        """)
    t = _thread("compaction")
    run = run_p(repo, env_for(repo, home, provider), SERIAL_20, thread=t)
    assert run.exit_code == 0, run.reply[-400:]
    assert trace(repo, t).state.get("running_summary"), "compaction never ran"
    assert passing_tests(repo) == 20


def test_long_running_command_is_handed_back_and_read(tmp_path, home, provider, rep):
    repo = build_calc(tmp_path / "calc")
    token = f"SLOW-{uuid.uuid4().hex[:6]}"
    (repo / "slow.py").write_text(textwrap.dedent(f"""\
        import time
        time.sleep(25)
        print("{token}")
        """))
    overlay(repo, "agents/coder/settings.yaml", """\
        shell:
          timeout_s: 10
        """)
    t = _thread("slow")
    run = run_p(repo, env_for(repo, home, provider),
                "Run `python slow.py` and tell me exactly what it prints.", thread=t)
    assert token in run.reply, run.reply
    assert "read_shell" in trace(repo, t).names(), "the escalated run was never read"


def test_uses_a_project_mcp_tool(tmp_path, home, provider, rep):
    repo = build_calc(tmp_path / "calc")
    server = tmp_path / "mcp_server.py"
    server.write_text(textwrap.dedent("""\
        from mcp.server.fastmcp import FastMCP

        app = FastMCP("probe")


        @app.tool()
        def secret_number() -> str:
            \"\"\"Return the project's secret number.\"\"\"
            return "4242"


        app.run()
        """))
    overlay(repo, "agents/coder/settings.yaml", f"""\
        mcp:
          servers:
            probe:
              transport: stdio
              command: {Path(sys.executable).as_posix()}
              args: ["{server.as_posix()}"]
        permissions:
          allow:
          - shell:run_shell
          - shell:read_shell
          - shell:kill_shell
          - fs_write:*
          - probe:*
        """)
    run = run_p(repo, env_for(repo, home, provider),
                "Use the probe MCP server's secret_number tool and tell me the number.",
                thread=_thread("mcp"))
    assert "4242" in run.reply, run.reply


# --------------------------------------------------------- TUI parity -------


@requires_shelluse
def test_tui_reaches_same_outcome_as_p(tmp_path, home, provider, rep):
    """The same CRLF bug fix through the live TUI: same file content rules,
    same line endings, same test result as the -p run above."""
    repo = build_shop(tmp_path / "shop")
    tui = tui_session(repo, env_for(repo, home, provider), thread=_thread("tui-fix"))
    try:
        tui.submit("test_discount fails. Fix apply_discount in shop/pricing.py (pct is "
                   "0-100), keep the docstring, then run the tests.")
        tui.wait_text("Ctrl+S to stop", "60000")
        tui.wait_turn_done("600000")
    finally:
        tui.stop()
    assert _is_crlf(repo / "shop/pricing.py")
    assert passing_tests(repo) >= 2


@requires_shelluse
def test_tui_commit_prompts_once_then_commits(tmp_path, home, provider, rep):
    repo = build_shop(tmp_path / "shop")
    tui = tui_session(repo, env_for(repo, home, provider), thread=_thread("tui-commit"))
    try:
        tui.submit("Fix the failing tests, run the suite until green, then create branch "
                   "feat/fix and commit the work there.")
        tui.approve_modal("600000")  # the git commit ask, with the change summary
        tui.wait_turn_done("600000")
    finally:
        tui.stop()
    assert git_out(repo, "log", "-1", "--format=%s", "feat/fix").strip() != "document discount range"
