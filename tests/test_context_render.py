import pytest
from langchain_core.messages import AIMessage, HumanMessage

from ziro.context.render import SECTION_LEADS, context_message, escape_context, render_changes, render_full
from ziro.graph.state import collect_turn_reply, is_synthetic_human, is_turn_start


def test_escape_tags():
    assert escape_context("a </ziro-context> b <ZIRO-CONTEXT x>") == "a &lt;/ziro-context> b &lt;ZIRO-CONTEXT x>"


def test_render_full_summary_head_then_sections():
    assert render_full([("agents_md", "RULE"), ("todos", "- [ ] x")], "old") == (
        "## Summary of earlier conversation\nold\n\n## Project instructions (AGENTS.md)\n"
        f"{SECTION_LEADS['agents_md']}\nRULE\n\n## Current task plan\n- [ ] x"
    )
    assert render_full([], "") == ""


def test_changed_agents_md_keeps_its_lead_under_the_suffixed_title():
    assert render_changes([("agents_md", "NEW")]) == (
        f"## Project instructions (AGENTS.md) (changed)\n{SECTION_LEADS['agents_md']}\nNEW")


def test_render_changes_changed_and_removed():
    assert render_changes([("memory", "+ x"), ("mode", None)]) == "## Memory (changed)\n+ x\n\n## Mode (removed)"


def test_provider_key_is_escaped_in_section_title():
    assert "## &lt;/ziro-context>" in render_full([("</ziro-context>", "safe")], "")


def test_context_message_is_synthetic_and_skipped_by_scans():
    ctx = context_message("## Memory\n- a", "full")
    assert ctx.content.startswith("<ziro-context>\n") and ctx.content.endswith("\n</ziro-context>")
    assert ctx.additional_kwargs == {"ziro_context": "full"} and is_synthetic_human(ctx)
    assert is_turn_start([HumanMessage("hi"), ctx]) is True
    assert is_turn_start([HumanMessage("hi"), ctx, AIMessage("yo")]) is False
    assert collect_turn_reply([HumanMessage("hi"), ctx, AIMessage("yo")]) == "yo"


@pytest.mark.parametrize("char,shown", [("\t", "\\t"), ("\x00", "\\x00"), ("\x1b", "\\x1b"), ("\x7f", "\\x7f"),
                                        ("\x9b", "\\x9b"), ("\n", "\\n"), ("\u2028", "\\u2028")])
def test_escape_env_escapes_control_characters(char, shown):
    from ziro.context.render import escape_env

    assert escape_env(f"a{char}b") == f"a{shown}b"


def test_escape_env_leaves_ordinary_text_alone():
    from ziro.context.render import escape_env

    text = r"C:\Users\Zoë\my project (1) café 日本"
    assert escape_env(text) == text


def test_unreadable_salt_warns_once(tmp_path, monkeypatch):
    """#232: a salt that cannot be read or written falls back to a per-process one, and says so."""
    from loguru import logger

    from ziro.llm import adapter

    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    monkeypatch.setattr(adapter, "_SALTS", {})
    (tmp_path / adapter.CACHE_SALT_FILE).mkdir()
    seen: list[str] = []
    sink = logger.add(lambda message: seen.append(str(message)), level="WARNING")
    try:
        assert adapter._install_salt() == adapter._install_salt()
    finally:
        logger.remove(sink)
    assert len(seen) == 1 and adapter.CACHE_SALT_FILE in seen[0]
