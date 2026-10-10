"""Unit tests for QuestionModal's pure helper functions in ziro_cli/tui/modals.py —
label/description formatting, inline Markdown, and widget-id slugging — the
parts that don't need a live Textual app (see test_tui.py for pilot-driven
QuestionModal interaction tests)."""

from __future__ import annotations

from ziro_cli.tui.modals import _option_label, _render_description_markdown, _slug


def test_slug_replaces_spaces_and_punctuation_with_underscores():
    assert _slug("Auth method") == "Auth_method"
    assert _slug("RAG / skill / tool discovery") == "RAG_skill_tool_discovery"


def test_slug_falls_back_to_q_for_symbols_only():
    assert _slug("???") == "q"


def test_option_label_is_just_the_escaped_label():
    """The description no longer lives on the label's line at all — it
    renders as its own separate, independently-wrapped Static below the
    toggle (see QuestionModal.compose) — so _option_label never touches
    'description', even when one is present on the option dict."""
    assert _option_label({"label": "OAuth"}) == "OAuth"
    assert _option_label({"label": "OAuth", "description": "ignored here"}) == "OAuth"


def test_option_label_escapes_literal_brackets():
    out = _option_label({"label": "weird [b]label"})
    # Raw brackets must survive as literal text (backslash-escaped), never as
    # a live markup tag that could corrupt rendering or be misread as styling.
    assert out == "weird \\[b]label"


def test_render_description_markdown_bold():
    assert _render_description_markdown("**Recommended.**") == "[b]Recommended.[/b]"


def test_render_description_markdown_code_span():
    assert (
        _render_description_markdown("Use `get_store()`.")
        == "Use [reverse] get_store() [/reverse]."
    )


def test_render_description_markdown_italic():
    assert _render_description_markdown("*careful*") == "[i]careful[/i]"


def test_render_description_markdown_does_not_italicize_snake_case_identifiers():
    """Regression: an earlier _italic_ (underscore) pattern misread the
    underscores in identifiers like search_tools as emphasis markers,
    producing garbled output (a real bug caught via visual inspection)."""
    text = "Cache search_tools/search_skills results."
    assert _render_description_markdown(text) == text


def test_render_description_markdown_escapes_raw_brackets_before_adding_tags():
    out = _render_description_markdown("a [malicious] tag then **bold**")
    assert "[b]bold[/b]" in out
    assert "\\[malicious]" in out
    assert "[malicious]" not in out.replace("\\[malicious]", "")
