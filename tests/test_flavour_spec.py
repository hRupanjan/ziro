"""flavour.yaml loader: same values as the dict reader; overlays stay raw and partial."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest
import yaml

from ziro.core.flavours import load_flavour
from ziro.core.paths import BUNDLED_FLAVOURS_DIR

BUNDLED = sorted(BUNDLED_FLAVOURS_DIR.glob("*/flavour.yaml"))


def _old(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {
        "name": str(data.get("name") or path.parent.name),
        "description": str(data.get("description", "")),
        "default_agent": str(data.get("default_agent") or "default"),
        "agents": tuple(data.get("agents", []) or ()),
        "capabilities": tuple(data.get("capabilities", []) or ()),
        "policies": dict(data.get("policies", {}) or {}),
        "shared_policies": dict(data.get("shared_policies", {}) or {}),
        "model": data.get("model") or None,
        "provider": data.get("provider") or None,
        "reasoning_effort": data.get("reasoning_effort") or None,
    }


def _new(path: Path) -> dict:
    m = load_flavour(path)
    return {k: getattr(m, k) for k in _old(path)}


@pytest.mark.parametrize("path", BUNDLED, ids=lambda p: p.parent.name)
def test_bundled_characterization(path: Path) -> None:
    assert _new(path) == _old(path)


ODD = [
    "name: x\n",
    "default_agent:\nagents: [a, b]\ncapabilities: [shell]\n",
    "model: m\nprovider: openrouter\nreasoning_effort: low\n",
    "policies:\n  guardrails_policy.yaml: {enable_input_guard: false}\n",  # bare filename
    "shared_policies:\n  shell_policy.yaml: {enabled: true, mode: host, unknown: 1}\n",
]


@pytest.mark.parametrize("body", ODD)
def test_odd_but_valid(tmp_path: Path, body: str) -> None:
    d = tmp_path / "f"
    d.mkdir()
    (d / "flavour.yaml").write_text(body, encoding="utf-8")
    assert _new(d / "flavour.yaml") == _old(d / "flavour.yaml")


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ziro.config"]


def _write(tmp_path: Path, body: str) -> Path:
    d = tmp_path / "f"
    d.mkdir(exist_ok=True)
    p = d / "flavour.yaml"
    p.write_text(body, encoding="utf-8")
    return p


def test_coercions(tmp_path: Path) -> None:
    m = load_flavour(_write(tmp_path, "description:\nagents: default\ncapabilities: [shell, 7]\n"))
    assert (m.description, m.agents, m.capabilities) == ("", ("default",), ("shell", "7"))


def test_malformed_still_degrades(tmp_path: Path) -> None:
    for body in (": : not yaml : :\n", "- a\n", "policies: [x]\nshared_policies: 3\n"):
        m = load_flavour(_write(tmp_path, body))
        assert (m.name, m.default_agent, m.policies, m.shared_policies) == ("f", "default", {}, {})


def test_bad_overlay_entries_dropped(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    body = (
        "shared_policies:\n  shel_policy.yaml: {enabled: true}\n  shell_policy.yaml: true\n"
        "  voice_policy.yaml: {enabled: false}\n"
        "policies:\n  coder/webfetch_polcy.yaml: {enabled: false}\n  coder/webfetch_policy.yaml: {enabled: false}\n"
    )
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = load_flavour(_write(tmp_path, body))
    assert m.shared_policies == {"voice_policy.yaml": {"enabled": False}}
    assert m.policies == {"coder/webfetch_policy.yaml": {"enabled": False}}
    assert len(_messages(caplog)) == 3


def test_overlay_stays_partial() -> None:
    from ziro.core import flavour_runtime as fr
    from ziro.core.flavours import FlavourManifest

    fr.set_active_flavour(
        FlavourManifest(name="f", description="", default_agent="d",
                        shared_policies={"shell_policy.yaml": {"enabled": True}})
    )
    try:
        assert fr.flavour_overrides("d", "shell_policy.yaml") == {"enabled": True}
    finally:
        fr.set_active_flavour(None)


def test_invalid_overlay_value_pruned(caplog: pytest.LogCaptureFixture) -> None:
    from ziro.core import flavour_runtime as fr
    from ziro.core.flavours import FlavourManifest

    fr.set_active_flavour(
        FlavourManifest(
            name="f", description="", default_agent="d",
            shared_policies={"shell_policy.yaml": {"enabled": True, "timeout_s": "soon"}},
            policies={"d/shell_policy.yaml": {"mode": "host"}},
        )
    )
    try:
        with caplog.at_level(logging.WARNING, logger="ziro.config"):
            out = fr.flavour_overrides("d", "shell_policy.yaml")
        assert out == {"enabled": True, "mode": "host"}
        assert len(_messages(caplog)) == 1
    finally:
        fr.set_active_flavour(None)


def test_prune_overlay_for_writes() -> None:
    from ziro.core.flavours import prune_overlay

    assert prune_overlay("shell_policy.yaml", {"timeout_s": "soon", "enabled": True}, source="s") == {"enabled": True}
    assert prune_overlay("shel_policy.yaml", {"enabled": True}, source="s") == {}
    assert prune_overlay("shell_policy.yaml", True, source="s") == {}


def test_flavour_loading_stays_light() -> None:
    import subprocess
    import sys

    code = (
        "import sys\n"
        "from ziro.core.agent_profiles import all_flavours\n"
        "all_flavours()\n"
        "heavy = [m for m in ('ziro.core.config', 'ziro.schemas.settings', 'ziro.compaction', "
        "'ziro.tools.shell_models', 'langgraph') if m in sys.modules]\n"
        "print(heavy)\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert out.stdout.strip() == "[]", out.stdout + out.stderr


def test_guardrails_backend_without_type_kept() -> None:
    from ziro.core.flavours import prune_overlay

    patch = {
        "backends": {"g": {"model": "gpt-4o-mini"}},
        "input_rules": [{"name": "r", "description": "d", "refusal_message": "no", "backend": "g"}],
    }
    out = prune_overlay("guardrails_policy.yaml", patch, source="s")
    assert out["backends"] == {"g": {"model": "gpt-4o-mini"}}  # still raw: no type written in
    assert out["input_rules"] == patch["input_rules"]


@pytest.mark.parametrize(
    ("filename", "patch", "expected"),
    [
        ("permissions.yaml", {"deny": [5], "default_action": "ask"}, {"default_action": "ask"}),
        ("guardrails_policy.yaml", {"input_rules": [{"name": "bad"}]}, {}),
    ],
)
def test_emptied_container_drops_key(filename: str, patch: dict, expected: dict) -> None:
    # An emptied list would replace the agent's own (a dropped deny would open it up).
    from ziro.core.flavours import prune_overlay

    assert prune_overlay(filename, patch, source="s") == expected


def test_deep_overlay_key_warned(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = load_flavour(_write(tmp_path, "policies:\n  a/b/shell_policy.yaml: {enabled: true}\n"))
    assert m.policies == {}
    assert len(_messages(caplog)) == 1
