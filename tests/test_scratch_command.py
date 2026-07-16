from pathlib import Path

import pytest

import ziro.fs.scratch as sc


def test_scratch_command_text(tmp_path: Path):
    # Deviation from the brief (mirrors Task 9's precedent for /memory): commands
    # haven't moved out of app/ yet (monorepo phase 4), so the real module is
    # app.commands.builtins, not ziro.commands.builtins.
    from app.commands.builtins import _scratch_command_text

    ws = tmp_path / "proj"
    ws.mkdir()
    resolved, _ = sc.resolve_scratch_path("tmp://a.txt", "t1", ws)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_bytes(b"12345")

    listing = _scratch_command_text("", "t1", ws)
    assert "a.txt" in listing and "5" in listing

    path_out = _scratch_command_text("path", "t1", ws)
    from ziro.core.paths import resolve_scratch_dir

    assert path_out.strip() == str(resolve_scratch_dir("t1", ws))

    cleared = _scratch_command_text("clear", "t1", ws)
    assert "cleared" in cleared.lower()
    assert not resolved.exists()
