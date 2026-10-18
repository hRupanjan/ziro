import importlib
import sys
from pathlib import Path

import pytest
from langchain_core.runnables import RunnableConfig

from ziro.fs.models import FsConfig
from ziro.fs.tools import make_fs_tools, make_fs_write_tools


def _cfg(ws: Path) -> RunnableConfig:
    return RunnableConfig(configurable={"thread_id": "t1", "workspace": str(ws)})


def _by_name(tools):
    return {t.name: t for t in tools}


def test_write_and_read_scratch(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    fc = FsConfig()
    write = _by_name(make_fs_write_tools(fc))["write_file"]
    read = _by_name(make_fs_tools(fc))["read_file"]
    out = write.invoke({"path": "tmp://draft.txt", "content": "hi"}, config=_cfg(ws))
    assert "wrote" in out
    from ziro.core.paths import resolve_scratch_dir

    assert (resolve_scratch_dir("t1", ws) / "draft.txt").read_text() == "hi"
    body = read.invoke({"path": "tmp://draft.txt"}, config=_cfg(ws))
    assert "hi" in body


def test_scratch_disabled_refused(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    fc = FsConfig(scratch_enabled=False)
    write = _by_name(make_fs_write_tools(fc))["write_file"]
    out = write.invoke({"path": "tmp://x.txt", "content": "hi"}, config=_cfg(ws))
    assert "refused" in out.lower()


def test_scratch_escape_refused(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    fc = FsConfig()
    write = _by_name(make_fs_write_tools(fc))["write_file"]
    out = write.invoke(
        {"path": "tmp://../../evil.txt", "content": "x"}, config=_cfg(ws)
    )
    assert "escapes" in out.lower()


def test_scratch_over_cap_refused(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    fc = FsConfig(max_scratch_bytes=4)
    write = _by_name(make_fs_write_tools(fc))["write_file"]
    out = write.invoke(
        {"path": "tmp://big.txt", "content": "toolong"}, config=_cfg(ws)
    )
    assert "scratch" in out.lower() and "exceed" in out.lower()


def _reimport(monkeypatch, *names: str):
    """Force a truly fresh re-exec of ``names`` (dependency-first order) so a
    changed env var is picked up in the recomputed module-level constants.
    Teardown puts the original module objects back (in sys.modules and on the
    parent package): other modules keep the originals, so a leftover copy would
    make later dotted-path monkeypatches miss them.
    """
    for name in names:
        parent, _, child = name.rpartition(".")
        if parent in sys.modules and hasattr(sys.modules[parent], child):
            monkeypatch.setattr(sys.modules[parent], child, getattr(sys.modules[parent], child))
        monkeypatch.delitem(sys.modules, name, raising=False)
    return [importlib.import_module(name) for name in names]


def test_workspace_path_still_works(tmp_path: Path, monkeypatch):
    # A normal (non-tmp://) path resolves against the workspace root as before.
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))

    paths, fstools = _reimport(monkeypatch, "ziro.core.paths", "ziro.fs.tools")
    fc = fstools.FsConfig()
    (tmp_path / "real.txt").write_text("data", encoding="utf-8")
    read = {t.name: t for t in fstools.make_fs_tools(fc)}["read_file"]
    cfg = RunnableConfig(configurable={"thread_id": "t1", "workspace": str(tmp_path)})
    assert "data" in read.invoke({"path": "real.txt"}, config=cfg)
