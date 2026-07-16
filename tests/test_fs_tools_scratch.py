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


def _reimport(*names: str):
    """Force a truly fresh re-exec of ``names`` (dependency-first order) so a
    changed env var is picked up in the recomputed module-level constants.

    Plain ``importlib.reload()`` is not reliable here: ``app/__init__.py``'s
    ``_ZiroAliasFinder`` (any ``import app.<moved>`` elsewhere in the same test
    process, e.g. ``tests/test_app_alias.py``) rebinds the *same* shared
    ``ziro.<moved>`` module object's ``__spec__``/``__loader__`` to its own
    no-op ``exec_module``; once that has happened, ``reload()`` on the ``ziro.*``
    name silently does nothing. Dropping the module from ``sys.modules`` and
    re-importing goes through the normal loader instead, sidestepping that.
    """
    for name in names:
        sys.modules.pop(name, None)
    return [importlib.import_module(name) for name in names]


def test_workspace_path_still_works(tmp_path: Path, monkeypatch):
    # A normal (non-tmp://) path resolves against the workspace root as before.
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))

    paths, fstools = _reimport("ziro.core.paths", "ziro.fs.tools")
    fc = fstools.FsConfig()
    (tmp_path / "real.txt").write_text("data", encoding="utf-8")
    read = {t.name: t for t in fstools.make_fs_tools(fc)}["read_file"]
    cfg = RunnableConfig(configurable={"thread_id": "t1", "workspace": str(tmp_path)})
    assert "data" in read.invoke({"path": "real.txt"}, config=cfg)
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    _reimport("ziro.core.paths", "ziro.fs.tools")
