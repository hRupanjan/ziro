"""D86: Agent Skills open-standard checks are warnings only; the parser never rejects."""

from ziro.skills.frontmatter import parse_skill_frontmatter, validate_open_standard


def test_clean_open_standard_skill_has_no_warnings():
    fm = {"name": "pdf-tools", "description": "Work with PDFs.", "license": "MIT",
          "compatibility": "Python 3.12", "metadata": {"author": "a"}, "allowed-tools": "Read Bash"}
    assert validate_open_standard(fm) == []


def test_each_rule_warns_with_exact_text():
    assert validate_open_standard({}) == [
        "name is missing (the Agent Skills standard requires it)",
        "description is missing (the Agent Skills standard requires it)"]
    got = validate_open_standard({"name": "Bad--Name-", "description": "d" * 1025, "license": 3,
                                  "compatibility": "c" * 501, "metadata": {"k": 1}})
    assert got == [
        'name "Bad--Name-" must use lowercase letters, digits and single hyphens, with no leading or trailing hyphen',
        "description is longer than 1024 characters",
        "license must be a string",
        "compatibility must be a string of at most 500 characters",
        "metadata must map strings to strings"]
    assert validate_open_standard({"name": "a" * 65, "description": "d"}) == [
        f'name "{"a" * 65}" must be 1 to 64 characters']


def test_both_allowed_tools_forms_never_warn():
    for form in ("Read Grep", "Read, Grep", ["Read", "Grep"]):
        assert validate_open_standard({"name": "x", "description": "d", "allowed-tools": form}) == []


def test_parser_accepts_what_the_validator_warns_about():
    fm = parse_skill_frontmatter({"name": "Bad Name", "description": "d" * 2000, "metadata": "x"})
    assert fm.name == "Bad Name" and len(fm.description) == 2000 and fm.metadata == {}


def test_cc_extension_and_unknown_keys_never_warn():
    assert validate_open_standard({"name": "x", "description": "d", "context": "fork", "model": "opus",
                                   "user-invocable": False, "whatever": 1}) == []
