from langgraph.store.memory import InMemoryStore

from app.tools.bootstrap import build_local_registry


def test_fs_tools_registered_by_default():
    reg = build_local_registry(InMemoryStore())
    names = {d.qualified_name for d in reg.all_descriptors()}
    assert "fs:read_file" in names
    assert "fs:grep" in names
    assert "fs:glob_files" in names
