import json
from pathlib import Path

from ziro.plugins.validate import validate_plugin_dir
from ziro.skills.frontmatter import validate_open_standard

GOOD = {"name": "p", "version": "1.0.0", "description": "d", "author": "a"}


def _plugin(tmp_path: Path, skills: dict[str, str]) -> Path:
    d = tmp_path / "p"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(GOOD), encoding="utf-8")
    for folder, text in skills.items():
        (d / "skills" / folder).mkdir(parents=True)
        (d / "skills" / folder / "SKILL.md").write_text(text, encoding="utf-8")
    return d


def test_conforming_skill_has_no_warning(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, {"good-skill": "---\nname: good-skill\ndescription: Does a thing.\n---\nb\n"}))
    assert r.warnings == [] and r.result() == "passed"


def test_open_standard_violations_are_warnings_from_the_single_parser(tmp_path):
    fm = {"name": "Bad--Name", "description": "x" * 1100, "metadata": {"k": 1}}
    expected = [f"skills.Bad--Name: {m}" for m in validate_open_standard(fm)]
    assert expected  # the parser reports at least the name, description and metadata rules
    text = "---\nname: Bad--Name\ndescription: " + "x" * 1100 + "\nmetadata:\n  k: 1\n---\nb\n"
    r = validate_plugin_dir(_plugin(tmp_path, {"Bad--Name": text}))
    assert [w for w in r.warnings if w.startswith("skills.")] == expected
    assert r.errors == [] and r.result() == "passed_with_warnings" and r.result(strict=True) == "failed"


def test_name_differing_from_folder_is_a_warning(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, {"folder-a": "---\nname: other-name\ndescription: d\n---\nb\n"}))
    assert r.warnings == ['skills.folder-a: name "other-name" differs from its folder name; '
                          "Claude Code uses the name, the Agent Skills standard requires them to match"]
    assert r.errors == []


def test_cc_allowed_tools_forms_do_not_warn(tmp_path):
    skills = {
        "space-form": "---\nname: space-form\ndescription: d\nallowed-tools: Read Grep\n---\nb\n",
        "comma-form": "---\nname: comma-form\ndescription: d\nallowed-tools: Read, Grep\n---\nb\n",
        "list-form": "---\nname: list-form\ndescription: d\nallowed-tools:\n  - Read\n  - Grep\n---\nb\n",
    }
    assert validate_plugin_dir(_plugin(tmp_path, skills)).warnings == []
