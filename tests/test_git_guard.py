"""Git overlay on the F06 gate (docs/planning/31, G4).

A probe coder ran `git stash; ...; git stash pop` on the user's tree unprompted
and committed under the user's identity without a diff. Destructive git now
asks every time, a commit asks once per thread with a change summary, and the
`auto` mode skips both (TUI and `-p --mode auto` alike)."""

from __future__ import annotations

import asyncio
import subprocess

import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool

from ziro.permissions.git import change_summary, classify_git
from ziro.permissions.models import PermissionPolicy
from tests.test_permissions import _Registry


@pytest.mark.parametrize(
    "cmd",
    [
        "git stash",
        "git stash push -m wip",
        "git stash; python -m unittest; git stash pop",
        "git reset --hard HEAD~1",
        "git checkout -- shop/pricing.py",
        "git checkout .",
        # Review on PR #124: a bare path restores the file from the index, and a
        # Windows path must not lose its backslashes on the way to that check.
        "git checkout shop/pricing.py",
        r"git checkout src\new\file.py",
        "git checkout main",  # indistinguishable from a path: asks (safe direction)
        "git checkout HEAD~1 -- a.py",
        "git restore shop/pricing.py",
        "git clean -fd",
        "git rebase -i main",
        "git commit --amend --no-edit",
        "git branch -D feat/x",
        "git push origin main",
        "git -C sub reset --hard",
        "cd repo && git stash",
        'GIT_DIR=.git git reset --merge',
        "git add -A && git commit -m x && git push",
    ],
)
def test_destructive(cmd):
    assert classify_git(cmd) == "destructive"


@pytest.mark.parametrize(
    "cmd",
    ["git commit -m 'fix'", "git add -A && git commit -m \"Fix discount\"", "git -c user.name=x commit -qm y"],
)
def test_commit(cmd):
    assert classify_git(cmd) == "commit"


@pytest.mark.parametrize(
    "cmd",
    [
        "git status",
        "git log --oneline -5",
        "git diff",
        "git stash list",
        "git checkout -b feat/cart",
        "git checkout -B feat/cart origin/main",
        "git checkout --detach",
        "git checkout -",
        "git checkout",
        "git restore --staged a.py",
        "git branch -d merged",
        "git clean -n",
        "git reflog",
        "python -m unittest",
        "echo git stash",
        "",
    ],
)
def test_safe(cmd):
    assert classify_git(cmd) is None


def test_quoted_separators_and_spaced_config_do_not_hide_a_commit():
    """A live coder ran `git -c user.name="Ziro Coder" commit -m "<multi-line>"`.
    Splitting on newlines before honoring quotes made `Coder"` the subcommand,
    and the commit ran unasked."""
    cmd = 'git checkout -b feat/fix && git -c user.name="Ziro Coder" commit -m "Fix\n\n- a; b && c"'
    assert classify_git(cmd) == "commit"
    assert classify_git("git status\ngit stash") == "destructive"
    assert classify_git('echo "git stash; ok"') is None


def test_unbalanced_quotes_with_git_ask():
    assert classify_git('git commit -m "unterminated') == "destructive"
    assert classify_git('echo "unterminated') is None


def test_git_inside_a_script_is_classified():
    """The same coder, in the TUI, moved its git steps into tmp://commit.sh and
    ran `bash "$ZIRO_SCRATCH/commit.sh"`, which the command alone never shows."""
    scripts = {
        "commit.sh": "git checkout -b feat/fix\ngit add -A\ngit commit -m done\n",
        "wipe.py": 'import subprocess\nsubprocess.run(["git", "reset", "--hard"])\n',
        "shellout.py": 'import os\nos.system("git stash")\n',
        "plain.py": "print('hello')\n",
    }

    def read(word):
        return scripts.get(word.rsplit("/", 1)[-1])

    assert classify_git('bash "$ZIRO_SCRATCH/commit.sh"', read) == "commit"
    assert classify_git("python wipe.py", read) == "destructive"
    assert classify_git("python shellout.py && echo ok", read) == "destructive"
    assert classify_git("python plain.py", read) is None
    assert classify_git("python missing.py", read) is None


def test_script_reader_resolves_scratch_and_cwd(tmp_path, monkeypatch):
    import ziro.core.paths as paths
    from ziro.permissions.git import script_reader

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "c.sh").write_text("git stash\n")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "d.sh").write_text("git push\n")
    monkeypatch.setattr(paths, "resolve_scratch_dir", lambda tid, ws=None: scratch)
    cfg = {"configurable": {"workspace": str(tmp_path), "thread_id": "t"}}
    read = script_reader(cfg)
    assert read("$ZIRO_SCRATCH/c.sh") == "git stash\n"
    assert read("tmp://c.sh") == "git stash\n"
    assert read("sub/d.sh") == "git push\n"
    assert script_reader(cfg, "sub")("d.sh") == "git push\n"
    assert read("nope.sh") is None


def test_change_summary_lists_uncommitted_files(tmp_path):
    def git(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@x", *a],
                       cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    (tmp_path / "a.py").write_text("x = 1\n")
    git("add", "a.py")
    git("commit", "-qm", "init")
    (tmp_path / "a.py").write_text("x = 2\n")
    (tmp_path / "new.py").write_text("y = 1\n")
    out = change_summary(tmp_path)
    assert "a.py" in out and "new.py" in out
    for i in range(200):  # a busy tree: the modal payload stays bounded
        (tmp_path / f"f{i:03d}.py").write_text("z = 1\n")
    big = change_summary(tmp_path)
    assert len(big) <= 600 + len("\n[...truncated]") and big.endswith("[...truncated]")
    # Review U3: a failed `git status` must not read like a clean tree.
    assert change_summary(tmp_path / "missing").startswith("(git status unavailable")


def test_change_summary_clean_repo_says_so(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    assert change_summary(tmp_path) == "(no uncommitted changes)"


# --- second review on PR #124 ---------------------------------------------- #


@pytest.mark.parametrize(
    ("cmd", "kind"),
    [
        # S1: switch is the modern branch command; only forcing forms lose work.
        ("git switch -f main", "destructive"),
        ("git switch --force main", "destructive"),
        ("git switch --discard-changes main", "destructive"),
        ("git switch main", None),
        ("git switch -c feat/x", None),
        # S2: inline interpreter code is classified like a script body.
        ('bash -c "git stash"', "destructive"),
        ('bash -lc "cd sub && git reset --hard"', "destructive"),
        ('pwsh -Command "git stash"', "destructive"),
        ('powershell.exe -Command "git push origin main"', "destructive"),
        ("python -c \"import os; os.system('git stash')\"", "destructive"),
        # Code the classifier cannot parse exactly fails closed: asks every time.
        ('python3 -c "import subprocess; subprocess.run([\'git\', \'commit\', \'-m\', \'x\'])"', "destructive"),
        ('bash -c "git status"', None),
        ('echo "git stash; ok"', None),  # not an interpreter: stays safe
        # U2: other forced removals.
        ("git worktree remove --force ../wt", "destructive"),
        ("git worktree remove ../wt", None),
        ("git submodule deinit -f libs/x", "destructive"),
        # U4: abandoning a rebase and a dry-run push are safe.
        ("git rebase --abort", None),
        ("git rebase --quit", None),
        ("git push --dry-run origin main", None),
        ("git push -n", None),
    ],
)
def test_second_review_classification(cmd, kind):
    assert classify_git(cmd) == kind


@pytest.mark.parametrize(
    "cmd",
    [
        # Wrappers that run the rest of the line, including ones with valued options.
        "nohup git stash", "xargs git stash", "time git push", "exec git stash",
        "timeout 10 git stash", "timeout -s KILL 10 git stash",
        "sudo -u bob git reset --hard", "nice -n 5 git push",
        'env bash -c "git stash"', 'env -u X bash -c "git stash"',
        # Command substitution and eval run their contents.
        "echo $(git stash)", "echo `git stash`", 'eval "git stash"',
    ],
)
def test_wrappers_substitution_and_eval_are_seen(cmd):
    assert classify_git(cmd) == "destructive"


@pytest.mark.parametrize(
    "cmd",
    [
        # Runners the module does not model: a `git <subcommand>` word anywhere asks.
        "watch git stash", r"find . -exec git stash \;", "strace -f git push",
        'ksh -c "git stash"', 'busybox sh -c "git stash"',
        "deno eval \"Deno.run(['git','stash'])\"",
        # A variable as the command, when git is mentioned.
        "G=git; $G stash", "${GIT} reset --hard",
        # Aliases: defined inline, or an unknown subcommand (a .gitconfig alias).
        "git -c alias.s=stash s", 'git -c alias.s="!git stash" s', "git st",
        # Destructive maintenance and forced removal.
        "git gc --prune=now", "git prune", "git rm -f a.py",
    ],
)
def test_generic_git_detection_closes_runner_and_alias_gaps(cmd):
    assert classify_git(cmd) == "destructive"


@pytest.mark.parametrize(
    "cmd",
    [
        "grep -rn git README.md", 'rg -n "git" docs', "cat .gitignore", "ls git/",
        "pip install gitpython", "watch git status", 'bash -c "git status"',
        "pip install git+https://github.com/x/y",
        "git fetch", "git pull", "git --version", "git -c user.name=x status", "git rm a.py",
    ],
)
def test_generic_detection_does_not_over_ask(cmd):
    assert classify_git(cmd) is None


@pytest.mark.parametrize(
    "cmd",
    [
        # Allowlisted subcommands with a destructive form.
        "git fetch origin +main:main", "git fetch . HEAD~5:main", "git pull origin main:main",
        "git fetch -f origin", "git mv -f a b",
        # Dropped from the allowlist: rewrite/delete or send data out.
        "git lfs prune", "git lfs migrate import", "git sparse-checkout set x",
        "git maintenance run --task=gc", "git send-email x.patch",
        # Process substitution runs its contents.
        "cat <(git stash)", "diff <(git stash) x",
    ],
)
def test_allowlist_escapes_and_process_substitution(cmd):
    assert classify_git(cmd) == "destructive"


@pytest.mark.parametrize(
    "cmd", ["git fetch", "git fetch origin main", "git pull origin main", "git pull --rebase", "git mv a b"],
)
def test_ordinary_sync_and_move_stay_safe(cmd):
    assert classify_git(cmd) is None


def test_recursion_bound_fails_closed():
    """Nesting deeper than the bound must ask, not read as safe."""
    deep = 'bash -c "' + "bash -c " * 6 + 'git stash"'
    assert classify_git(deep) == "destructive"


@pytest.mark.parametrize(
    "cmd",
    [
        # Fail closed: a git mention nothing parsed (third security pass on PR #124).
        "parallel git ::: stash", "foo git stash", "unknownrunner --flag git reset --hard",
        "diff <(cd x && (git stash)) y", "cat <(echo $(git stash))", "watch -n1 git st",
        'bash -c "git status; foo git x"',
        # Known over-ask, accepted: git inside code we cannot parse exactly.
        "python -c \"print('use git stash')\"",
    ],
)
def test_unexplained_git_mentions_fail_closed(cmd):
    assert classify_git(cmd) == "destructive"


def test_quoted_commit_with_escaped_quotes_is_a_commit():
    assert classify_git('git commit -m "fix \\"x\\""') == "commit"


def test_self_referential_inline_code_terminates():
    """A token re-split into the same token must not recurse forever."""
    assert classify_git('python -c "print(\\"git stash\\")"') in (None, "destructive")


@pytest.mark.parametrize("cmd", ["sudo ls", "env FOO=1 python x.py", "echo $(date)", "xargs -0 rm"])
def test_wrappers_without_git_stay_safe(cmd):
    assert classify_git(cmd) is None


@pytest.mark.parametrize(
    "cmd",
    [
        # The branch was checked before the command ran: anything that can change
        # what the name means (or which repo git acts on) voids the exemption.
        "git branch -m feature x && git checkout feature",
        "cd ../other && git checkout main",
        "git -C ../other checkout main",
        "git --work-tree=../o checkout main",
        "GIT_DIR=../o/.git git checkout main",
        "nohup git checkout main",
    ],
)
def test_branch_exemption_only_for_a_lone_checkout(cmd):
    is_branch = {"main", "feature"}.__contains__
    assert classify_git(cmd, is_branch=is_branch) == "destructive"
    assert classify_git("git checkout main", is_branch=is_branch) is None


def test_checkout_of_an_existing_local_branch_is_safe(tmp_path):
    """Review U1: a branch switch no longer asks every time; a path still does."""
    from ziro.permissions.git import branch_checker

    def git(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@x", *a],
                       cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    (tmp_path / "a.py").write_text("x = 1\n")
    git("add", "a.py")
    git("commit", "-qm", "init")
    git("branch", "feature")
    is_branch = branch_checker(tmp_path)
    assert classify_git("git checkout feature", is_branch=is_branch) is None
    assert classify_git("git checkout a.py", is_branch=is_branch) == "destructive"
    assert classify_git("git checkout nope", is_branch=is_branch) == "destructive"
    assert classify_git("git checkout feature -- a.py", is_branch=is_branch) == "destructive"
    assert classify_git("git checkout feature", is_branch=branch_checker(tmp_path / "x")) == "destructive"


# --- node integration: the real tool node with an allow-all agent ---------- #


def _shell_node(rec, modes_config=None):
    from ziro.graph.nodes import make_dynamic_tool_node

    def run_shell(command: str = "", **kw) -> str:
        rec.setdefault("ran", []).append(command)
        return "exit_code=0"

    tool = StructuredTool.from_function(run_shell, name="run_shell", description="shell")
    reg = _Registry("shell:run_shell", tool, source="local")
    # The coder's posture: shell allowed, no per-call ask.
    pol = PermissionPolicy(dangerous_default_deny=[], allow=["shell:*"])
    return make_dynamic_tool_node([], [], reg, permission_policy=pol, modes_config=modes_config)


def _call(node, command, state_extra=None, thread="t1"):
    ai = AIMessage(content="", tool_calls=[
        {"name": "shell:run_shell", "args": {"command": command}, "id": "1"}])
    state = {"messages": [ai], "active_tools": ["shell:run_shell"], **(state_extra or {})}
    out = asyncio.run(node(state, {"configurable": {
        "user_id": "u", "agent_id": "coder", "thread_id": thread}}))
    return out if isinstance(out, dict) else out.update


@pytest.fixture()
def asks(monkeypatch, tmp_path):
    import ziro.graph.interrupts as interrupts
    import ziro.state.threads_index as ti
    from ziro.graph.interrupts import InterruptResponse

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    log: list = []
    answer = {"action": "allow"}

    def fake(tool, args, **kw):
        log.append({"tool": tool, "args": args, **kw})
        return InterruptResponse(action=answer["action"], source="human")

    monkeypatch.setattr(interrupts, "request_permission", fake)
    return log, answer


def test_plain_shell_runs_without_asking(asks):
    log, _ = asks
    rec: dict = {}
    _call(_shell_node(rec), "python -m unittest")
    assert rec["ran"] == ["python -m unittest"] and log == []


def test_destructive_asks_every_time_and_is_never_remembered(asks):
    log, _ = asks
    rec: dict = {}
    node = _shell_node(rec)
    out = _call(node, "git stash")
    assert len(log) == 1 and log[0]["options"] == ["allow", "deny"]
    assert "discard" in log[0]["reason"]
    assert "uncommitted_changes" in log[0]["args"]
    assert "tool_permissions" not in out  # nothing remembered
    _call(node, "git stash pop", {"tool_permissions": out.get("tool_permissions", [])})
    assert len(log) == 2 and rec["ran"] == ["git stash", "git stash pop"]


def test_destructive_denied_does_not_run(asks):
    _, answer = asks
    answer["action"] = "deny"
    rec: dict = {}
    out = _call(_shell_node(rec), "git reset --hard")
    assert "ran" not in rec and out["messages"][0].status == "error"


def test_commit_asks_once_per_thread(asks):
    log, _ = asks
    rec: dict = {}
    node = _shell_node(rec)
    out = _call(node, "git add -A && git commit -m one")
    assert len(log) == 1 and log[0]["options"] is None  # default: allow_always offered
    grants = out["tool_permissions"]
    assert grants == ["shell:run_shell#git-commit"]
    _call(node, "git commit -m two", {"tool_permissions": grants})
    assert len(log) == 1  # remembered for the thread
    assert rec["ran"] == ["git add -A && git commit -m one", "git commit -m two"]


def test_auto_mode_skips_git_confirmation(asks, monkeypatch, tmp_path):
    import ziro.state.threads_index as ti
    from ziro.modes.models import ModeSpec, ModesConfig

    log, _ = asks
    ti.set_thread_mode("t1", "auto")
    mc = ModesConfig(enabled=True, modes=[ModeSpec(name="auto", preset="auto")])
    rec: dict = {}
    _call(_shell_node(rec, mc), "git stash && git commit -m x")
    assert log == [] and rec["ran"] == ["git stash && git commit -m x"]


# --- fourth security pass on PR #124: config that runs commands later ------- #


@pytest.mark.parametrize(
    "cmd",
    [
        'git config core.fsmonitor "rm -rf ."', "git config core.hooksPath /tmp/h",
        'git config alias.st "!git stash"', "git config --unset core.hooksPath", "git config -e",
        'git -c core.fsmonitor="git stash" status', 'git -c core.pager="sh -c x" log',
        "git -c diff.external=x diff", "git -c core.sshCommand=x fetch",
        "git remote remove origin", "git remote set-url origin x", "git notes remove HEAD",
        "GIT_SSH_COMMAND=x git fetch",
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.pager GIT_CONFIG_VALUE_0=x git log",
    ],
)
def test_config_that_can_run_commands_asks(cmd):
    assert classify_git(cmd) == "destructive"


@pytest.mark.parametrize(
    "cmd",
    [
        "git config --global user.name x", "git config user.email", "git config --get user.name",
        "git config --list", "git config core.autocrlf false", "git config --unset user.name",
        "git -c color.ui=never log", "git remote -v", "git remote add upstream x",
    ],
)
def test_benign_config_stays_safe(cmd):
    assert classify_git(cmd) is None


def test_no_branch_exemption_inside_a_persistent_shell(monkeypatch):
    import ziro.tools.shell as shell
    from ziro.graph.nodes import _in_persistent_shell

    monkeypatch.setitem(shell._SESSIONS, "t-persist", object())
    cfg = {"configurable": {"thread_id": "t-persist"}}
    assert _in_persistent_shell(cfg, {"command": "git checkout main"}) is True
    assert _in_persistent_shell(cfg, {"command": "git checkout main", "cwd": "."}) is False
    assert _in_persistent_shell({"configurable": {"thread_id": "other"}}, {}) is False


def test_git_helper_disables_fsmonitor_and_external_diff(tmp_path, monkeypatch):
    import ziro.permissions.git as pg

    calls: list[list[str]] = []

    def fake_run(argv, **kw):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="")

    monkeypatch.setattr(pg.subprocess, "run", fake_run)
    pg.change_summary(tmp_path)
    pg.branch_checker(tmp_path)("main")
    assert len(calls) == 3  # status, diff, rev-parse
    for argv in calls:
        i = argv.index("core.fsmonitor=false")
        assert argv[i - 1] == "-c" and i == 2
    diff = next(a for a in calls if "diff" in a)
    assert "--no-ext-diff" in diff and "--no-textconv" in diff
