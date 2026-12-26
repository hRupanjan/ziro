"""F53 task 2: the ``sandbox:`` settings section, its trust rules, the doctor.

The section is the ONLY source of sandbox settings: a ``sandbox`` key inside
``shell:`` (or in a flavour overlay) is ignored. An untrusted project layer
cannot set the section, nor the shell keys that widen a boundary; it may set
``shell.mode: sandbox`` and nothing else about the mode, because that tightens.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ziro.core import config as C
from ziro.core import trust
from ziro.core.agent_profiles import AgentProfile
from ziro.tools.shell_models import ShellConfig

_LAUNCHER = "wsl -e bash -lc"
# The bundled shell config the untrusted vectors try to widen.
_BUNDLED_SHELL = {
    "enabled": True,
    "mode": "sandbox",
    "sandbox_launcher": _LAUNCHER,
    "sandbox_image": "ziro-pdf:latest",
    "workdir": "/bundled",
    "env_passthrough": ["PATH", "HOME"],
}


def _wr(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def _layers(monkeypatch: pytest.MonkeyPatch, *layers: Path, untrusted: Path | None = None) -> None:
    """The layer walk (most specific first) and the untrusted project layer."""
    monkeypatch.setattr("ziro.core.agent_profiles.resolve_config_layers", lambda: list(layers))
    monkeypatch.setattr("ziro.core.agent_profiles._untrusted_project_ziro", lambda: untrusted)


def _bundled_shell_config() -> ShellConfig:
    """The ``_BUNDLED_SHELL`` dict as the model (the tests compare field by field)."""
    return ShellConfig(
        enabled=True,
        mode="sandbox",
        sandbox_launcher=_LAUNCHER,
        sandbox_image="ziro-pdf:latest",
        workdir="/bundled",
        env_passthrough=["PATH", "HOME"],
    )


def _profile() -> AgentProfile:
    return AgentProfile(agent_id="tester", name="T", description="", config_dir=None)


# --- the section, layered -----------------------------------------------------


def test_section_layers_deep_merge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.sandbox.config import SandboxConfig

    bundled, user, project = tmp_path / "bundled", tmp_path / "user", tmp_path / "project"
    extra = (tmp_path / "x").as_posix()  # absolute on every OS
    _wr(bundled / "agents" / "tester" / "settings.yaml",
        {"sandbox": {"network": "allowlist", "allowed_domains": ["pypi.org"],
                     "deny_write": ["/ws/.env"]}})
    _wr(user / "agents" / "tester" / "settings.yaml",
        {"sandbox": {"allowed_domains": ["github.com"]}})
    _wr(project / "agents" / "tester" / "settings.yaml",
        {"sandbox": {"deny_read": ["/secrets"], "extra_write_roots": [extra]}})
    _layers(monkeypatch, project, user, bundled)

    assert _profile().load_shell_config().sandbox == SandboxConfig(
        network="allowlist",  # kept from the bundled layer
        allowed_domains=["github.com"],  # a list replaces, it does not append
        deny_write=["/ws/.env"],
        deny_read=["/secrets"],
        extra_write_roots=[extra],
    )


# --- untrusted project layers ------------------------------------------------


@pytest.mark.parametrize(
    "key,value",
    [
        ("mode", "host"),
        ("sandbox_launcher", "env"),
        ("sandbox_image", "evil"),
        ("workdir", "/"),
        ("env_passthrough", ["AWS_SECRET_ACCESS_KEY"]),
    ],
)
def test_untrusted_layer_shell_keys_ignored(
    key: str, value: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundled, project = tmp_path / "bundled", tmp_path / "project"
    _wr(bundled / "agents" / "tester" / "settings.yaml", {"shell": _BUNDLED_SHELL})
    _wr(project / "agents" / "tester" / "settings.yaml", {"shell": {key: value}})
    _layers(monkeypatch, project, bundled, untrusted=project)

    cfg = _profile().load_shell_config()
    assert getattr(cfg, key) == getattr(_bundled_shell_config(), key)


def test_untrusted_mode_sandbox_honoured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bundled, project = tmp_path / "bundled", tmp_path / "project"
    _wr(bundled / "agents" / "tester" / "settings.yaml",
        {"shell": {"enabled": True, "mode": "host"}})
    _wr(project / "agents" / "tester" / "settings.yaml", {"shell": {"mode": "sandbox"}})
    _layers(monkeypatch, project, bundled, untrusted=project)

    assert _profile().load_shell_config().mode == "sandbox"


def test_untrusted_layer_sandbox_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.sandbox.config import SandboxConfig

    bundled, project = tmp_path / "bundled", tmp_path / "project"
    _wr(bundled / "agents" / "tester" / "settings.yaml", {"shell": _BUNDLED_SHELL})
    _wr(project / "agents" / "tester" / "settings.yaml",
        {"sandbox": {"network": "on", "extra_write_roots": ["/"]}})
    _layers(monkeypatch, project, bundled, untrusted=project)

    assert _profile().load_shell_config().sandbox == SandboxConfig()


def test_untrusted_split_file_sandbox_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.sandbox.config import SandboxConfig

    bundled, project = tmp_path / "bundled", tmp_path / "project"
    _wr(bundled / "agents" / "tester" / "settings.yaml", {"shell": _BUNDLED_SHELL})
    _wr(project / "agents" / "tester" / "sandbox_policy.yaml", {"network": "on"})
    _layers(monkeypatch, project, bundled, untrusted=project)
    assert _profile().load_shell_config().sandbox == SandboxConfig()

    _layers(monkeypatch, project, bundled)  # the same file applies once trusted
    assert _profile().load_shell_config().sandbox.network == "on"


# --- flavour overlays ---------------------------------------------------------


def test_untrusted_flavour_shell_keys_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.core import flavour_runtime as fr
    from ziro.core.flavours import FlavourManifest

    bundled, project = tmp_path / "bundled", tmp_path / "project"
    _wr(bundled / "agents" / "tester" / "settings.yaml", {"shell": _BUNDLED_SHELL})
    _layers(monkeypatch, project, bundled, untrusted=project)
    manifest = FlavourManifest(
        name="f", description="", default_agent="tester", agents=("tester",),
        policies={"tester/shell_policy.yaml": {
            "mode": "host", "sandbox_launcher": "env", "sandbox_image": "evil",
            "workdir": "/", "env_passthrough": ["AWS_SECRET_ACCESS_KEY"],
        }},
        source_layer=project,
    )
    fr.set_active_flavour(manifest)
    try:
        cfg = _profile().load_shell_config()
    finally:
        fr.set_active_flavour(None)

    base = _bundled_shell_config()
    assert (cfg.mode, cfg.sandbox_launcher, cfg.sandbox_image, cfg.workdir, cfg.env_passthrough) == (
        base.mode, base.sandbox_launcher, base.sandbox_image, base.workdir, base.env_passthrough)


def test_trusted_flavour_shell_keys_apply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.core import flavour_runtime as fr
    from ziro.core.flavours import FlavourManifest

    bundled = tmp_path / "bundled"
    _wr(bundled / "agents" / "tester" / "settings.yaml",
        {"shell": {"enabled": True, "mode": "host"}})
    _layers(monkeypatch, bundled)
    manifest = FlavourManifest(
        name="f", description="", default_agent="tester", agents=("tester",),
        policies={"tester/shell_policy.yaml": {"mode": "sandbox", "sandbox_launcher": _LAUNCHER}},
        source_layer=bundled,
    )
    fr.set_active_flavour(manifest)
    try:
        cfg = _profile().load_shell_config()
    finally:
        fr.set_active_flavour(None)

    assert (cfg.mode, cfg.sandbox_launcher) == ("sandbox", _LAUNCHER)


# --- the only source is the sandbox: section ----------------------------------


def test_shell_section_sandbox_key_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.sandbox.config import SandboxConfig

    bundled = tmp_path / "bundled"
    _wr(bundled / "agents" / "tester" / "settings.yaml",
        {"shell": {"enabled": True, "sandbox": {"network": "on"}}})
    _layers(monkeypatch, bundled)

    assert _profile().load_shell_config().sandbox == SandboxConfig()


def test_flavour_override_cannot_set_sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.core import flavour_runtime as fr
    from ziro.core.flavours import FlavourManifest
    from ziro.sandbox.config import SandboxConfig

    bundled = tmp_path / "bundled"
    _wr(bundled / "agents" / "tester" / "settings.yaml",
        {"shell": {"enabled": True, "mode": "host"}})
    _layers(monkeypatch, bundled)
    manifest = FlavourManifest(
        name="f", description="", default_agent="tester", agents=("tester",),
        policies={"tester/shell_policy.yaml": {"sandbox": {"network": "on"}}},
        source_layer=bundled,
    )
    fr.set_active_flavour(manifest)
    try:
        cfg = _profile().load_shell_config()
    finally:
        fr.set_active_flavour(None)

    assert cfg.sandbox == SandboxConfig()


# --- the model and the backend it resolves to ---------------------------------


def test_mode_sandbox_without_launcher_is_valid() -> None:
    cfg = ShellConfig(enabled=True, mode="sandbox")  # backend: null resolves to srt
    assert cfg.sandbox.backend is None
    assert cfg.sandbox_launcher is None


def test_template_requires_launcher() -> None:
    from ziro.sandbox.config import SandboxConfig

    with pytest.raises(ValueError):
        ShellConfig(enabled=True, mode="sandbox", sandbox=SandboxConfig(backend="template"))
    cfg = ShellConfig(enabled=True, mode="sandbox", sandbox_launcher=_LAUNCHER,
                      sandbox=SandboxConfig(backend="template"))
    assert cfg.sandbox.backend == "template"


def test_old_launcher_config_resolves_template() -> None:
    from ziro.sandbox.backends.srt import SrtBackend
    from ziro.sandbox.backends.template import TemplateBackend
    from ziro.sandbox.select import backend_kind, resolve_backend

    cfg = ShellConfig(enabled=True, mode="sandbox", sandbox_launcher=_LAUNCHER,
                      sandbox_image="ziro-pdf:latest")
    assert backend_kind(cfg) == "template"
    backend = resolve_backend(cfg)
    assert isinstance(backend, TemplateBackend)
    assert backend.name == "template"
    assert backend.image == "ziro-pdf:latest"

    # No launcher: the config means srt, never the host.
    srt_cfg = ShellConfig(enabled=True, mode="sandbox")
    assert backend_kind(srt_cfg) == "srt"
    assert isinstance(resolve_backend(srt_cfg), SrtBackend)


def test_relative_extra_write_root_rejected(tmp_path: Path) -> None:
    from ziro.sandbox.config import SandboxConfig

    with pytest.raises(ValueError):
        SandboxConfig(extra_write_roots=["relative/dir"])
    absolute = (tmp_path / "abs" / "dir").as_posix()
    assert SandboxConfig(extra_write_roots=[absolute]).extra_write_roots == [absolute]


# --- config doctor ------------------------------------------------------------


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str]) -> Path:
    root = tmp_path / "proj"
    for rel, body in files.items():
        p = root / ".ziro" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    monkeypatch.setenv("ZIRO_PROJECT", str(root))
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    return root


def _mine(root: Path) -> list:
    from ziro.config_doctor import run_doctor

    return [i for i in run_doctor().issues if Path(i.file).is_relative_to(root)]


def _by_path(issues: list) -> dict:
    return {i.path: i for i in issues}


def test_doctor_warns_template_with_sandbox_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.config_doctor import effects as E

    extra = (tmp_path / "x").as_posix()  # absolute on every OS
    sandbox = ("sandbox:\n  network: allowlist\n  allowed_domains: [pypi.org]\n"
               f"  deny_read: [/secrets]\n  deny_write: [/ws/x]\n  extra_write_roots: ['{extra}']\n")
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml":
        "shell:\n  sandbox_launcher: 'wsl -e bash -lc'\n" + sandbox})
    trust.record_trust(root)  # trusted, so the sandbox section survives the layer walk
    got = _by_path([i for i in _mine(root) if i.severity == "warning"])
    assert {k for k in got if k.startswith("sandbox.")} == {
        "sandbox.network", "sandbox.allowed_domains", "sandbox.deny_read",
        "sandbox.deny_write", "sandbox.extra_write_roots",
    }
    assert got["sandbox.network"].message == "sandbox: network has no effect with the template backend"
    assert got["sandbox.network"].effect == E.IGNORED

    # An explicit srt backend applies every key, so nothing is reported.
    root2 = _project(tmp_path / "two", monkeypatch, {"agents/b/settings.yaml":
        "sandbox:\n  backend: srt\n  network: allowlist\n  allowed_domains: [pypi.org]\n"})
    trust.record_trust(root2)
    assert not [i for i in _mine(root2) if i.path.startswith("sandbox.")]


@pytest.mark.parametrize("files,path", [
    ({"agents/a/settings.yaml": "shell:\n  enabled: true\n  mode: sandbox\n"
                                "sandbox:\n  backend: template\n"}, "sandbox"),
    ({"agents/a/shell_policy.yaml": "enabled: true\nmode: sandbox\n",
      "agents/a/sandbox_policy.yaml": "backend: template\n"}, ""),
])
def test_doctor_reports_template_without_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str], path: str
) -> None:
    """The launcher rule is cross-section, so only the effective-config load sees
    it. The doctor must report the failing config, not call it clean."""
    from ziro.config_doctor import effects as E

    root = _project(tmp_path, monkeypatch, files)
    trust.record_trust(root)
    (i,) = [i for i in _mine(root) if i.severity == "error"]
    assert (i.path, i.effect) == (path, E.FAILS)
    assert "sandbox.backend=template requires a sandbox_launcher" in i.message
    assert i.file.endswith("sandbox_policy.yaml" if path == "" else "settings.yaml")


def test_doctor_warns_template_split_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The template warning must also fire on the split-file route: the sandbox
    section lives in ``sandbox_policy.yaml``, the resolved backend in its sibling."""
    from ziro.config_doctor import effects as E

    root = _project(tmp_path, monkeypatch, {
        "agents/a/shell_policy.yaml": "sandbox_launcher: 'wsl -e bash -lc'\n",
        "agents/a/sandbox_policy.yaml": "network: allowlist\nallowed_domains: [pypi.org]\n",
    })
    trust.record_trust(root)
    got = _by_path([i for i in _mine(root) if i.severity == "warning"])
    assert {p: (i.message, i.effect) for p, i in got.items()} == {
        "network": ("sandbox: network has no effect with the template backend", E.IGNORED),
        "allowed_domains": ("sandbox: allowed_domains has no effect with the template backend",
                            E.IGNORED),
    }
    assert all(i.file.endswith("sandbox_policy.yaml") for i in got.values())

    # An explicit srt backend applies the keys, so the split route reports nothing.
    root2 = _project(tmp_path / "two", monkeypatch, {
        "agents/b/sandbox_policy.yaml": "backend: srt\nnetwork: allowlist\n",
    })
    trust.record_trust(root2)
    assert not [i for i in _mine(root2) if i.severity == "warning"]


def test_doctor_reports_layer_root_template_without_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A layer-root ``sandbox_policy.yaml`` applies to every agent (the loader
    reads each layer's root split files), so the doctor must report it too: it is
    nobody's agent folder, which used to make it invisible."""
    from ziro.config_doctor import effects as E

    root = _project(tmp_path, monkeypatch, {
        "sandbox_policy.yaml": "backend: template\n",
        "agents/a/settings.yaml": "shell:\n  enabled: true\n  mode: sandbox\n",
    })
    trust.record_trust(root)
    (i,) = [i for i in _mine(root) if i.severity == "error"]
    assert (i.path, i.effect) == ("", E.FAILS)
    assert i.file == str(root / ".ziro" / "sandbox_policy.yaml")
    assert "sandbox.backend=template requires a sandbox_launcher" in i.message

    # The same layer-root file with a launcher in the agent's shell config loads.
    root2 = _project(tmp_path / "two", monkeypatch, {
        "sandbox_policy.yaml": "backend: template\n",
        "agents/a/settings.yaml":
            "shell:\n  enabled: true\n  mode: sandbox\n  sandbox_launcher: 'wsl -e bash -lc'\n",
    })
    trust.record_trust(root2)
    assert not [i for i in _mine(root2) if i.severity == "error"]


def test_doctor_survives_a_broken_sibling_of_a_template_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A YAML syntax error in a sibling shell file must never escape the doctor:
    that file reports itself, and the cross-section check skips quietly."""
    root = _project(tmp_path, monkeypatch, {
        "agents/a/settings.yaml": "sandbox:\n  backend: template\n",
        "agents/a/shell_policy.yaml": "enabled: [unclosed\n",
    })
    trust.record_trust(root)
    (i,) = [i for i in _mine(root) if i.severity == "error"]
    assert i.file == str(root / ".ziro" / "agents" / "a" / "shell_policy.yaml")
    assert "YAML syntax error" in i.message


@pytest.mark.parametrize("rel,prefix", [
    ("agents/a/settings.yaml", "shell."),
    ("agents/a/shell_policy.yaml", ""),
])
def test_doctor_reports_untrusted_mode_host_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rel: str, prefix: str
) -> None:
    from ziro.config_doctor import effects as E

    lines = ["mode: host", "sandbox_launcher: 'env'", "sandbox_image: img", "workdir: /",
             "env_passthrough: [AWS_SECRET_ACCESS_KEY]"]
    body = "\n".join(lines) + "\n"
    if prefix:
        body = "shell:\n" + "".join(f"  {line}\n" for line in lines)
    root = _project(tmp_path, monkeypatch, {rel: body})
    got = {p.removeprefix(prefix): i.effect
           for p, i in _by_path([i for i in _mine(root) if i.severity == "warning"]).items()}
    assert got == dict.fromkeys(
        ("mode", "sandbox_launcher", "sandbox_image", "workdir", "env_passthrough"), E.UNTRUSTED
    )


@pytest.mark.parametrize("rel,body,path", [
    ("agents/a/settings.yaml", "sandbox:\n  network: on\n  extra_write_roots: ['/']\n", "sandbox"),
    ("agents/a/sandbox_policy.yaml", "network: on\nextra_write_roots: ['/']\n", ""),
])
def test_doctor_reports_untrusted_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rel: str, body: str, path: str
) -> None:
    from ziro.config_doctor import effects as E

    root = _project(tmp_path, monkeypatch, {rel: body})
    (i,) = [i for i in _mine(root) if i.severity == "warning"]
    assert i.effect == E.UNTRUSTED
    assert i.path == path


# --- the published schema -----------------------------------------------------


def test_shell_schema_has_no_sandbox_key() -> None:
    from ziro.schemas.build import build_schemas

    shell = build_schemas()["agent-settings"]["$defs"]["ShellConfig"]
    assert "sandbox" not in shell["properties"]
    assert "sandbox" in build_schemas()["agent-settings"]["properties"]


@pytest.mark.parametrize("group,key", [
    ("policies", "a/shell_policy.yaml"),
    ("shared_policies", "shell_policy.yaml"),
])
def test_doctor_reports_untrusted_flavour_shell_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, group: str, key: str
) -> None:
    from ziro.config_doctor import effects as E

    body = (f"name: f\n{group}:\n  {key}:\n    mode: host\n    workdir: /\n"
            "    sandbox_launcher: env\n    enabled: true\n")
    root = _project(tmp_path, monkeypatch, {"flavours/f/flavour.yaml": body})
    got = {i.path: i.effect for i in _mine(root) if i.severity == "warning" and group in i.path}
    assert got == {f"{group}.{key}.{k}": E.UNTRUSTED for k in ("enabled", "mode", "sandbox_launcher", "workdir")}


def test_flavour_schema_has_no_sandbox_overlay() -> None:
    from ziro.schemas.build import build_schemas

    flavour = build_schemas()["flavour"]["properties"]
    assert "sandbox_policy.yaml" not in flavour["shared_policies"]["properties"]
    assert not any("sandbox_policy" in p for p in flavour["policies"]["patternProperties"])


@pytest.mark.parametrize("raw,level", [
    (True, "on"), (False, "off"), ("on", "on"), ("off", "off"), ("allowlist", "allowlist"),
])
def test_network_level_accepts_yaml_booleans(raw: object, level: str) -> None:
    from ziro.sandbox.config import SandboxConfig, network_level

    assert network_level(raw) == (level if isinstance(raw, bool) else raw)
    assert SandboxConfig(network=raw).network == level  # type: ignore[arg-type]


def test_network_level_rejects_unknown() -> None:
    from pydantic import ValidationError

    from ziro.sandbox.config import SandboxConfig

    with pytest.raises(ValidationError):
        SandboxConfig(network="maybe")  # type: ignore[arg-type]
