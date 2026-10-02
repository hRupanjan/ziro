"""run_doctor over real config layers built in tmp dirs."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from ziro.config_doctor import Issue, run_doctor
from ziro.config_doctor import effects as E


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str]) -> Path:
    root = tmp_path / "proj"
    for rel, body in files.items():
        p = root / ".ziro" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body.encode("utf-8") if isinstance(body, str) else body)
    monkeypatch.setenv("ZIRO_PROJECT", str(root))
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    return root


def _mine(root: Path) -> list[Issue]:
    return [i for i in run_doctor().issues if Path(i.file).is_relative_to(root)]


def _by_path(issues: list[Issue]) -> dict[str, Issue]:
    return {i.path: i for i in issues}


def test_bundled_and_repo_config_clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ZIRO_PROJECT", raising=False)
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    report = run_doctor()
    assert report.issues == [], [(i.file, i.path, i.message) for i in report.issues]
    assert report.files_checked >= 14  # 9 bundled agents, the registry, 4 flavours


def test_agent_settings_problems(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": (
        "meta:\n  name: [x]\n  retry:\n    max_attempts: 0\n"
        "shell:\n  enabeld: true\n  timeout_s: soon\n"
        "plugins:\n  enabeld: true\n"
        "modes:\n  enabled: [1]\n"
        "shel: {}\n"
    )})
    # plugins is a dangerous section, so the untrusted tmp project also warns; errors only here.
    got = _by_path([i for i in _mine(root) if i.severity == "error"])
    assert got["meta.name"].effect == E.DEFAULT_USED and got["meta.name"].line == 2
    # RetryConfig checks max_attempts in a model validator, so the error sits on retry.
    assert got["meta.retry"].effect == E.FAILS and "max_attempts" in got["meta.retry"].message
    assert (got["shell.enabeld"].message, got["shell.enabeld"].effect, got["shell.enabeld"].line) == ("unknown key", E.IGNORED, 6)
    assert got["shell.timeout_s"].effect == E.FAILS and "'soon'" in got["shell.timeout_s"].message
    assert got["plugins.enabeld"].effect == E.PLUGINS_OFF
    assert got["modes.enabled"].effect == E.MODES_OFF
    assert (got["shel"].message, got["shel"].effect) == ("unknown section", E.IGNORED)
    assert all(i.severity == "error" and i.layer == "project" for i in got.values())


def test_yaml_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": "meta:\n  name: A\nshell: [x\n"})
    (i,) = _mine(root)
    assert i.message.startswith("YAML syntax error") and i.effect == E.AGENT_YAML and i.line is not None


def test_empty_file_is_fine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": "# nothing yet\n"})
    assert _mine(root) == []


def test_unreadable_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": b"meta:\n  name: \xff\xfe\n"})  # type: ignore[dict-item]
    (i,) = _mine(root)
    assert i.message.startswith("cannot read")


def test_mcp_problems(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": (
        "mcp:\n  servers:\n"
        "    bad:\n      transport: sse\n      url: u\n      auth: {type: oauth}\n"
        "    typo:\n      transport: sse\n      ulr: u\n"
        "    fine:\n      command: npx\n      timeout_s: ${T}\n"
    )})
    got = _by_path([i for i in _mine(root) if i.severity == "error"])
    assert got["mcp.servers.bad"].effect == E.SERVER_UNUSED
    assert got["mcp.servers.typo.ulr"].effect == E.IGNORED
    assert not any(p.startswith("mcp.servers.fine") for p in got)


def test_runtime_accepted_inputs_not_flagged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": (
        "tools:\n  denylist: web:web_fetch\n"
        "guardrails:\n  backends:\n    regex_injection:\n      detect_base64: false\n"
    )})
    assert _mine(root) == []


def test_split_file_and_shadowing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {
        "agents/a/settings.yaml": "shell:\n  enabled: true\n",
        "agents/a/shell_policy.yaml": "enabeld: true\n",
        "agents/b/websearch_policy.yaml": "enabled: [1]\n",
    })
    issues = _mine(root)
    split = [i for i in issues if i.file.endswith("shell_policy.yaml")]
    assert {(i.severity, i.path) for i in split} == {("error", "enabeld"), ("warning", "")}
    assert any(i.effect == E.SHADOWED for i in split)
    ws = [i for i in issues if i.file.endswith("websearch_policy.yaml")]
    assert [(i.path, i.effect) for i in ws] == [("enabled", E.FAILS)]


def test_layer_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"settings.yaml": (
        "resources:\n  subagents:\n    max_parallel: x\n"
        "security:\n  fs_deny_path: [a]\n"
        "skils: {}\n"
    )})
    got = _by_path(_mine(root))
    assert got["resources.subagents.max_parallel"].effect == E.RESOURCES_FAIL
    assert got["security.fs_deny_path"].effect == E.IGNORED
    assert got["skils"].message == "unknown section"


def test_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/registry.yaml": "default: nope\n"})
    (i,) = _mine(root)
    assert (i.severity, i.path, i.effect) == ("warning", "default", E.REGISTRY_FALLBACK)
    root2 = _project(tmp_path / "two", monkeypatch, {"agents/registry.yaml": "default: 7\n"})
    errs = [i for i in _mine(root2) if i.severity == "error"]
    assert [(i.path, i.effect) for i in errs] == [("default", E.REGISTRY_DEFAULT)]


def test_flavour(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"flavours/f/flavour.yaml": (
        "nmae: f\nagents: [default, ghost]\n"
        "shared_policies:\n  shel_policy.yaml: {enabled: true}\n  shell_policy.yaml: {timeout_s: soon}\n"
    )})
    got = _by_path(_mine(root))
    assert got["nmae"].effect == E.IGNORED
    assert got["shared_policies.shel_policy.yaml"].effect == E.OVERLAY_IGNORED
    assert got["shared_policies.shell_policy.yaml.timeout_s"].effect == E.OVERLAY_VALUE
    assert (got["agents"].severity, got["agents"].effect) == ("warning", E.FLAVOUR_AGENT)


def test_untrusted_project_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {
        "agents/a/settings.yaml": "permissions:\n  default_action: allow\n",
        "agents/a/hooks.yaml": "hooks: []\n",
    })
    warn = [i for i in _mine(root) if i.severity == "warning"]
    assert {i.effect for i in warn} == {E.UNTRUSTED} and len(warn) == 2


def test_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": "shell:\n  enabeld: true\n"})

    def tree() -> dict[str, str]:
        return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in tmp_path.rglob("*") if p.is_file()}

    before = tree()
    run_doctor()
    assert tree() == before


def test_nothing_on_stderr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    _project(tmp_path, monkeypatch, {
        "agents/a/settings.yaml": "subagents:\n  max_parallel: 9\n  max_background: 1\nmodes:\n  enabled: [1]\n",
        "settings.yaml": "resources:\n  subagents:\n    max_parallel: 9\n    max_background: 1\n",
    })
    run_doctor()
    out = capfd.readouterr()
    assert (out.out, out.err) == ("", "")
