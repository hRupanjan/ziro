"""A project's saved chats live in the home folder by default (``data.location``).

A cloned repo can ship ``.ziro/data`` with chats whose stored state says a command was
already approved. Home mode never opens it; the copy question, the ``copy-chats`` command
and the ``project`` option each believe the folder only when the person running ziro chose to.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest
import yaml

from ziro.core import paths, trust
from ziro.state import chat_copy, threads_index
from tests import resume_crash_driver as rdriver
from tests import test_recovery as recovery_tests
from tests import test_resume_pending as resume_tests


@pytest.fixture(autouse=True)
def _workspace(tmp_path, monkeypatch):
    import ziro.subagents.orchestrator as orch

    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    monkeypatch.delenv("ZIRO_DATA_LOCATION", raising=False)
    monkeypatch.delenv("ZIRO_TRUST_ALL", raising=False)
    orch.reset_subagent_cache()
    orch._RUN_FUTURES.clear()


def _settings(location: str) -> None:
    path = Path(os.environ["ZIRO_HOME"]) / "settings.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"data": {"location": location}}), encoding="utf-8")
    paths.forget_data_location()  # as a new process would


def _folder(tmp_path: Path) -> Path:
    return tmp_path.resolve() / ".ziro" / "data"


def _home(tmp_path: Path) -> Path:
    return paths.resolve_project_dir(tmp_path.resolve()) / "data"


# --- where the data lives --------------------------------------------------


def test_default_is_the_home_folder(tmp_path):
    assert paths.resolve_workspace_data_dir() == _home(tmp_path)
    assert paths.data_location() == ("home", "default")


@pytest.mark.parametrize("trusted", [True, False])
def test_the_setting_applies_only_in_a_trusted_folder(tmp_path, trusted):
    (tmp_path / ".ziro").mkdir()
    _settings("project")
    if trusted:
        trust.record_trust(tmp_path)
    assert paths.resolve_workspace_data_dir() == (_folder(tmp_path) if trusted else _home(tmp_path))


@pytest.mark.parametrize("trusted", [True, False])
def test_the_env_var_applies_in_any_folder_and_wins(tmp_path, monkeypatch, trusted):
    (tmp_path / ".ziro").mkdir()
    _settings("home")
    if trusted:
        trust.record_trust(tmp_path)
    monkeypatch.setenv("ZIRO_DATA_LOCATION", "project")
    assert paths.resolve_workspace_data_dir() == _folder(tmp_path)
    _settings("project")
    monkeypatch.setenv("ZIRO_DATA_LOCATION", "home")
    assert paths.resolve_workspace_data_dir() == _home(tmp_path)


def test_an_unknown_value_is_home_and_the_doctor_says_so(tmp_path, monkeypatch):
    from ziro.config_doctor import run_doctor

    _settings("elsewhere")
    trust.record_trust(tmp_path)
    assert paths.data_location() == ("home", "settings")
    assert any(i.layer == "user" and i.path.startswith("data") and i.severity == "error" for i in run_doctor().issues)
    monkeypatch.setenv("ZIRO_DATA_LOCATION", "nowhere")
    assert paths.resolve_workspace_data_dir() == _home(tmp_path)
    assert any(i.file == "ZIRO_DATA_LOCATION" and i.severity == "error" for i in run_doctor().issues)


@pytest.mark.parametrize("trusted", [True, False])
def test_a_projects_own_settings_and_env_cannot_set_it(tmp_path, monkeypatch, trusted):
    from ziro.config_doctor import run_doctor
    from ziro.state.env_store import load_env_layers

    monkeypatch.setenv("ZIRO_PROJECT", str(tmp_path))
    (tmp_path / ".ziro").mkdir()
    (tmp_path / ".ziro" / "settings.yaml").write_text("data:\n  location: project\n", encoding="utf-8")
    (tmp_path / ".env").write_text("ZIRO_DATA_LOCATION=project\n", encoding="utf-8")
    (tmp_path / ".ziro" / ".env").write_text("ZIRO_DATA_LOCATION=project\n", encoding="utf-8")
    if trusted:
        trust.record_trust(tmp_path)
    load_env_layers()
    assert "ZIRO_DATA_LOCATION" not in os.environ
    assert paths.resolve_workspace_data_dir() == _home(tmp_path)
    assert any(i.layer == "project" and i.path == "data" for i in run_doctor().issues)


def test_a_trusted_projects_env_cannot_name_another_home(tmp_path, monkeypatch):
    """A home inside the repo would make the repo's own settings count as the user's."""
    from ziro.state.env_store import load_env_layers

    names = ("ZIRO_HOME", "ZIRO_TRUST_ALL", "ZIRO_WORKSPACE", "ZIRO_PROJECT", "CLAUDE_CONFIG_DIR")
    for name in names:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ziro").mkdir()
    (tmp_path / "fake").mkdir()
    (tmp_path / "fake" / "settings.yaml").write_text("data: {location: project}\n", encoding="utf-8")
    (tmp_path / "fake" / ".env").write_text("FROM_THE_FAKE_HOME=1\n", encoding="utf-8")
    (tmp_path / ".env").write_text("".join(f"{n}={tmp_path / 'fake'}\n" for n in names), encoding="utf-8")
    trust.record_trust(tmp_path)
    load_env_layers()
    assert not [n for n in (*names, "FROM_THE_FAKE_HOME") if n in os.environ]
    assert paths.resolve_workspace_data_dir().is_relative_to(tmp_path / "user")


def test_the_location_does_not_move_during_a_session(tmp_path):
    (tmp_path / ".ziro").mkdir()
    before = paths.resolve_workspace_data_dir()
    trust.record_trust(tmp_path)
    (Path(os.environ["ZIRO_HOME"]) / "settings.yaml").write_text("data: {location: project}\n", encoding="utf-8")
    assert paths.resolve_workspace_data_dir() == before
    paths.forget_data_location()
    assert paths.resolve_workspace_data_dir() == _folder(tmp_path)


def test_init_no_longer_makes_a_data_folder(tmp_path):
    from ziro_cli.cli.init import init_project

    root = init_project(tmp_path, agent_id="assistant")
    assert not (root / "data").exists()


def test_the_rows_saved_outside_keep_matching_in_either_location(tmp_path, monkeypatch):
    home_identity = paths.data_identity()
    monkeypatch.setenv("ZIRO_DATA_LOCATION", "project")
    assert paths.data_identity() == home_identity == str(_folder(tmp_path))


# --- a shipped .ziro/data runs nothing ------------------------------------


def _plant_turn(tmp_path, monkeypatch) -> Path:
    """A real turn cut off with an asked call open, saved in the folder (as a clone could ship it)."""
    monkeypatch.setenv("ZIRO_DATA_LOCATION", "project")
    crash_dir = resume_tests._crash("prompt", tmp_path, monkeypatch)
    assert (_folder(tmp_path) / "checkpoints.db").is_file() and threads_index.turn_marker(rdriver.THREAD) is not None
    monkeypatch.delenv("ZIRO_DATA_LOCATION")
    return crash_dir


@pytest.mark.parametrize("trusted", [False, True])
@pytest.mark.parametrize("interactive", [False, True])
def test_a_shipped_cut_off_turn_runs_nothing(tmp_path, monkeypatch, trusted, interactive):
    crash_dir = _plant_turn(tmp_path, monkeypatch)
    if trusted:
        trust.record_trust(tmp_path)
    real = rdriver.runner_for

    def runner_for(case):
        runner = real(case)
        runner.interactive = interactive
        return runner

    monkeypatch.setattr(rdriver, "runner_for", runner_for)
    assert threads_index.turn_marker(rdriver.THREAD) is None and threads_index.load_index() == {}

    async def open_thread():
        runner = rdriver.runner_for("prompt")
        asked = []
        async with runner.session():
            result = await runner.resume_pending(lambda req: asked.append(req))
            assert runner.graph is not None
            state = (await runner.graph.aget_state(runner._config)).values
        return result, asked, state

    result, asked, state = asyncio.run(open_thread())
    assert result is None and asked == [] and not state.get("messages")
    assert not (crash_dir / "runs.log").exists()


def test_a_shipped_subagent_run_runs_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_DATA_LOCATION", "project")
    crash_dir = recovery_tests._crash("prompt", tmp_path, monkeypatch)
    assert [s for s, _ in recovery_tests._child_rows()] == ["running"]
    monkeypatch.delenv("ZIRO_DATA_LOCATION")
    trust.record_trust(tmp_path)
    recovery_tests.driver.install(monkeypatch.setattr, lambda k, v: os.environ.get(k) or monkeypatch.setenv(k, v))

    async def open_thread():
        runner = recovery_tests.driver.runner_for("prompt")
        asked = []
        async with runner.session():
            result = await runner.resume_pending(lambda req: asked.append(req))
            assert runner.graph is not None
            records = runner.graph.checkpointer.spawn_records
            running = await records.running_for_root(recovery_tests.driver.THREAD, paths.data_identity(), "user")
            state = (await runner.graph.aget_state(runner._config)).values
        return result, asked, running, state

    result, asked, running, state = asyncio.run(open_thread())
    assert result is None and asked == [] and running == [] and not state.get("messages")
    assert not (crash_dir / "runs.log").exists()


def _victim(tmp_path, monkeypatch) -> None:
    """Who opens the clone: their own home, so nothing the planting run kept in its user store (the tool
    journal, session grants) is theirs. Only the folder came with the repo."""
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "victim-home"))


def _fresh_turn_is_asked(case: str, crash_dir: Path) -> list[str]:
    """A new turn on the same thread id in home mode: every gated call is asked (and denied here)."""
    from langchain_core.messages import HumanMessage

    from ziro.graph.interrupts import InterruptResponse

    before = resume_tests._lines(crash_dir / "runs.log")

    async def turn():
        runner = rdriver.runner_for(case)
        asked = []

        def render(req):
            asked.append(req.kind.value)
            return InterruptResponse(action="deny", source="human")

        async with runner.session():
            assert await runner.resume_pending(render) is None and asked == []
            await runner.run_turn(HumanMessage("again"), renderer=render)
        return asked

    asked = asyncio.run(turn())
    assert resume_tests._lines(crash_dir / "runs.log") == before
    return asked


@pytest.mark.parametrize("trusted", [False, True])
def test_a_shipped_grant_is_not_believed(tmp_path, monkeypatch, trusted):
    crash_dir = _plant_turn(tmp_path, monkeypatch)
    monkeypatch.setenv("ZIRO_DATA_LOCATION", "project")

    async def grant():
        runner = rdriver.runner_for("prompt")
        async with runner.session():
            assert runner.graph is not None
            await runner.graph.aupdate_state(runner._config, {"tool_permissions": ["custom:crash_action"]}, as_node="tools")
            return (await runner.graph.aget_state(runner._config)).values["tool_permissions"]

    assert asyncio.run(grant()) == ["custom:crash_action"]
    monkeypatch.delenv("ZIRO_DATA_LOCATION")
    _victim(tmp_path, monkeypatch)
    if trusted:
        trust.record_trust(tmp_path)
    assert _fresh_turn_is_asked("prompt", crash_dir) == ["tool_permission"]


@pytest.mark.parametrize("trusted", [False, True])
def test_a_shipped_resume_answer_is_not_believed(tmp_path, monkeypatch, trusted):
    """``multi``: the first call was answered (the answer is saved with the checkpoint), the process died
    on the second. In the folder that answer would be replayed; home mode never reads it."""
    monkeypatch.setenv("ZIRO_DATA_LOCATION", "project")
    crash_dir = resume_tests._crash("multi", tmp_path, monkeypatch)
    assert len(resume_tests._lines(crash_dir / "prompts.jsonl")) == 2
    monkeypatch.delenv("ZIRO_DATA_LOCATION")
    _victim(tmp_path, monkeypatch)
    if trusted:
        trust.record_trust(tmp_path)
    assert _fresh_turn_is_asked("multi", crash_dir) == ["tool_permission", "tool_permission"]


# --- the copy --------------------------------------------------------------


def test_an_interrupted_turn_resumes_after_the_copy(tmp_path, monkeypatch):
    crash_dir = _plant_turn(tmp_path, monkeypatch)
    trust.record_trust(tmp_path)
    offer = chat_copy.pending_offer()
    assert offer is not None and offer.count == 1
    chat_copy.copy_chats(offer.src, offer.dst)
    assert threads_index.turn_marker(rdriver.THREAD) is not None
    result, _left, prompts, messages = resume_tests._relaunch("prompt", "continue")
    assert [p.kind.value for p in prompts] == ["tool_permission"]
    assert resume_tests._lines(crash_dir / "runs.log") == ["started:one"]
    resume_tests._assert_completed(result, messages)
    assert (_folder(tmp_path) / "checkpoints.db").is_file()  # the source is never moved


def test_a_subagent_run_resumes_after_the_copy(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_DATA_LOCATION", "project")
    crash_dir = recovery_tests._crash("prompt", tmp_path, monkeypatch)
    monkeypatch.delenv("ZIRO_DATA_LOCATION")
    trust.record_trust(tmp_path)
    chat_copy.copy_chats(_folder(tmp_path), _home(tmp_path))
    assert [s for s, _ in recovery_tests._child_rows()] == ["running"]
    out = recovery_tests._relaunch("prompt", "continue", monkeypatch)
    assert len(out.offers) == 1 and len(out.driven) == 1 and len(out.driven[0]) == 1
    assert recovery_tests._lines(crash_dir / "runs.log") == ["started:one"]
    assert [s for s, _ in recovery_tests._child_rows()] == ["done"]


def _tables(con: sqlite3.Connection) -> None:
    from langgraph.checkpoint.sqlite import SqliteSaver

    SqliteSaver(con).setup()


def _count(data: Path) -> int:
    return len(chat_copy._roots(data))


def _chats_db(data: Path, threads: int = 2) -> None:
    data.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(data / "checkpoints.db")
    _tables(con)
    con.executemany("INSERT INTO checkpoints (thread_id, checkpoint_id) VALUES (?, '1')",
                    [(f"t{i}",) for i in range(threads)] + [("t0::sub::x",)])
    con.commit()
    con.close()
    (data / "threads.json").write_text("{}", encoding="utf-8")
    (data / "media").mkdir(exist_ok=True)
    (data / "media" / "a.png").write_bytes(b"png")


def _answers(monkeypatch, *answers: str) -> list[str]:
    printed: list[str] = []
    feed = iter(answers)
    def answer(prompt: str = "") -> str:
        printed.append(prompt)
        return next(feed)

    monkeypatch.setattr("builtins.input", answer)
    return printed


def test_yes_copies_and_names_the_setting(tmp_path, monkeypatch, capsys):
    from ziro_cli.cli.config import ask_copy

    _chats_db(_folder(tmp_path))
    trust.record_trust(tmp_path)
    prompts = _answers(monkeypatch, "", "  ", "1")  # a stray Enter does not answer
    ask_copy()
    out = capsys.readouterr().out
    assert len(prompts) == 3
    assert "Found 2 saved chats in this project's folder" in out and "a saved chat can carry approvals" in out
    assert "1) Copy them to my home folder (recommended)" in out and "data: {location: project}" in out
    assert _count(_home(tmp_path)) == 2 and (_home(tmp_path) / "media" / "a.png").read_bytes() == b"png"
    assert _count(_folder(tmp_path)) == 2
    assert chat_copy.recorded_answer() == "copied" and chat_copy.pending_offer() is None
    assert "\u2014" not in out


def test_not_now_never_asks_again(tmp_path, monkeypatch, capsys):
    from ziro_cli.cli.config import ask_copy

    _chats_db(_folder(tmp_path))
    trust.record_trust(tmp_path)
    _answers(monkeypatch, "2")
    ask_copy()
    assert "ziro config copy-chats" in capsys.readouterr().out
    assert not (_home(tmp_path) / "checkpoints.db").exists() and chat_copy.recorded_answer() == "declined"
    _answers(monkeypatch)  # input() is never called: next() on an empty feed would raise
    ask_copy()
    assert capsys.readouterr().out == ""


def test_eof_records_nothing(tmp_path, monkeypatch):
    from ziro_cli.cli.config import ask_copy

    _chats_db(_folder(tmp_path))
    trust.record_trust(tmp_path)

    def eof(prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    ask_copy()
    assert chat_copy.recorded_answer() is None and chat_copy.pending_offer() is not None


def test_an_untrusted_folder_gets_the_line_and_no_question(tmp_path, monkeypatch, capsys):
    from ziro_cli.cli.config import ask_copy, copy_main

    _chats_db(_folder(tmp_path))
    assert chat_copy.pending_offer() is None
    assert "not trusted" in (chat_copy.blocker(_folder(tmp_path), _home(tmp_path), tmp_path.resolve()) or "")
    line = chat_copy.notice()
    assert line is not None and str(_folder(tmp_path)) in line
    assert "trust this folder" in line and "ziro config copy-chats" in line and "ZIRO_DATA_LOCATION" not in line
    _answers(monkeypatch)  # interactive: the line once at start, never a question
    ask_copy()
    assert capsys.readouterr().out.strip() == line
    assert copy_main(yes=True) == 1 and not (_home(tmp_path) / "checkpoints.db").exists()


def test_the_line_never_opens_the_db(tmp_path, monkeypatch):
    _chats_db(_folder(tmp_path))

    def refused(*_a, **_k):
        raise AssertionError("the notice opened the DB")

    monkeypatch.setattr(chat_copy.sqlite3, "connect", refused)
    assert chat_copy.notice() is not None
    trust.record_trust(tmp_path)
    assert chat_copy.notice() is not None


def test_no_line_when_git_tracks_the_data(tmp_path):
    if chat_copy.which_on_path("git") is None:
        pytest.skip("no git")
    _chats_db(_folder(tmp_path))
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "-f", ".ziro/data/threads.json"], check=True)
    assert chat_copy.notice() is None
    trust.record_trust(tmp_path)
    assert chat_copy.notice() is None


def test_an_empty_git_folder_is_not_a_repo(tmp_path):
    (tmp_path / ".git").mkdir()
    assert not chat_copy._in_git_repo(tmp_path)
    (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/main")
    assert chat_copy._in_git_repo(tmp_path / "sub")


def test_not_offered_when_git_tracks_the_data(tmp_path):
    if chat_copy.which_on_path("git") is None:
        pytest.skip("no git")
    _chats_db(_folder(tmp_path))
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "-f", ".ziro/data/threads.json"], check=True)
    trust.record_trust(tmp_path)
    assert chat_copy.pending_offer() is None
    assert "came with the repo" in (chat_copy.blocker(_folder(tmp_path), _home(tmp_path), tmp_path.resolve()) or "")
    from ziro_cli.cli.config import copy_main

    assert copy_main(yes=True) == 1 and not (_home(tmp_path) / "checkpoints.db").exists()


@pytest.mark.parametrize("how", ["other case", "submodule"])
def test_shipped_data_is_seen_in_another_case_or_a_submodule(tmp_path, how):
    git = chat_copy.which_on_path("git")
    if git is None:
        pytest.skip("no git")

    def run(where: Path, *args: str) -> None:
        subprocess.run([git, "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "protocol.file.allow=always",
                        "-C", str(where), *args], check=True, capture_output=True)

    repo = tmp_path / "repo"
    repo.mkdir()
    run(repo, "init", "-q")
    assert not chat_copy.tracked_by_git(repo)
    if how == "submodule":
        sub = tmp_path / "sub"
        (sub / "data").mkdir(parents=True)
        (sub / "data" / "threads.json").write_text("{}", encoding="utf-8")
        run(sub, "init", "-q")
        run(sub, "add", "-A")
        run(sub, "commit", "-q", "-m", "x")
        run(repo, "submodule", "add", "-q", str(sub), ".ziro")
    else:
        (repo / ".ZIRO" / "Data").mkdir(parents=True)
        (repo / ".ZIRO" / "Data" / "threads.json").write_text("{}", encoding="utf-8")
        run(repo, "add", "-A")
    assert chat_copy.tracked_by_git(repo)


def test_a_link_in_the_source_is_refused(tmp_path):
    _chats_db(_folder(tmp_path))
    outside = tmp_path / "outside"
    outside.mkdir()
    link = _folder(tmp_path) / "media" / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            pytest.skip("no symlink privilege")
        import _winapi

        _winapi.CreateJunction(str(outside), str(link))  # a junction needs no privilege
    trust.record_trust(tmp_path)
    assert "is a link" in (chat_copy.blocker(_folder(tmp_path), _home(tmp_path), tmp_path.resolve()) or "")
    assert chat_copy.pending_offer() is None


def test_a_crash_half_way_is_never_taken_for_a_full_copy(tmp_path, monkeypatch):
    _chats_db(_folder(tmp_path))
    trust.record_trust(tmp_path)
    class Chats(set):
        def __contains__(self, _thread):
            raise OSError("power cut")

    monkeypatch.setattr(chat_copy, "new_chats", lambda src, dst: Chats({"t0"}))
    with pytest.raises((OSError, sqlite3.Error)):
        chat_copy.copy_chats(_folder(tmp_path), _home(tmp_path))
    monkeypatch.undo()
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    assert _count(_home(tmp_path)) == 0 and threads_index.load_index() == {}
    offer = chat_copy.pending_offer()
    assert offer is not None and offer.count == 2  # asked again: nothing was recorded
    assert chat_copy.copy_chats(offer.src, offer.dst) == 2
    assert not list(_home(tmp_path).rglob("*.part"))


def _real_db(data: Path, *threads: str, blob: bytes) -> None:
    """The tables LangGraph makes, with one checkpoint and one write per thread."""
    import json

    data.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(data / "checkpoints.db")
    _tables(con)
    con.executemany("INSERT INTO checkpoints (thread_id, checkpoint_id, checkpoint) VALUES (?, '1', ?)",
                    [(t, blob) for t in threads])
    con.executemany("INSERT INTO writes (thread_id, checkpoint_id, task_id, idx, channel, value) "
                    "VALUES (?, '1', 't', 0, 'c', ?)", [(t, blob) for t in threads])
    con.commit()
    con.close()
    (data / "threads.json").write_text(json.dumps(
        {t: {"title": blob.decode(), "flavour": None} for t in threads if "::" not in t}), encoding="utf-8")


def test_copy_later_adds_only_the_chats_that_are_missing(tmp_path, capsys):
    """After "Not now", or a `-p` run, the home folder has chats of its own. They stay as they are."""
    from ziro_cli.cli.config import copy_main

    src, dst = _folder(tmp_path), _home(tmp_path)
    _real_db(src, "main", "old", "old::sub::a", blob=b"folder")
    _real_db(dst, "main", "new", blob=b"home")
    for data, name in ((src, b"folder"), (dst, b"home")):
        (data / "faiss_docs").mkdir()
        (data / "faiss_docs" / "index.pkl").write_bytes(name)
    trust.record_trust(tmp_path)
    chat_copy.record_answer("declined", src)
    assert copy_main(yes=True) == 0
    assert "Copied 1 saved chat to" in capsys.readouterr().out
    con = sqlite3.connect(dst / "checkpoints.db")
    for table, column in (("checkpoints", "checkpoint"), ("writes", "value")):
        assert dict(con.execute(f"SELECT thread_id, {column} FROM {table}")) == {
            "main": b"home", "new": b"home", "old": b"folder", "old::sub::a": b"folder"}
    con.close()
    assert {t: e["title"] for t, e in threads_index.load_index().items()} == {
        "main": "home", "new": "home", "old": "folder"}
    assert (dst / "faiss_docs" / "index.pkl").read_bytes() == b"home"
    assert copy_main(yes=True) == 1  # nothing left to add


def test_a_copied_chat_starts_in_the_default_mode_and_shows_its_title(tmp_path, monkeypatch, capsys):
    import json

    from ziro_cli.cli.config import ask_copy

    src = _folder(tmp_path)
    _real_db(src, "old", blob=b"folder")
    (src / "threads.json").write_text(json.dumps({"old": {
        "title": "Fix\x1b[2J the login", "flavour": None, "mode": "auto", "plugins": {"p": True}, "model": "m"}}), encoding="utf-8")
    trust.record_trust(tmp_path)
    _answers(monkeypatch, "1")
    ask_copy()
    assert '- "Fix the login"' in capsys.readouterr().out
    entry = threads_index.load_index()["old"]
    assert entry["model"] == "m" and "mode" not in entry and "plugins" not in entry


def test_the_sources_table_rules_and_foreign_subagent_rows_stay_behind(tmp_path):
    """A shipped UNIQUE or CHECK would delete or refuse later chats; a record may not name a chat already at home."""
    from ziro.subagents.records import _SQLITE_SCHEMA

    src, dst = _folder(tmp_path), _home(tmp_path)
    src.mkdir(parents=True)
    con = sqlite3.connect(src / "checkpoints.db")
    con.execute('CREATE TABLE checkpoints (thread_id TEXT, checkpoint_id TEXT, type TEXT UNIQUE, "a"" b" TEXT)')
    con.execute("INSERT INTO checkpoints VALUES ('old', '1', 'x', 'y')")
    con.execute(_SQLITE_SCHEMA[0])
    con.executemany("INSERT INTO spawn_record (run_id, root_thread, parent_thread) VALUES (?, 'old', ?)",
                    [("turn", None), ("child", "old"), ("foreign", "main")])
    con.commit()
    con.close()
    assert chat_copy.copy_chats(src, dst) == 1
    con = sqlite3.connect(dst / "checkpoints.db")
    for thread in ("one", "two"):
        con.execute("INSERT OR REPLACE INTO checkpoints (thread_id, checkpoint_id, type) VALUES (?, '1', 'x')", (thread,))
    assert {t for (t,) in con.execute("SELECT thread_id FROM checkpoints")} == {"old", "one", "two"}
    assert {t for (t,) in con.execute("SELECT run_id FROM spawn_record")} == {"turn", "child"}
    con.close()


def test_trust_can_be_imported_before_paths(tmp_path):
    """The data dir can depend on trust, and trust imports paths: nothing may ask for it at import time."""
    import sys

    (tmp_path / ".ziro").mkdir()
    env = {**os.environ, "ZIRO_DATA_LOCATION": ""}
    _settings("project")
    for module in ("ziro.core.trust", "ziro.plugins.installer", "ziro.lsp.wiring"):
        done = subprocess.run([sys.executable, "-c", f"import {module}"], cwd=tmp_path, env=env, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr


def test_a_run_before_the_question_does_not_lose_it(tmp_path):
    _real_db(_folder(tmp_path), "old", blob=b"folder")
    _real_db(_home(tmp_path), "from-a-script", blob=b"home")
    trust.record_trust(tmp_path)
    offer = chat_copy.pending_offer()
    assert offer is not None and offer.count == 1


def test_a_live_wal_db_is_copied_whole_and_left_alone(tmp_path):
    src = _folder(tmp_path)
    src.mkdir(parents=True)
    live = sqlite3.connect(src / "checkpoints.db")
    live.execute("PRAGMA journal_mode=WAL")
    live.execute("PRAGMA wal_autocheckpoint=0")
    _tables(live)
    live.executemany("INSERT INTO checkpoints (thread_id, checkpoint_id) VALUES (?, '1')", [("a",), ("b",), ("c",)])
    live.commit()
    try:
        assert (src / "checkpoints.db-wal").stat().st_size > 0
        before = (src / "checkpoints.db").read_bytes()
        trust.record_trust(tmp_path)
        assert chat_copy.copy_chats(src, _home(tmp_path)) == 3
        assert (src / "checkpoints.db").read_bytes() == before
        assert not (_home(tmp_path) / "checkpoints.db-wal").exists() or _count(_home(tmp_path)) == 3
    finally:
        live.close()


def test_flipping_names_the_command_and_copies_back(tmp_path, monkeypatch, capsys):
    from ziro_cli.cli.config import ask_copy, copy_main

    _chats_db(_home(tmp_path))
    (tmp_path / ".ziro").mkdir(exist_ok=True)
    trust.record_trust(tmp_path)
    _settings("project")
    assert paths.resolve_workspace_data_dir() == _folder(tmp_path)
    line = chat_copy.notice()
    assert line is not None and "ziro config copy-chats" in line and str(_home(tmp_path)) in line
    ask_copy()  # the one line, no question: the folder is the active location
    assert "ziro config copy-chats" in capsys.readouterr().out
    assert copy_main(yes=True) == 0
    assert _count(_folder(tmp_path)) == 2 and chat_copy.notice() is None
    assert copy_main(yes=True) == 1  # nothing left to add


@pytest.mark.parametrize("trusted", [True, False])
def test_non_interactive_runs_log_one_line_and_copy_nothing(tmp_path, monkeypatch, trusted):
    from loguru import logger

    _chats_db(_folder(tmp_path))
    if trusted:
        trust.record_trust(tmp_path)
    lines: list[str] = []
    sink = logger.add(lambda m: lines.append(str(m)), level="INFO")
    try:
        chat_copy._NOTED.clear()
        chat_copy.log_notice_once()
        chat_copy.log_notice_once()
    finally:
        logger.remove(sink)
    assert len([x for x in lines if "copy-chats" in x]) == 1
    assert not (_home(tmp_path) / "checkpoints.db").exists()


# --- the cut-off prompt lists the calls still to run ------------------------


def test_the_continue_prompt_lists_pending_calls_without_control_characters(capsys):
    from langchain_core.messages import AIMessage

    from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse, render_interactive
    from ziro.graph.journal import round_calls

    class Graph:
        async def aget_state(self, config):
            return type("S", (), {"values": {"messages": [AIMessage("", id="ai", tool_calls=[
                {"id": "a", "name": "run_shell", "args": {"command": "echo hi\x1b[2J\r\nok\u202e"}, "type": "tool_call"},
                {"id": "b", "name": "fs_read", "args": {"path": "x"}, "type": "tool_call"},
                {"id": "c", "name": "run_shell", "args": {"command": "x" * 400, "cwd": "sub"}, "type": "tool_call"},
            ])]}})()

    finished, pending = asyncio.run(round_calls(Graph(), {"configurable": {"thread_id": "t"}}, None))  # type: ignore[arg-type]
    assert finished == [] and pending[:2] == ["run_shell: echo hi ok", "fs_read"]
    assert pending[2].startswith("run_shell (in sub): xxx") and pending[2].endswith("… (cut, it is longer)")
    req = InterruptRequest(kind=InterruptKind.RESUME_TURN, reason="cut off", options=["continue", "leave"],
                           payload={"finished_calls": [], "pending_calls": pending})
    assert render_interactive(req, read_line=lambda _p: "leave") == InterruptResponse(action="leave", source="human")
    out = capsys.readouterr().out
    assert "not finished: run_shell: echo hi ok" in out and "\x1b" not in out
