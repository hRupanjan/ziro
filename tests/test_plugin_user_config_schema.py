# tests/test_plugin_user_config_schema.py
import pytest

from ziro.plugins.user_config import (
    UserConfigError, UserConfigOption, coerce, display_text, parse_user_config, refs_in, render,
    render_masked)

BASE = {"title": "t", "description": "d"}


def _opt(**kw):
    return UserConfigOption(**{**BASE, **kw})


def test_parses_langfuse_shape():
    schema, errors = parse_user_config({
        "LANGFUSE_SECRET_KEY": {"type": "string", "title": "Secret", "description": "d",
                                "sensitive": True, "required": True},
        "CC_LANGFUSE_MAX_CHARS": {"type": "number", "title": "Max", "description": "d", "default": 20000},
    })
    assert errors == []
    assert schema["LANGFUSE_SECRET_KEY"].sensitive and schema["LANGFUSE_SECRET_KEY"].required
    assert schema["CC_LANGFUSE_MAX_CHARS"].default == 20000


def test_none_and_non_object():
    assert parse_user_config(None) == ({}, [])
    assert parse_user_config([1]) == ({}, ["userConfig must be an object"])


@pytest.mark.parametrize("key", ["1abc", "a-b", "a b", ""])
def test_bad_keys(key):
    schema, errors = parse_user_config({key: {"type": "string", **BASE}})
    assert schema == {} and errors == [f'userConfig key "{key}" is not a valid identifier']


def test_unknown_option_key_rejected():
    _, errors = parse_user_config({"K": {"type": "string", **BASE, "secret": 1}})
    assert errors == ['userConfig.K: unknown key "secret"']


def test_option_not_object_title_required_bad_type():
    assert parse_user_config({"K": 3})[1] == ["userConfig.K must be an object"]
    assert parse_user_config({"K": {"type": "string", "description": "d"}})[1][0].startswith("userConfig.K: title")
    assert parse_user_config({"K": {"type": "secret", **BASE}})[1][0].startswith("userConfig.K: type")


@pytest.mark.parametrize("spec,needle", [
    ({"type": "number", "multiple": True}, "multiple applies only to type string"),
    ({"type": "string", "min": 1}, "min and max apply only to type number"),
    ({"type": "number", "min": 5, "max": 1}, "min is greater than max"),
    ({"type": "string", "options": ["a"], "sensitive": True, "default": "a"}, "options apply only"),
    ({"type": "string", "options": ["a"]}, "needs a default"),
    ({"type": "string", "options": ["a"], "default": "b"}, "must be one of: a"),
    ({"type": "string", "options": ["x" * 65], "required": True}, "1 to 64"),
    ({"type": "number", "default": "3"}, "expected a number"),
    ({"type": "boolean", "default": 1}, "expected a boolean"),
    ({"type": "number", "min": 0, "max": 10, "default": 11}, "at most 10"),
])
def test_rules(spec, needle):
    _, errors = parse_user_config({"K": {**BASE, **spec}})
    assert len(errors) == 1 and needle in errors[0]


def test_coerce_number_and_boolean():
    num = _opt(type="number", min=0, max=100)
    assert coerce(num, " 42 ") == 42 and coerce(num, "2.5") == 2.5
    with pytest.raises(UserConfigError, match="at most 100"):
        coerce(num, "101")
    for bad in ("abc", "nan", "inf"):
        with pytest.raises(UserConfigError, match="expected a number"):
            coerce(num, bad)
    b = _opt(type="boolean")
    assert coerce(b, "Yes") is True and coerce(b, "0") is False
    with pytest.raises(UserConfigError, match="expected true or false"):
        coerce(b, "maybe")


def test_coerce_strings_and_paths(tmp_path):
    assert coerce(_opt(type="string", multiple=True), "a, b,,c") == ["a", "b", "c"]
    tone = _opt(type="string", options=["neutral", "warm"], default="neutral")
    assert coerce(tone, "warm") == "warm"
    with pytest.raises(UserConfigError, match="must be one of"):
        coerce(tone, "loud")
    d = _opt(type="directory")
    assert coerce(d, str(tmp_path)) == tmp_path.resolve().as_posix()
    with pytest.raises(UserConfigError, match="not a directory"):
        coerce(d, str(tmp_path / "missing"))
    f = tmp_path / "x.txt"
    f.write_text("x", encoding="utf-8")
    assert coerce(_opt(type="file"), str(f)) == f.resolve().as_posix()
    with pytest.raises(UserConfigError, match="not a file"):
        coerce(_opt(type="file"), str(tmp_path))


def test_render_and_refs():
    assert render(True) == "true" and render(False) == "false"
    assert render(20000.0) == "20000" and render(2.5) == "2.5" and render(7) == "7"
    assert render(["a", "b"]) == "a,b" and render("s") == "s"
    assert refs_in("x ${user_config.A} ${user_config.B} ${user_config.A} ${other.C}") == ["A", "B"]


def test_strict_and_finite_schema_values():
    assert parse_user_config({"K": {"type": "string", **BASE, "required": "yes"}})[1]
    assert parse_user_config({"K": {"type": "number", **BASE, "min": float("nan")}})[1]
    assert parse_user_config({"K": {"type": "number", **BASE, "default": float("inf")}})[1]


def test_bounds():
    long_key = "K" * 65
    assert parse_user_config({long_key: {"type": "string", **BASE}})[0] == {}
    many = {f"K{i}": {"type": "string", **BASE} for i in range(70)}
    schema, errors = parse_user_config(many)
    assert len(schema) == 64 and errors == ["userConfig has more than 64 options; the rest are ignored"]
    s = _opt(type="string")
    with pytest.raises(UserConfigError, match="at most 4096 characters"):
        coerce(s, "x" * 5000)
    with pytest.raises(UserConfigError, match="at most 64 items"):
        coerce(_opt(type="string", multiple=True), ",".join("a" * 70))
    assert "at most 4096" in parse_user_config({"K": {"type": "string", **BASE, "default": "x" * 5000}})[1][0]


def test_sensitive_value_never_in_errors(tmp_path):
    secret = "hunter2-" + "9" * 3
    num = _opt(type="number", sensitive=True, max=1)
    with pytest.raises(UserConfigError) as ei:
        coerce(num, "5000" + secret)
    assert secret not in str(ei.value) and "5000" not in str(ei.value)
    with pytest.raises(UserConfigError) as ei:
        coerce(_opt(type="file", sensitive=True), str(tmp_path / secret))
    assert secret not in str(ei.value)
    with pytest.raises(UserConfigError) as ei:
        coerce(_opt(type="string", sensitive=True), secret * 1000)
    assert secret not in str(ei.value)
    _, errors = parse_user_config({"K": {"type": "number", **BASE, "sensitive": True, "default": secret}})
    assert secret not in " ".join(errors)


def test_empty_path_rejected():
    for t in ("directory", "file"):
        with pytest.raises(UserConfigError):
            coerce(_opt(type=t), "  ")


def test_masked_and_display_text():
    s = _opt(type="string", sensitive=True)
    assert render_masked(s, "topsecret") == "set" and render_masked(s, None) == "not set"
    p = _opt(type="number")
    assert render_masked(p, 3.0) == "3" and render_masked(p, None) == "not set"
    out = display_text("[bold]hi\x1b[31m\u202e" + "x" * 500)
    assert "\x1b" not in out and "\\[bold]" in out and "\\u202e" in out and len(out) <= 204
