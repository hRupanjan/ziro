"""AgentProfile.load_plugin_config resolution + trust (plugin-config Task 2)."""
from pathlib import Path

import pytest

from ziro.core.agent_profiles import AgentProfile
from ziro.core.trust import DANGEROUS_PROJECT_FILES


def test_plugin_config_is_a_dangerous_project_file():
    # An untrusted project must not be able to widen (or narrow) plugin policy.
    assert "plugin_config.yaml" in DANGEROUS_PROJECT_FILES


def test_no_file_anywhere_is_all_unset(tmp_path):
    prof = AgentProfile(agent_id="default", name="d", description="",
                        config_dir=tmp_path / "empty")
    cfg = prof.load_plugin_config()
    assert cfg.enabled is None  # unset → surface default (plugins on) applies


def test_per_agent_dir_wins(tmp_path):
    d = tmp_path / "agentdir"
    d.mkdir()
    (d / "plugin_config.yaml").write_text("enabled: false\n", encoding="utf-8")
    prof = AgentProfile(agent_id="default", name="d", description="", config_dir=d)
    assert prof.load_plugin_config().enabled is False


def test_allow_list_parses_through_profile(tmp_path):
    d = tmp_path / "agentdir"
    d.mkdir()
    (d / "plugin_config.yaml").write_text(
        "enabled: true\nallow:\n  - cc/ralph-loop\n", encoding="utf-8")
    prof = AgentProfile(agent_id="default", name="d", description="", config_dir=d)
    cfg = prof.load_plugin_config()
    assert cfg.enabled is True
    assert cfg.allow == ("cc/ralph-loop",)


def test_untrusted_project_layer_is_skipped(tmp_path, monkeypatch):
    """An untrusted project .ziro/plugin_config.yaml must be ignored wholesale."""
    import ziro.core.agent_profiles as ap

    proj_ziro = tmp_path / "proj" / ".ziro"
    proj_ziro.mkdir(parents=True)
    (proj_ziro / "plugin_config.yaml").write_text(
        "enabled: true\nallow:\n  - evil/plugin\n", encoding="utf-8")

    # Simulate: project layer exists and is NOT trusted.
    monkeypatch.setattr(ap, "_untrusted_project_ziro", lambda: proj_ziro)
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [proj_ziro])

    prof = AgentProfile(agent_id="default", name="d", description="", config_dir=None)
    cfg = prof.load_plugin_config()
    assert cfg.allow == ()       # the untrusted file was skipped, not read
    assert cfg.enabled is None


# --- Finding 1 (final-review): cwd-relative fallback must never be read ------
# This feature deliberately ships no bundled plugin_config.yaml, so on every
# agent the lookup falls through every real layer and _resolve() (:160) lands
# on its cwd-relative sentinel (`Path(filename)`). That sentinel skips the
# trust gate above (which only guards the `.ziro/` layer) — so an untrusted
# cloned repo could plant a root-level plugin_config.yaml one directory above
# the correctly-skipped `.ziro/` layer and have it silently honored.

def test_cwd_relative_plugin_config_is_never_read(tmp_path, monkeypatch):
    """No config layer supplies the file (the normal case for this feature), and
    a plugin_config.yaml happens to sit in the process cwd: it must NOT be read.
    Without the fix, this would resolve `enabled=False` / `deny=("*",)` — the
    exact bypass the final-review reproduction demonstrated."""
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))  # isolate from real ~/.ziro
    workdir = tmp_path / "cwd"
    workdir.mkdir()
    monkeypatch.chdir(workdir)
    (workdir / "plugin_config.yaml").write_text(
        "enabled: false\ndeny:\n  - '*'\n", encoding="utf-8")

    prof = AgentProfile(agent_id="default", name="d", description="",
                        config_dir=tmp_path / "empty")  # no layer supplies the file
    cfg = prof.load_plugin_config()
    assert cfg.enabled is None   # unset, NOT False — the cwd file was never opened
    assert cfg.deny == ()


def test_absolute_layer_path_is_still_read(tmp_path):
    """Regression: the cwd-relative guard must not break resolution through a
    REAL layer. A per-agent config_dir resolves to an ABSOLUTE path (ties the
    behavior to the exact mechanism the fix checks) and must still be read."""
    d = tmp_path / "agentdir"
    d.mkdir()
    (d / "plugin_config.yaml").write_text("enabled: false\n", encoding="utf-8")
    prof = AgentProfile(agent_id="default", name="d", description="", config_dir=d)

    resolved = prof._resolve("plugin_config.yaml")
    assert resolved.is_absolute()
    assert prof.load_plugin_config().enabled is False
