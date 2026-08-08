"""AgentProfile.load_plugin_config resolution + trust (plugin-config Task 2)."""
from pathlib import Path

import pytest

from ziro.core.agent_profiles import AgentProfile
from ziro.core.trust import DANGEROUS_PROJECT_FILES

# An agent id that no config layer ships a plugin_config.yaml for. The `default`
# agent DOES bundle one, which would shadow the "no layer supplies the file"
# path these tests exist to exercise and silently render them vacuous — hence a
# synthetic id, plus `_assert_no_layer_supplies_it()` below as a live guard.
NO_BUNDLED_AGENT = "_gate_probe_"


def _assert_no_layer_supplies_it(prof: AgentProfile) -> None:
    """Precondition guard: prove `_resolve` really fell through every layer to
    its cwd-relative sentinel. Without this, adding a bundled plugin_config.yaml
    for this agent id would make the tests below pass for the wrong reason."""
    resolved = prof._resolve("plugin_config.yaml")
    assert not resolved.is_absolute(), (
        f"a config layer now supplies plugin_config.yaml for "
        f"{prof.agent_id!r} ({resolved}) — these tests no longer exercise the "
        f"cwd-sentinel path; point NO_BUNDLED_AGENT at an agent without one"
    )


def test_plugin_config_is_a_dangerous_project_file():
    # An untrusted project must not be able to widen (or narrow) plugin policy.
    assert "plugin_config.yaml" in DANGEROUS_PROJECT_FILES


def test_no_file_anywhere_is_default_off(tmp_path):
    """No layer supplies the file ⇒ this agent surfaces NO plugins. A YAML agent
    opts INTO plugins by shipping a plugin_config.yaml (the `default` Generalist
    does); silence means off, so a new agent doesn't inherit whatever the machine
    happens to have installed."""
    prof = AgentProfile(agent_id=NO_BUNDLED_AGENT, name="d", description="",
                        config_dir=tmp_path / "empty")
    _assert_no_layer_supplies_it(prof)
    cfg = prof.load_plugin_config()
    assert cfg.enabled is False


def test_bundled_generalist_policy_is_permissive():
    """The shipped `default` (Generalist) plugin_config.yaml must stay
    behavior-identical to no file at all: `enabled: true` with empty allow/deny
    is permissive, exactly like an unset gate. A bundled `enabled: false` (or a
    non-empty allow) would silently disable users' plugins on upgrade."""
    from ziro.plugins.discovery import apply_plugin_gate

    cfg = AgentProfile(agent_id="default", name="d", description="",
                       config_dir=None).load_plugin_config()
    assert cfg.enabled is True  # explicit, and permissive
    assert cfg.allow == ()      # empty allow == "no allowlist", not "nothing"
    assert cfg.deny == ()
    ids = {"a/one", "b/two"}
    assert apply_plugin_gate(ids, cfg) == ids  # a no-op gate, like today


def test_per_agent_dir_wins(tmp_path):
    d = tmp_path / "agentdir"
    d.mkdir()
    (d / "plugin_config.yaml").write_text("enabled: false\n", encoding="utf-8")
    prof = AgentProfile(agent_id="default", name="d", description="", config_dir=d)
    assert prof.load_plugin_config().enabled is False


def test_file_that_omits_enabled_is_still_on(tmp_path):
    """Default-off applies to the ABSENCE of a file, not to an unset `enabled` key
    inside one. A file that only narrows (`allow`/`deny`) means the author wanted
    plugins, constrained — so the gate stays permissive-within-the-allowlist."""
    from ziro.plugins.discovery import apply_plugin_gate

    d = tmp_path / "agentdir"
    d.mkdir()
    (d / "plugin_config.yaml").write_text("allow:\n  - cc/ralph-loop\n", encoding="utf-8")
    # NO_BUNDLED_AGENT: a "default" id would deep-merge the bundled default's
    # plugin_config (which sets enabled) under this allow-only file (per-layer
    # dual-read), masking the "omits enabled" case this test exercises.
    prof = AgentProfile(agent_id=NO_BUNDLED_AGENT, name="d", description="", config_dir=d)
    cfg = prof.load_plugin_config()
    assert cfg.enabled is None
    assert apply_plugin_gate({"cc/ralph-loop", "cc/other"}, cfg) == {"cc/ralph-loop"}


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
    assert cfg.enabled is False  # nothing supplied a file → default-off


# --- Finding 1 (final-review): cwd-relative fallback must never be read ------
# Whenever NO config layer supplies plugin_config.yaml, _resolve() (:160) falls
# through to its cwd-relative sentinel (`Path(filename)`). That sentinel skips
# the trust gate above (which only guards the `.ziro/` layer) — so an untrusted
# cloned repo could plant a root-level plugin_config.yaml one directory above
# the correctly-skipped `.ziro/` layer and have it silently honored.
# The `default` agent now bundles a copy, so these use NO_BUNDLED_AGENT (and
# guard the precondition) to keep exercising the sentinel path for real.

def test_cwd_relative_plugin_config_is_never_read(tmp_path, monkeypatch):
    """No config layer supplies the file, and a plugin_config.yaml happens to sit
    in the process cwd: it must NOT be read — the bypass the final-review
    reproduction demonstrated.

    The planted file WIDENS (`enabled: true`, an allow entry) so the assertions
    stay non-vacuous now that "no file anywhere" itself resolves to
    `enabled=False`: if the cwd file were read, `enabled` would be True."""
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))  # isolate from real ~/.ziro
    workdir = tmp_path / "cwd"
    workdir.mkdir()
    monkeypatch.chdir(workdir)
    (workdir / "plugin_config.yaml").write_text(
        "enabled: true\nallow:\n  - '*'\n", encoding="utf-8")

    prof = AgentProfile(agent_id=NO_BUNDLED_AGENT, name="d", description="",
                        config_dir=tmp_path / "empty")  # no layer supplies the file
    _assert_no_layer_supplies_it(prof)
    cfg = prof.load_plugin_config()
    assert cfg.enabled is False  # default-off, NOT True — the cwd file was never opened
    assert cfg.allow == ()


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
