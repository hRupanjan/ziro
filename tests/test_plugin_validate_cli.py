import json
import zipfile
from pathlib import Path

import pytest

from ziro_cli.cli.plugin import run

GOOD = {"name": "good-plugin", "version": "1.0.0", "description": "d", "author": "a"}


def _plugin(root: Path, manifest: dict) -> Path:
    d = root / "good-plugin"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (d / "skills" / "s").mkdir(parents=True)
    (d / "skills" / "s" / "SKILL.md").write_text("---\nname: s\ndescription: d\n---\nb\n", encoding="utf-8")
    return d


def _last(capsys) -> str:
    return capsys.readouterr().out.rstrip().splitlines()[-1]


def test_pass(tmp_path, capsys):
    assert run(["validate", str(_plugin(tmp_path, GOOD))]) == 0
    assert _last(capsys) == "Validation passed"


def test_warnings_pass_unless_strict(tmp_path, capsys):
    d = _plugin(tmp_path, {"name": "good-plugin"})
    assert run(["validate", str(d)]) == 0
    assert _last(capsys) == "Validation passed with warnings"
    assert run(["validate", str(d), "--strict"]) == 1
    assert _last(capsys) == "Validation failed"


def test_errors_fail_and_text_is_ascii(tmp_path, capsys):
    assert run(["validate", str(_plugin(tmp_path, {**GOOD, "name": "claude"}))]) == 1
    out = capsys.readouterr().out
    out.encode("ascii")
    assert f"Validating plugin {tmp_path / 'good-plugin'}" in out
    assert '  error: Plugin name "claude" is reserved: it passes as one of Anthropic\'s own' in out
    assert out.rstrip().endswith("Validation failed")


def test_json_output(tmp_path, capsys):
    assert run(["validate", str(_plugin(tmp_path, {"name": "good-plugin"})), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["result"] == "passed_with_warnings" and data["strict"] is False
    (rep,) = data["reports"]
    assert set(rep) == {"kind", "path", "name", "result", "errors", "warnings", "notes"}
    assert rep["kind"] == "plugin" and rep["name"] == "good-plugin" and len(rep["warnings"]) == 3


def test_json_strict_flag_and_result(tmp_path, capsys):
    d = _plugin(tmp_path, {"name": "good-plugin"})
    assert run(["validate", str(d), "--json", "--strict"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["result"] == "failed" and data["strict"] is True
    assert data["reports"][0]["result"] == "failed"


def test_marketplace_dir_and_file_and_both(tmp_path, capsys):
    m = tmp_path / "m"
    (m / ".claude-plugin").mkdir(parents=True)
    (m / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"name": "m", "owner": {"name": "o"}, "plugins": []}), encoding="utf-8")
    assert run(["validate", str(m), "--json"]) == 0
    assert [r["kind"] for r in json.loads(capsys.readouterr().out)["reports"]] == ["marketplace"]
    assert run(["validate", str(m / ".claude-plugin" / "marketplace.json"), "--json"]) == 0
    assert [r["kind"] for r in json.loads(capsys.readouterr().out)["reports"]] == ["marketplace"]
    (m / ".claude-plugin" / "plugin.json").write_text(json.dumps({**GOOD, "name": "m"}), encoding="utf-8")
    assert run(["validate", str(m), "--json"]) == 0
    assert [r["kind"] for r in json.loads(capsys.readouterr().out)["reports"]] == ["plugin", "marketplace"]


def test_agents_and_bare_marketplace_files(tmp_path, capsys):
    data = json.dumps({"name": "m", "owner": {"name": "o"}, "plugins": [{"name": "a", "source": "./a"}]})
    (tmp_path / "a" / ".claude-plugin").mkdir(parents=True)
    (tmp_path / "a" / ".claude-plugin" / "plugin.json").write_text(json.dumps(GOOD), encoding="utf-8")
    (tmp_path / ".agents" / "plugins").mkdir(parents=True)
    f = tmp_path / ".agents" / "plugins" / "marketplace.json"
    f.write_text(data, encoding="utf-8")
    assert run(["validate", str(f), "--json"]) == 0
    (rep,) = json.loads(capsys.readouterr().out)["reports"]
    assert rep["path"] == str(tmp_path) and rep["warnings"] == [] and rep["errors"] == []
    (tmp_path / "marketplace.json").write_text(data, encoding="utf-8")
    assert run(["validate", str(tmp_path / "marketplace.json"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["reports"][0]["path"] == str(tmp_path)


def test_plugin_json_file_target(tmp_path, capsys):
    d = _plugin(tmp_path, GOOD)
    assert run(["validate", str(d / ".claude-plugin" / "plugin.json"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["reports"][0]["path"] == str(d)


def test_missing_and_non_plugin_paths(tmp_path, capsys):
    assert run(["validate", str(tmp_path / "nope")]) == 1
    assert f"{(tmp_path / 'nope').as_posix()} does not exist" in capsys.readouterr().out
    (tmp_path / "empty").mkdir()
    assert run(["validate", str(tmp_path / "empty")]) == 1
    assert "is not a plugin or marketplace directory" in capsys.readouterr().out


def test_a_file_and_a_zip_are_refused_not_extracted(tmp_path, capsys):
    f = tmp_path / "notes.txt"
    f.write_text("x", encoding="utf-8")
    assert run(["validate", str(f)]) == 1
    assert "is not a plugin or marketplace directory" in capsys.readouterr().out
    z = tmp_path / "p.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr(".claude-plugin/plugin.json", json.dumps(GOOD))
    before = sorted(p.name for p in tmp_path.iterdir())
    assert run(["validate", str(z), "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["result"] == "failed" and "is not a plugin or marketplace directory" in data["reports"][0]["errors"][0]
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_validate_does_not_build_the_registry(tmp_path):
    import ziro.plugins.discovery as disc
    seeded = disc._REGISTRY
    run(["validate", str(_plugin(tmp_path, GOOD))])
    assert disc._REGISTRY is seeded


# --- plugin-provided text is neutralised in every output ------------------------------------------

EVIL = "evil\x1b[31m\x1b]0;pwned\x07[bold red]x‮\r\nforged: Validation passed"


def test_text_output_is_sanitized(tmp_path, capsys):
    d = _plugin(tmp_path, {**GOOD, "name": EVIL, "bogus\x1b[2J": 1})
    assert run(["validate", str(d)]) == 1
    out = capsys.readouterr().out
    out.encode("ascii")
    assert "\x1b" not in out and "\r" not in out and "\x07" not in out
    assert all(not ln.startswith("forged") for ln in out.splitlines())
    assert out.rstrip().splitlines()[-1] == "Validation failed"


def test_json_output_is_sanitized(tmp_path, capsys):
    d = _plugin(tmp_path, {**GOOD, "name": EVIL})
    assert run(["validate", str(d), "--json"]) == 1
    raw = capsys.readouterr().out
    data = json.loads(raw)
    assert "\x1b" not in raw
    strings = [data["reports"][0]["name"], data["reports"][0]["path"], *data["reports"][0]["errors"]]
    assert all(s.isascii() and "\x1b" not in s and "\n" not in s and "\x07" not in s for s in strings)


def test_a_hostile_directory_name_is_sanitized(tmp_path, capsys):
    d = tmp_path / "x\x1b[31my"
    try:
        (d / ".claude-plugin").mkdir(parents=True)
    except OSError:  # a control character is not valid in a Windows file name: nothing to sanitize there
        pytest.skip("this file system cannot hold a control character in a name")
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(GOOD), encoding="utf-8")
    run(["validate", str(d)])
    out = capsys.readouterr().out
    assert "\x1b" not in out
    out.encode("ascii")


def test_hostile_marketplace_through_the_cli(tmp_path, capsys):
    m = tmp_path / "m"
    (m / ".claude-plugin").mkdir(parents=True)
    (m / ".claude-plugin" / "marketplace.json").write_bytes(b"\xff\xfe[" * 50)
    assert run(["validate", str(m), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["result"] == "failed"
    (m / ".claude-plugin" / "marketplace.json").write_text("[" * 100000, encoding="utf-8")
    assert run(["validate", str(m)]) == 1
    assert capsys.readouterr().out.rstrip().endswith("Validation failed")


def test_marketplace_file_symlinked_out_of_the_tree_is_not_read(tmp_path, capsys):
    secret = tmp_path / "secret.json"
    secret.write_text(json.dumps({"name": "TOPSECRET", "owner": {"name": "o"}, "plugins": []}), encoding="utf-8")
    m = tmp_path / "m"
    (m / ".claude-plugin").mkdir(parents=True)
    (m / ".claude-plugin" / "marketplace.json").symlink_to(secret)
    assert run(["validate", str(m), "--json"]) == 1
    out = capsys.readouterr().out
    assert "TOPSECRET" not in out and "leaves the directory" in out
