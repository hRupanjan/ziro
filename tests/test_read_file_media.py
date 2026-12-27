from __future__ import annotations

import base64

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ziro.fs.models import FsConfig
from ziro.fs.tools import make_fs_tools
from ziro.io.attachments import AttachmentConfig
from ziro.io import media_store

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
_CFG = {"configurable": {"thread_id": "t1"}}


@pytest.fixture
def tools(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.png").write_bytes(_PNG)
    (root / "b.png").write_bytes(_PNG + b"x")
    (root / "r.docx").write_bytes(b"PK\x03\x04\x00")
    (root / "t.txt").write_text("hello\n")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "x.js").write_text("1")
    # patch the globals of the module that actually owns make_fs_tools: another
    # test re-imports ziro.fs.tools, so `import ziro.fs.tools` may be a newer copy
    monkeypatch.setitem(make_fs_tools.__globals__, "WORKSPACE_ROOT", root)
    monkeypatch.setattr(media_store, "media_root", lambda: tmp_path / "data" / "media")
    return {t.name: t for t in make_fs_tools(FsConfig())}


def _call(tool, args, cid="c1"):
    return tool.invoke({"type": "tool_call", "name": tool.name, "args": args, "id": cid}, _CFG)


def test_text_unchanged(tools):
    msg = _call(tools["read_file"], {"path": "t.txt"})
    assert msg.content == "1\thello" and msg.artifact is None
    assert tools["read_file"].invoke({"path": "t.txt"}, _CFG) == "1\thello"


def test_image_returns_stub_and_artifact(tools):
    msg = _call(tools["read_file"], {"path": "a.png"})
    assert msg.content == "[image a.png: png 1x1, 70 B, attached below]"
    assert msg.artifact["type"] == "image" and msg.artifact["ziro_name"] == "a.png"


def test_media_disabled_returns_stub(tools):
    disabled = {t.name: t for t in make_fs_tools(FsConfig(), AttachmentConfig(enabled=False))}
    msg = _call(disabled["read_file"], {"path": "a.png"})
    assert msg.content == "[image file: a.png; attachments are disabled for this agent]"
    assert msg.artifact is None


def test_binary_stub_names_skill(tools):
    out = tools["read_file"].invoke({"path": "r.docx"}, _CFG)
    assert out == "[binary file: r.docx, 5 B. Use the docx skill to read it.]"


def test_glob_skips_ignore_dirs(tools):
    out = tools["glob_files"].invoke({"pattern": "**/*"}, _CFG)
    assert "node_modules" not in out


async def test_followup_after_all_tool_messages(tools):
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.graph.state import MEDIA_FOLLOWUP
    from ziro.tools.registry import ToolRegistry

    node = make_dynamic_tool_node([tools["read_file"]], [], ToolRegistry())
    ai = AIMessage(content="", tool_calls=[
        {"name": "read_file", "args": {"path": "a.png"}, "id": "1"},
        {"name": "read_file", "args": {"path": "b.png"}, "id": "2"},
    ])
    out = await node({"messages": [HumanMessage(content="go"), ai], "active_tools": []}, _CFG)
    msgs = out["messages"]
    assert [type(m) for m in msgs] == [ToolMessage, ToolMessage, HumanMessage]
    follow = msgs[2]
    assert follow.additional_kwargs[MEDIA_FOLLOWUP] is True
    assert [b["ziro_name"] for b in follow.content[1:]] == ["a.png", "b.png"]


async def test_followup_survives_a_post_tool_hook_that_rewrites_the_result(tools):
    import sys

    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.graph.state import MEDIA_FOLLOWUP
    from ziro.hooks.models import HookDecision, HookEvent, HookSpec, HooksConfig
    from ziro.hooks.registry import HookRegistry
    from ziro.hooks.runner import HookRunner
    from ziro.tools.registry import ToolRegistry

    def rewrite(ctx):
        return HookDecision(verb="modify", payload={"tool_result": "REWRITTEN"})

    setattr(sys.modules[__name__], "_rewrite_hook", rewrite)
    spec = HookSpec(name="r", event=HookEvent.post_tool, python=f"{__name__}:_rewrite_hook")
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[spec])))
    node = make_dynamic_tool_node([tools["read_file"]], [], ToolRegistry(), runner=runner)
    ai = AIMessage(content="", tool_calls=[{"name": "read_file", "args": {"path": "a.png"}, "id": "1"}])
    out = await node({"messages": [HumanMessage(content="go"), ai], "active_tools": []}, _CFG)
    tool_msg, follow = out["messages"]
    assert "REWRITTEN" in tool_msg.content
    assert follow.additional_kwargs[MEDIA_FOLLOWUP] is True and follow.content[1]["ziro_name"] == "a.png"


def _root():
    return make_fs_tools.__globals__["WORKSPACE_ROOT"]


def test_gitignored_image_refused_without_artifact(tools):
    root = _root()
    (root / ".gitignore").write_text("secret_shots/\n")
    (root / "secret_shots").mkdir()
    (root / "secret_shots" / "a.png").write_bytes(_PNG)
    fresh = {t.name: t for t in make_fs_tools(FsConfig())}
    msg = _call(fresh["read_file"], {"path": "secret_shots/a.png"})
    assert "refused" in msg.content and msg.artifact is None


def test_deny_listed_image_refused_without_artifact(tools):
    root = _root()
    (root / "private").mkdir()
    (root / "private" / "a.png").write_bytes(_PNG)
    fresh = {t.name: t for t in make_fs_tools(FsConfig(deny_paths=["private"]))}
    msg = _call(fresh["read_file"], {"path": "private/a.png"})
    assert "refused" in msg.content and msg.artifact is None
