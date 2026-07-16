from pathlib import Path

import pytest

import ziro.memory.project_memory as pm


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    yield


def _ws(tmp_path: Path) -> Path:
    ws = tmp_path / "proj"
    ws.mkdir()
    return ws


def test_write_then_read_roundtrip(tmp_path: Path):
    ws = _ws(tmp_path)
    pm.write_fact("uses-uv", "deps via uv", "`uv sync` installs.", workspace=ws)
    facts = pm.read_facts(ws)
    assert len(facts) == 1
    assert facts[0].name == "uses-uv"
    assert facts[0].description == "deps via uv"
    assert facts[0].type == "convention"
    assert "uv sync" in facts[0].body


def test_write_lands_in_layer_zero(tmp_path: Path):
    ws = _ws(tmp_path)
    p = pm.write_fact("x", "d", "b", workspace=ws)
    from ziro.core.paths import memory_layers

    assert p.parent == memory_layers(ws)[0]


def test_corrupt_file_skipped(tmp_path: Path):
    ws = _ws(tmp_path)
    pm.write_fact("good", "d", "b", workspace=ws)
    from ziro.core.paths import memory_layers

    (memory_layers(ws)[0] / "bad.md").write_text("no frontmatter here", encoding="utf-8")
    facts = pm.read_facts(ws)
    assert [f.name for f in facts] == ["good"]


def test_render_index_lines(tmp_path: Path):
    ws = _ws(tmp_path)
    pm.write_fact("a", "first", "b", workspace=ws)
    pm.write_fact("b", "second", "b", workspace=ws)
    idx = pm.render_index(pm.read_facts(ws), 2000)
    assert "- a — first" in idx
    assert "- b — second" in idx


def test_index_respects_token_cap(tmp_path: Path):
    ws = _ws(tmp_path)
    for i in range(50):
        pm.write_fact(f"fact{i}", "x" * 40, "b", workspace=ws)
    idx = pm.render_index(pm.read_facts(ws), 20)  # ~80 chars budget
    assert len(idx) // 4 <= 20 + 5  # chars/4 proxy, small slop


def test_load_fact_body(tmp_path: Path):
    ws = _ws(tmp_path)
    pm.write_fact("n", "d", "the full body", workspace=ws)
    assert pm.load_fact_body("n", ws) == "the full body"
    assert pm.load_fact_body("missing", ws) is None


def test_forget_only_layer_zero(tmp_path: Path):
    ws = _ws(tmp_path)
    pm.write_fact("n", "d", "b", workspace=ws)
    assert pm.forget_fact("n", ws) is True
    assert pm.read_facts(ws) == []
    assert pm.forget_fact("n", ws) is False  # already gone


def test_child_shadows_parent(tmp_path: Path):
    # Build a fake worktree: child .git file → parent repo
    main = tmp_path / "repo"
    main.mkdir()
    (main / ".git").mkdir()
    wt = tmp_path / "repo-wt"
    wt.mkdir()
    (wt / ".git").write_text(
        f"gitdir: {main / '.git' / 'worktrees' / 'wt'}\n", encoding="utf-8"
    )
    pm.write_fact("tests", "parent value", "b", workspace=main)
    pm.write_fact("tests", "child value", "b", workspace=wt)
    facts = {f.name: f for f in pm.read_facts(wt)}
    assert facts["tests"].description == "child value"
    assert facts["tests"].layer == 0


def test_inherit_false_isolates(tmp_path: Path):
    main = tmp_path / "repo"
    main.mkdir()
    (main / ".git").mkdir()
    wt = tmp_path / "repo-wt"
    wt.mkdir()
    (wt / ".git").write_text(
        f"gitdir: {main / '.git' / 'worktrees' / 'wt'}\n", encoding="utf-8"
    )
    pm.write_fact("only-parent", "d", "b", workspace=main)
    assert pm.read_facts(wt, inherit=False) == []
