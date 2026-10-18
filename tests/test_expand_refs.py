# tests/test_expand_refs.py
from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ziro.fs.models import FsConfig
from ziro.graph.refs_node import make_expand_refs_node
from ziro.graph.state import REF_EXPAND, REF_INLINE


@pytest.fixture
def ws(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("x = 1\n")
    import ziro.fs.tools as fst
    monkeypatch.setattr(fst, "WORKSPACE_ROOT", root)
    return root


def _human(refs, notices=None, content="see @src/a.py @src"):
    ak = {"ziro_refs": refs}
    if notices:
        ak["ziro_notices"] = notices
    return HumanMessage(content=content, additional_kwargs=ak, id="h1")


async def _run(node, msgs, active=()):
    return await node({"messages": msgs, "turn_notices": [], "active_tools": list(active)},
                      {"configurable": {"thread_id": "t1"}})


async def test_text_and_dir_become_one_tool_call_pair(ws):
    node = make_expand_refs_node({"fs:read_file", "fs:glob_files"}, FsConfig(), None)
    out = await _run(node, [_human([{"rel": "src/a.py", "kind": "text"}, {"rel": "src", "kind": "dir"}])])
    marked, ai, t1, t2 = out["messages"]
    assert marked.id == "h1" and marked.additional_kwargs["ziro_refs_expanded"] is True
    assert ai.additional_kwargs[REF_EXPAND] is True
    assert isinstance(ai, AIMessage) and [c["name"] for c in ai.tool_calls] == ["read_file", "glob_files"]
    assert isinstance(t1, ToolMessage) and "1\tx = 1" in t1.content
    assert t1.tool_call_id == ai.tool_calls[0]["id"]
    assert "src/a.py" in t2.content
    assert out["turn_notices"] == ["attached: src/a.py, src"]


async def test_idempotent(ws):
    node = make_expand_refs_node({"fs:read_file"}, FsConfig(), None)
    h = _human([{"rel": "src/a.py", "kind": "text"}])
    h.additional_kwargs["ziro_refs_expanded"] = True
    assert await _run(node, [h]) == {}


async def test_plain_turn_is_noop(ws):
    node = make_expand_refs_node({"fs:read_file"}, FsConfig(), None)
    assert await _run(node, [HumanMessage(content="hi")]) == {}


async def test_no_fs_tools_inlines(ws):
    node = make_expand_refs_node(set(), FsConfig(), None)
    out = await _run(node, [_human([{"rel": "src/a.py", "kind": "text"}])])
    _marked, inline = out["messages"]
    assert inline.additional_kwargs[REF_INLINE] is True
    assert "Contents of @src/a.py" in inline.content and "x = 1" in inline.content


async def test_denied_permission_refuses(ws):
    from ziro.permissions.models import PermissionPolicy
    policy = PermissionPolicy(enabled=True, deny=["fs:read_file"])
    node = make_expand_refs_node({"fs:read_file"}, FsConfig(), policy)
    out = await _run(node, [_human([{"rel": "src/a.py", "kind": "text"}])])
    assert len(out["messages"]) == 1
    assert out["turn_notices"] == ["src/a.py not read: read_file is denied for this agent"]


async def test_media_names_and_parse_notices_reported(ws):
    node = make_expand_refs_node({"fs:read_file"}, FsConfig(), None)
    h = HumanMessage(
        content=[{"type": "text", "text": "x"},
                 {"type": "image", "ziro_media": "t/k.png", "ziro_name": "shot.png"}],
        additional_kwargs={"ziro_notices": ["[refused: gitignored path: build/x]"]}, id="h1")
    out = await _run(node, [h])
    assert out["turn_notices"] == ["attached: shot.png", "[refused: gitignored path: build/x]"]


async def test_deferred_fs_tools_inline(ws):
    # Registered but not bound (deferred behind load_tools): no synthetic call.
    node = make_expand_refs_node(set(), FsConfig(), None)
    out = await _run(node, [_human([{"rel": "src/a.py", "kind": "text"}])])
    assert out["messages"][1].additional_kwargs[REF_INLINE] is True


async def test_loaded_fs_tools_take_the_tool_path(ws):
    node = make_expand_refs_node(set(), FsConfig(), None)
    out = await _run(node, [_human([{"rel": "src/a.py", "kind": "text"}])], active=["fs:read_file"])
    assert out["messages"][1].additional_kwargs[REF_EXPAND] is True


async def test_partially_bound_inlines(ws):
    # read_file bound, glob_files not: one unbound name is enough to inline.
    node = make_expand_refs_node({"fs:read_file"}, FsConfig(), None)
    out = await _run(node, [_human([{"rel": "src/a.py", "kind": "text"}, {"rel": "src", "kind": "dir"}])])
    assert out["messages"][1].additional_kwargs[REF_INLINE] is True
