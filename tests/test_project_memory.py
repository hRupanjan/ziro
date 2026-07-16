from pathlib import Path

import pytest
from loguru import logger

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


def test_slug_collision_warns(tmp_path: Path):
    """Two facts with different names that collide to the same slug should warn."""
    ws = _ws(tmp_path)
    # Write first fact
    pm.write_fact("Foo!Bar", "first", "body1", workspace=ws)
    # Write second fact with different name but same slug
    # Capture loguru messages
    messages = []

    def capture_sink(message):
        messages.append(message)

    handler_id = logger.add(capture_sink, level="WARNING")
    try:
        pm.write_fact("foo bar", "second", "body2", workspace=ws)
    finally:
        logger.remove(handler_id)
    # Check that a warning was logged about the collision
    assert any("slug collision" in msg.record["message"] for msg in messages)
    # Verify the second write still landed (no block)
    facts = pm.read_facts(ws)
    assert len(facts) == 1
    assert facts[0].name == "foo bar"
    assert facts[0].description == "second"


def test_same_name_overwrite_is_silent(tmp_path: Path):
    """Overwriting the same fact by name should not warn about collision."""
    ws = _ws(tmp_path)
    pm.write_fact("samename", "desc1", "body1", workspace=ws)
    # Capture loguru messages
    messages = []

    def capture_sink(message):
        messages.append(message)

    handler_id = logger.add(capture_sink, level="WARNING")
    try:
        pm.write_fact("samename", "desc2", "body2", workspace=ws)
    finally:
        logger.remove(handler_id)
    # Check no collision warning was logged
    assert not any("slug collision" in msg.record["message"] for msg in messages)
    # Verify the update happened
    facts = pm.read_facts(ws)
    assert len(facts) == 1
    assert facts[0].name == "samename"
    assert facts[0].description == "desc2"


def test_malformed_warning_deduped(tmp_path: Path):
    """Malformed file warning should only appear once across multiple calls."""
    ws = _ws(tmp_path)
    from ziro.core.paths import memory_layers

    # Create a malformed file directly
    mem_dir = memory_layers(ws)[0]
    mem_dir.mkdir(parents=True, exist_ok=True)
    (mem_dir / "broken.md").write_text("no frontmatter here", encoding="utf-8")
    # Clear the dedup set to test
    pm._WARNED_MALFORMED_PATHS.clear()
    # First read_facts call - capture messages
    messages_first = []

    def capture_sink(message):
        messages_first.append(message)

    handler_id = logger.add(capture_sink, level="WARNING")
    try:
        pm.read_facts(ws)
    finally:
        logger.remove(handler_id)
    count_first = sum(1 for m in messages_first if "malformed file" in m.record["message"])
    assert count_first == 1, f"Expected 1 warning on first call, got {count_first}"
    # Second read_facts call - capture messages
    messages_second = []

    def capture_sink2(message):
        messages_second.append(message)

    handler_id = logger.add(capture_sink2, level="WARNING")
    try:
        pm.read_facts(ws)
    finally:
        logger.remove(handler_id)
    count_second = sum(1 for m in messages_second if "malformed file" in m.record["message"])
    assert count_second == 0, f"Expected 0 warnings on second call, got {count_second}"
    # Verify the path is in the dedup set
    broken_path = str(memory_layers(ws)[0] / "broken.md")
    assert broken_path in pm._WARNED_MALFORMED_PATHS
