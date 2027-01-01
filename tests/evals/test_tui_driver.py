import zipfile
from pathlib import Path

import pytest
import tui_driver
from cascade import UNREADABLE

_BRIEF = Path(__file__).with_name("fixtures") / "eval_ws" / "brief.pdf"


def test_read_extracts_pdf_and_docx_text(tmp_path):
    assert "ORCHID-7741" in tui_driver._read(_BRIEF)
    doc = tmp_path / "m.docx"
    with zipfile.ZipFile(doc, "w") as z:
        z.writestr("word/document.xml",
                   "<w:body><w:p><w:r><w:t>Launch &amp; memo</w:t></w:r></w:p>"
                   "<w:p><w:r><w:t>BLUEHERON</w:t></w:r></w:p></w:body>")
    assert tui_driver._read(doc).split() == ["Launch", "&", "memo", "BLUEHERON"]


def test_read_marks_fake_documents_unreadable(tmp_path):
    for name in ("fake.pdf", "fake.docx"):
        f = tmp_path / name
        f.write_text("just text, wrong format", encoding="utf-8")
        assert tui_driver._read(f).startswith(UNREADABLE)


def test_snapshot_and_resolve_cover_workspace_and_scratch(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    temp = tmp_path / "temp"
    (ws / "eval_ws").mkdir(parents=True)
    (ws / ".ziro").mkdir()
    (ws / ".ziro" / "ckpt.db").write_text("x")
    monkeypatch.setattr(tui_driver, "_WS_ROOT", ws)
    monkeypatch.setattr("tempfile.tempdir", str(temp))
    from ziro.core.paths import resolve_scratch_dir

    tid = "abc123"
    own = resolve_scratch_dir(tid, ws)
    sub = resolve_scratch_dir(f"{tid}::researcher", ws)
    other = own.with_name("otherthread")
    for d in (own, sub, other):
        d.mkdir(parents=True)
    before = tui_driver._snapshot(tid)
    (ws / "eval_ws" / "out.pdf").write_text("x")
    (own / "draft.py").write_text("x")
    (sub / "notes.md").write_text("y")
    (other / "leak.txt").write_text("z")
    assert tui_driver._snapshot(tid) - before == {
        "eval_ws/out.pdf", "tmp://draft.py", "tmp://notes.md"
    }
    assert tui_driver._resolve("tmp://notes.md", tid) == sub / "notes.md"
    assert tui_driver._resolve("tmp://nope", tid) is None
    assert tui_driver._resolve("eval_ws/out.pdf", tid) == ws / "eval_ws" / "out.pdf"


def test_busy_cleared_ignores_a_one_frame_gap(monkeypatch):
    # Scripted tui-test results: anchor gone (0), then back within the settle
    # window (0 = found), then gone (0), then stays gone (1 = not found).
    calls = []
    results = iter([0, 0, 0, 1])

    def fake_tuitest(*args, check=True):
        calls.append(args)
        return next(results)

    monkeypatch.setattr(tui_driver, "_tuitest", fake_tuitest)
    assert tui_driver._busy_cleared("60000") is True
    assert len(calls) == 4  # did not stop at the first gap


def test_busy_cleared_times_out(monkeypatch):
    monkeypatch.setattr(tui_driver, "_tuitest", lambda *a, check=True: 1)  # never clears
    assert tui_driver._busy_cleared("1000") is False


def test_busy_cleared_dead_session_is_not_a_finished_turn(monkeypatch):
    # Anchor gone (0), then the settle wait fails with 3 (no session): that is
    # tui-test breaking, not the anchor staying gone.
    results = iter([0, 3])
    monkeypatch.setattr(tui_driver, "_tuitest", lambda *a, check=True: next(results))
    assert tui_driver._busy_cleared("60000") is False


def test_new_thread_turn_relaunches_with_a_fresh_thread_same_user(monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setattr(tui_driver, "_tuitest", lambda *a, check=True, **k: calls.append(a) or 0)
    monkeypatch.setattr(tui_driver, "_reset_workspace", lambda: calls.append(("reset",)))
    monkeypatch.setattr(tui_driver, "_drive_turn", lambda turn, tid: {"status": "ok"})
    golden = {"turns": [{"input": "remember x"}, {"input": "what is x?", "new_thread": True}]}
    row = tui_driver._drive_one(0, golden)
    launches = [a for a in calls if a[:1] == ("run",)]
    assert len(launches) == 2
    tids = [a[a.index("--thread") + 1] for a in launches]
    users = {a[a.index("--user") + 1] for a in launches}
    assert tids[0] != tids[1] and len(users) == 1
    assert [t["thread_id"] for t in row["turns"]] == tids
    assert calls.count(("reset",)) == 1  # memory and workspace survive the relaunch


def test_each_golden_gets_its_own_ziro_home_kept_across_a_new_thread(monkeypatch):
    # Project memory lives under the user root, so goldens must not share one: a fact
    # saved by one conversation would otherwise answer another's recall question.
    homes: list[tuple[int, str]] = []

    def fake_tuitest(*a, check=True, **k):
        if a[:1] == ("run",):
            env = k.get("extra_env") or {}
            homes.append((len(homes), env.get("ZIRO_HOME", "")))
            # a fresh home has no trusted.json, which would stop the launch at the trust prompt
            assert env.get("ZIRO_TRUST_ALL") == "1"
            assert Path(homes[-1][1]).is_dir()
        return 0

    monkeypatch.setattr(tui_driver, "_tuitest", fake_tuitest)
    monkeypatch.setattr(tui_driver, "_reset_workspace", lambda: None)
    monkeypatch.setattr(tui_driver, "_drive_turn", lambda turn, tid: {"status": "ok"})
    tui_driver._drive_one(0, {"turns": [{"input": "a"}, {"input": "b", "new_thread": True}]})
    tui_driver._drive_one(1, {"turns": [{"input": "c"}]})
    first, relaunch, other = (h for _, h in homes)
    assert first and first == relaunch and other and other != first
    assert not Path(first).exists() and not Path(other).exists()  # cleaned up


def test_the_code_arm_is_written_to_the_goldens_own_home(monkeypatch, tmp_path):
    from ziro.code import runtime

    monkeypatch.setattr(tui_driver, "_tuitest", lambda *a, **k: 0)
    tui_driver._launch({}, "t", "u", str(tmp_path))
    assert not list(tmp_path.iterdir())  # off: the agent as it ships
    monkeypatch.setattr(tui_driver, "_CODE", "only")
    monkeypatch.setattr(runtime, "unavailable_reason", lambda: None)
    tui_driver._launch({}, "t", "u", str(tmp_path))
    assert (tmp_path / "agents" / "default" / "settings.yaml").read_text() == "code:\n  mode: only\n"
    monkeypatch.setattr(runtime, "unavailable_reason", lambda: "no interpreter")
    with pytest.raises(RuntimeError, match="no interpreter"):
        tui_driver._launch({}, "t", "u", str(tmp_path))
