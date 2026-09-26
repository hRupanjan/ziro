from pathlib import Path

import pytest

import ziro.fs.scratch as sc


def test_clear_on_resume_helper(tmp_path: Path):
    # Pure helper the runner calls; wiping only when the flag is set.
    from ziro.runtime.runner import _maybe_clear_scratch_on_resume

    ws = tmp_path / "proj"
    ws.mkdir()
    resolved, _ = sc.resolve_scratch_path("tmp://f.txt", "t1", ws)
    assert resolved is not None
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_bytes(b"data")

    _maybe_clear_scratch_on_resume("t1", ws, clear=False)
    assert resolved.exists()  # flag off → kept

    _maybe_clear_scratch_on_resume("t1", ws, clear=True)
    assert not resolved.exists()  # flag on → wiped
