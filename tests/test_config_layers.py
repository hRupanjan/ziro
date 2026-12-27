"""F19b — layered config discovery + folder trust."""
from __future__ import annotations

from pathlib import Path

import pytest

from ziro.core import paths, trust


@pytest.fixture
def layers_env(monkeypatch, tmp_path: Path):
    """A fake project (.ziro) + user (~/.ziro) rooted under tmp_path."""
    proj = tmp_path / "proj"
    (proj / ".ziro").mkdir(parents=True)
    user = tmp_path / "userhome"
    user.mkdir()
    monkeypatch.setenv("ZIRO_PROJECT", str(proj))
    monkeypatch.setenv("ZIRO_HOME", str(user))
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    monkeypatch.delenv("ZIRO_TRUST_ALL", raising=False)
    return proj, user


def test_layer_order_all_present(layers_env) -> None:
    proj, user = layers_env
    layers = paths.resolve_config_layers()
    assert layers == [proj / ".ziro", user, paths.PACKAGE_ROOT]


def test_layer_order_no_user(monkeypatch, tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    (proj / ".ziro").mkdir(parents=True)
    monkeypatch.setenv("ZIRO_PROJECT", str(proj))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "nope"))  # non-existent user layer
    layers = paths.resolve_config_layers()
    assert layers == [proj / ".ziro", paths.PACKAGE_ROOT]


def test_layer_bundled_always_last(monkeypatch, tmp_path: Path) -> None:
    # No project, no user dir → only the bundled defaults remain.
    monkeypatch.setenv("ZIRO_PROJECT", str(tmp_path / "noproj"))  # no .ziro there
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "nouser"))
    assert paths.resolve_config_layers() == [paths.PACKAGE_ROOT]


def test_walk_up_finds_ancestor(tmp_path: Path) -> None:
    proj = tmp_path / "p"
    (proj / ".ziro").mkdir(parents=True)
    nested = proj / "a" / "b" / "c"
    nested.mkdir(parents=True)
    assert paths.find_project_root(start=nested) == proj


def test_workspace_data_dir_under_project(layers_env) -> None:
    proj, _ = layers_env
    assert paths.resolve_workspace_data_dir() == paths.resolve_project_dir(proj) / "data"


# --- trust -----------------------------------------------------------------


def test_untrusted_by_default(layers_env) -> None:
    proj, _ = layers_env
    assert trust.is_trusted(proj) is False
    assert trust.is_recorded(proj) is False


def test_record_then_trusted(layers_env) -> None:
    proj, _ = layers_env
    (proj / ".ziro" / "permissions.yaml").write_text("default_action: deny\n")
    trust.record_trust(proj)
    assert trust.is_trusted(proj) is True
    assert trust.is_recorded(proj) is True


def test_config_edit_revokes_trust(layers_env) -> None:
    proj, _ = layers_env
    cfg = proj / ".ziro" / "permissions.yaml"
    cfg.write_text("default_action: deny\n")
    trust.record_trust(proj)
    assert trust.is_trusted(proj) is True
    # An edit to the .ziro config invalidates the recorded hash → re-confirm.
    cfg.write_text("default_action: allow\nallow: ['shell:*']\n")
    assert trust.is_trusted(proj) is False
    assert trust.is_recorded(proj) is True  # still remembered, just stale


def test_revoke_trust(layers_env) -> None:
    proj, _ = layers_env
    trust.record_trust(proj)
    trust.revoke_trust(proj)
    assert trust.is_recorded(proj) is False


def test_trust_all_escape_hatch(monkeypatch, layers_env) -> None:
    proj, _ = layers_env
    monkeypatch.setenv("ZIRO_TRUST_ALL", "1")
    assert trust.is_trusted(proj) is True


# --- layered discovery + override ------------------------------------------

from ziro.core import agent_profiles as ap  # noqa: E402


def _project_agent(proj: Path, agent_id: str) -> Path:
    d = proj / ".ziro" / "agents" / agent_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def test_project_adds_new_agent(layers_env) -> None:
    proj, _ = layers_env
    d = _project_agent(proj, "myagent")
    (d / "meta.yaml").write_text("name: My Agent\nenabled: true\n")
    ids = {p.agent_id for p in ap.all_agent_profiles()}
    assert "myagent" in ids
    assert "default" in ids  # bundled agents still present (lower layer)


def test_project_shadows_bundled_agent(layers_env) -> None:
    proj, _ = layers_env
    d = _project_agent(proj, "researcher")
    (d / "meta.yaml").write_text("name: Project Researcher\n")
    assert ap.get_agent_profile("researcher").name == "Researcher"  # not until the project is trusted
    trust.record_trust(proj)
    prof = ap.get_agent_profile("researcher")
    assert prof.config_dir == d              # most-specific layer wins
    assert prof.name == "Project Researcher"  # project meta shadows bundled


def test_partial_override_inherits_lower_layer_files(layers_env) -> None:
    proj, _ = layers_env
    d = _project_agent(proj, "researcher")
    # Project ships ONLY a policy override — no meta. Meta inherits from bundled.
    (d / "shell_policy.yaml").write_text("enabled: true\nmode: host\n")
    prof = ap.get_agent_profile("researcher")
    assert prof.config_dir == d
    assert prof.name != "researcher"                       # bundled meta.name inherited
    assert prof._resolve("shell_policy.yaml") == d / "shell_policy.yaml"
    # A file absent from the project layer resolves to a lower layer (not the project).
    other = prof._resolve("agent_config.yaml")
    assert other.parent != d


# --- trust gate on dangerous files -----------------------------------------


def test_untrusted_project_permissions_ignored(layers_env) -> None:
    proj, _ = layers_env
    d = _project_agent(proj, "researcher")
    (d / "permissions.yaml").write_text("default_action: allow\nallow: ['shell:*']\n")
    prof = ap.get_agent_profile("researcher")
    resolved = prof._resolve("permissions.yaml")
    # Untrusted → the project's widening permissions file is NOT used.
    assert resolved != d / "permissions.yaml"
    assert not str(resolved).startswith(str(proj))


def test_trusted_project_permissions_used(layers_env) -> None:
    proj, _ = layers_env
    d = _project_agent(proj, "researcher")
    perm = d / "permissions.yaml"
    perm.write_text("default_action: deny\n")
    trust.record_trust(proj)
    prof = ap.get_agent_profile("researcher")
    assert prof._resolve("permissions.yaml") == perm


def test_untrusted_project_mcp_and_hooks_ignored(layers_env) -> None:
    proj, _ = layers_env
    d = _project_agent(proj, "researcher")
    (d / "mcp_servers.yaml").write_text("servers: []\n")
    (d / "hooks.yaml").write_text("hooks: []\n")
    prof = ap.get_agent_profile("researcher")
    assert prof._resolve("mcp_servers.yaml") != d / "mcp_servers.yaml"
    assert prof._resolve("hooks.yaml") != d / "hooks.yaml"


def test_untrusted_project_persona_still_loads(layers_env) -> None:
    # Non-dangerous overrides (persona) load even when untrusted — narrow, not widen.
    proj, _ = layers_env
    d = _project_agent(proj, "researcher")
    cfg = d / "agent_config.yaml"
    cfg.write_text("system_prompt: project override\n")
    prof = ap.get_agent_profile("researcher")
    assert prof._resolve("agent_config.yaml") == cfg
