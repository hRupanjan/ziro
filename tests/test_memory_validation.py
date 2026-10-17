import pytest

from ziro.memory.provider import MemoryDraft
from ziro.memory.validation import validate_draft


def D(**kw):
    return MemoryDraft(**{"title": "t", "description": "d", "body": "b", **kw})


@pytest.mark.parametrize(
    "draft,reason",
    [
        (D(title="x" * 81), "title longer than 80 characters"),
        (D(description="x" * 201), "description longer than 200 characters"),
        (D(body="x" * 4001), "body longer than 4000 characters"),
        (D(title="a\nb"), "control characters are not allowed"),
        (D(body="bell\x07"), "control characters are not allowed"),
        (D(body="AKIAIOSFODNN7EXAMPLE"), "looks like a secret"),
    ],
)
def test_validate_rejects(draft, reason):
    assert validate_draft(draft, max_body_chars=4000) == reason


def test_validate_accepts_limits_and_multiline_body():
    ok = D(title="x" * 80, description="y" * 200, body="a\n\tb\r\n" + "z" * 3990)
    assert validate_draft(ok, max_body_chars=4000) is None


def test_body_limit_follows_config():
    assert validate_draft(D(body="x" * 11), max_body_chars=10) == "body longer than 10 characters"


@pytest.mark.parametrize(
    "name",
    [
        "a\nb",
        "x\ntype: reference",
        "x name: forged",
        "has space",
        "../etc/passwd",
        "a/b",
        "n" * 65,
        "-leading",
        "sk-" + "a1B2" * 10,
    ],
)
def test_validate_rejects_bad_name(name):
    assert validate_draft(D(name=name), max_body_chars=4000) is not None


@pytest.mark.parametrize("name", ["uses-uv", "Build.Cmd_2", "a", "n" * 64])
def test_validate_accepts_good_name(name):
    assert validate_draft(D(name=name), max_body_chars=4000) is None


@pytest.mark.parametrize("field", ["title", "description"])
def test_validate_rejects_unicode_line_separator_in_frontmatter_fields(field):
    assert validate_draft(D(**{field: "a b"}), max_body_chars=4000) == "control characters are not allowed"


@pytest.mark.parametrize("body", ["", "   ", "\n\t "])
def test_validate_rejects_empty_body(body):
    assert validate_draft(D(body=body), max_body_chars=4000) == "empty body"
