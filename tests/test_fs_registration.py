from langgraph.store.memory import InMemoryStore

from ziro.fs.models import FsConfig
from ziro.fs.tools import make_fs_tools, make_fs_write_tools
from ziro.tools.bootstrap import build_local_registry
from ziro.tools.registry import ToolRegistry


def test_fs_tools_registered_by_default():
    reg = build_local_registry(InMemoryStore())
    names = {d.qualified_name for d in reg.all_descriptors()}
    assert "fs:read_file" in names
    assert "fs:grep" in names
    assert "fs:glob_files" in names


def _register(cfg: FsConfig) -> set[str]:
    """Mirror the bootstrap fs/fs_write split without the heavy full registry."""
    reg = ToolRegistry()
    for t in make_fs_tools(cfg):
        reg.register(t, "fs")
    if cfg.allow_write:
        for t in make_fs_write_tools(cfg):
            reg.register(t, "fs_write")
    return {d.qualified_name for d in reg.all_descriptors()}


def test_fs_write_tools_registered_under_fs_write():
    names = _register(FsConfig())
    assert "fs_write:write_file" in names
    assert "fs_write:edit_file" in names
    # reads stay in the fs namespace (so F06 can allow reads / ask writes)
    assert "fs:read_file" in names


def test_fs_write_tools_absent_when_disabled():
    names = _register(FsConfig(allow_write=False))
    assert not any(n.startswith("fs_write:") for n in names)
