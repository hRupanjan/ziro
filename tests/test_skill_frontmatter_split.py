from pathlib import Path

from ziro.skills.frontmatter import read_frontmatter, split_frontmatter, tool_list


def test_split_basic_and_leading_blank_lines():
    assert split_frontmatter("---\nname: a\ndescription: d\n---\nbody\n") == ({"name": "a", "description": "d"}, "body")
    assert split_frontmatter("\n\n---\nname: a\n---\nb") == ({"name": "a"}, "b")


def test_split_degrades_never_raises():
    assert split_frontmatter("no fence here\n") == ({}, "no fence here")
    assert split_frontmatter("---\nname: [unclosed\n---\nbody") == ({}, "body")
    assert split_frontmatter("---\n1: x\n---\nbody") == ({}, "body")
    assert split_frontmatter("---\n- a\n---\nbody") == ({}, "body")
    assert split_frontmatter("---\nname: a\nno closing fence") == ({}, "---\nname: a\nno closing fence")


def test_agent_md_uses_the_one_splitter():
    from ziro.core.agent_md import parse_agent_md_text

    for text in ("---\nname: a\n---\nb", "plain", "---\nname: [x\n---\nb"):
        assert parse_agent_md_text(text) == split_frontmatter(text)


def test_read_frontmatter_unreadable_is_empty(tmp_path: Path):
    assert read_frontmatter(tmp_path / "missing.md") == ({}, "")
    bad = tmp_path / "bad.md"
    bad.write_bytes(b"\xff\xfe\x00bad")
    assert read_frontmatter(bad) == ({}, "")
    good = tmp_path / "SKILL.md"
    good.write_text("---\nname: s\n---\nS\n", encoding="utf-8")
    assert read_frontmatter(good) == ({"name": "s"}, "S")


def test_tool_list_both_standards():
    assert tool_list("Read Write Bash(git add:*, git status)") == ("Read", "Write", "Bash(git add:*, git status)")
    assert tool_list("Glob, Grep, LS") == ("Glob", "Grep", "LS")
    assert tool_list(["Read", " Grep ", "", 3]) == ("Read", "Grep")
    assert tool_list("") == () and tool_list([]) == () and tool_list(5) == () and tool_list(None) is None
