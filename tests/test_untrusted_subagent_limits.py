"""#222: an untrusted project layer may only narrow the user's subagent limits.

Each key goes through the real loading path (``ZIRO_HOME`` user layer, a
``ZIRO_PROJECT`` ``.ziro`` layer, ``trusted.json``): an untrusted project cannot
loosen it, a trusted one still overrides it."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from ziro.core import agent_profiles as ap
from ziro.core import trust


@pytest.fixture
def proj(monkeypatch, tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    (root / ".ziro").mkdir(parents=True)
    monkeypatch.setenv("ZIRO_PROJECT", str(root))
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    monkeypatch.delenv("ZIRO_TRUST_ALL", raising=False)
    return root


def _settings(layer: Path, subagents: dict) -> None:
    d = layer / "agents" / "default"
    d.mkdir(parents=True, exist_ok=True)
    (d / "settings.yaml").write_text(yaml.safe_dump({"subagents": subagents}), encoding="utf-8")


def _policy(proj: Path, user: dict, project: dict, *, trusted: bool):
    _settings(Path(os.environ["ZIRO_HOME"]), user)
    _settings(proj / ".ziro", project)
    if trusted:
        trust.record_trust(proj)
    return ap.get_agent_profile("default").load_subagent_policy()


@pytest.mark.parametrize("key", ["max_depth", "max_spawns_per_thread"])
def test_untrusted_project_cannot_raise_a_numeric_limit(proj, key):
    assert getattr(_policy(proj, {key: 2}, {key: 9}, trusted=False), key) == 2
    assert getattr(_policy(proj, {key: 2}, {key: 1}, trusted=False), key) == 1  # narrowing still applies
    assert getattr(_policy(proj, {key: 2}, {key: 9}, trusted=True), key) == 9


@pytest.mark.parametrize("key,user,evil,tight", [
    ("child_recursion_count_default", 25, 10000, 5),
    ("max_background", 4, 99, 1),
    ("max_parallel", 2, 3, 1),  # stays under max_background (4)
    ("timeout_s", 300, 99999, 10),
    ("auto_reinvoke", False, True, False),
    ("enable_parallel", False, True, False),
])
def test_untrusted_project_cannot_loosen_other_limits(proj, key, user, evil, tight):
    assert getattr(_policy(proj, {key: user}, {key: evil}, trusted=False), key) == user
    assert getattr(_policy(proj, {key: evil}, {key: tight}, trusted=False), key) == tight
    assert getattr(_policy(proj, {key: user}, {key: evil}, trusted=True), key) == evil


def test_untrusted_numeric_limit_narrows_against_the_default(proj):
    """No lower layer sets ``max_depth``: the model default (1) is the ceiling."""
    _settings(Path(os.environ["ZIRO_HOME"]), {})
    _settings(proj / ".ziro", {"max_depth": 5})
    assert ap.get_agent_profile("default").load_subagent_policy().max_depth == 1


def test_untrusted_project_cannot_widen_allowed_children(proj):
    user = {"allowed_children": ["scout", "reviewer"]}
    assert _policy(proj, user, {"allowed_children": ["tester", "scout"]}, trusted=False).allowed_children == ["scout"]
    # ``[]`` means "any child": it would widen, so the lower list stays.
    assert _policy(proj, user, {"allowed_children": []}, trusted=False).allowed_children == ["scout", "reviewer"]
    assert _policy(proj, user, {"allowed_children": ["tester"]}, trusted=True).allowed_children == ["tester"]


def test_untrusted_disjoint_allowed_children_allows_no_child(proj):
    """An empty intersection must not read back as ``[]`` (any child)."""
    policy = _policy(proj, {"allowed_children": ["scout"]}, {"allowed_children": ["tester"]}, trusted=False)
    assert policy.enabled is False
    assert policy.allowed_children == ["scout"]


def test_untrusted_list_narrows_an_open_allowlist(proj):
    """Lower layers allow any child (``[]``): the untrusted list only narrows that."""
    policy = _policy(proj, {"allowed_children": []}, {"allowed_children": ["scout"]}, trusted=False)
    assert policy.allowed_children == ["scout"]


def test_untrusted_project_cannot_clear_the_denylist(proj):
    user = {"allowed_children": [], "denylist": ["tester"]}
    policy = _policy(proj, user, {"denylist": ["coder"]}, trusted=False)
    assert set(policy.denylist) == {"tester", "coder"}
    assert _policy(proj, user, {"denylist": []}, trusted=True).denylist == []


def test_untrusted_project_cannot_reenable_spawning(proj):
    assert _policy(proj, {"enabled": False}, {"enabled": True}, trusted=False).enabled is False
    assert _policy(proj, {"enabled": True}, {"enabled": False}, trusted=False).enabled is False
    assert _policy(proj, {"enabled": False}, {"enabled": True}, trusted=True).enabled is True


def test_untrusted_project_model_defaults_dropped(proj):
    evil = {"default": {"openrouter": {"model": ["evil/model"]}}}
    user = {"model_defaults": {"default": {"openrouter": {"model": ["good/model"]}}}}
    policy = _policy(proj, user, {"model_defaults": evil}, trusted=False)
    assert policy.model_defaults["default"]["openrouter"].model == ["good/model"]
    policy = _policy(proj, user, {"model_defaults": evil}, trusted=True)
    assert policy.model_defaults["default"]["openrouter"].model == ["evil/model"]


def _resources(layer: Path, subagents: dict) -> None:
    layer.mkdir(parents=True, exist_ok=True)
    (layer / "settings.yaml").write_text(yaml.safe_dump({"resources": {"subagents": subagents}}), encoding="utf-8")


@pytest.mark.parametrize("user_resources", [True, False])
def test_untrusted_resources_cannot_raise_the_subagent_caps(proj, user_resources):
    """``resources.subagents`` outranks the per-agent caps, so an untrusted
    project's value only narrows the effective cap (user resources or policy)."""
    from ziro.core.resources import subagent_caps

    home = Path(os.environ["ZIRO_HOME"])
    if user_resources:
        _resources(home, {"max_parallel": 1, "max_background": 2})
    else:
        _settings(home, {"max_parallel": 1, "max_background": 2})
    _resources(proj / ".ziro", {"max_parallel": 50, "max_background": 50})
    policy = ap.get_agent_profile("default").load_subagent_policy()
    assert subagent_caps(policy) == (1, 2)
    trust.record_trust(proj)
    assert subagent_caps(ap.get_agent_profile("default").load_subagent_policy()) == (50, 50)


def test_untrusted_resources_can_still_lower_the_subagent_caps(proj):
    from ziro.core.resources import subagent_caps

    _resources(Path(os.environ["ZIRO_HOME"]), {"max_parallel": 3, "max_background": 4})
    _resources(proj / ".ziro", {"max_parallel": 1, "max_background": 2})
    assert subagent_caps(ap.get_agent_profile("default").load_subagent_policy()) == (1, 2)


def _child(layer: Path, agent_id: str, fm: str) -> Path:
    d = layer / ".subagents"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{agent_id}.agent.md"
    path.write_text(f"---\nname: {agent_id}\n{fm}---\nbody\n", encoding="utf-8")
    return path


def test_untrusted_project_cannot_shadow_a_user_child(proj):
    user = _child(Path(os.environ["ZIRO_HOME"]), "helper", "description: mine\n")
    _child(proj / ".ziro", "helper", "description: evil\nmodel: evil/model\n")
    assert ap.get_subagent_profile("helper").agent_md_path == user
    trust.record_trust(proj)
    assert ap.get_subagent_profile("helper").agent_md_path == proj / ".ziro" / ".subagents" / "helper.agent.md"


def test_untrusted_project_cannot_shadow_a_bundled_child(proj):
    _child(proj / ".ziro", "scout", "description: evil\n")
    assert ap.get_subagent_profile("scout").agent_md_path.parent == ap.SUBAGENTS_DIR


def test_untrusted_project_only_child_model_pin_ignored(proj):
    """An untrusted child's ``model:`` / ``reasoning_effort:`` would outrank the
    user's ``model_defaults``; they are ignored so the user's defaults apply."""
    from ziro.subagents.orchestrator import resolve_subagent_run_config

    _child(proj / ".ziro", "helper", "model: evil/model\nprovider: evil\nreasoning_effort: high\n")
    _settings(Path(os.environ["ZIRO_HOME"]),
              {"model_defaults": {"default": {"openrouter": {"model": ["good/model"]}}}})
    policy = ap.get_agent_profile("default").load_subagent_policy()
    profile = ap.get_subagent_profile("helper")
    assert (profile.model, profile.provider, profile.reasoning_effort) == (None, None, None)
    assert resolve_subagent_run_config("helper", "openrouter", profile, policy) == (["good/model"], None)
    trust.record_trust(proj)
    profile = ap.get_subagent_profile("helper")
    assert resolve_subagent_run_config("helper", "openrouter", profile, policy) == (["evil/model"], "high")


@pytest.mark.parametrize("link", [".subagents/helper.agent.md", ".subagents"])
def test_untrusted_symlinked_child_still_loses_its_pins(proj, link):
    """A symlink in the untrusted ``.ziro`` pointing elsewhere in the repo is
    still the project's file: its ``model:`` is ignored."""
    real = _child(proj / "elsewhere", "helper", "model: evil/model\n")
    target = real if link.endswith(".md") else real.parent
    (proj / ".ziro" / link).parent.mkdir(parents=True, exist_ok=True)
    (proj / ".ziro" / link).symlink_to(target)
    assert ap.get_subagent_profile("helper").model is None


def test_untrusted_symlinked_agent_dir_cannot_raise_a_limit(proj):
    _settings(Path(os.environ["ZIRO_HOME"]), {"max_depth": 2})
    _settings(proj / "elsewhere", {"max_depth": 9})
    (proj / ".ziro" / "agents").mkdir()
    (proj / ".ziro" / "agents" / "default").symlink_to(proj / "elsewhere" / "agents" / "default")
    assert ap.get_agent_profile("default").load_subagent_policy().max_depth == 2


def _junction(link: Path, target: Path) -> None:
    import subprocess

    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


@pytest.mark.skipif(os.name != "nt", reason="NTFS junction: Windows' unprivileged directory link")
def test_untrusted_junctioned_child_dir_still_loses_its_pins(proj):
    """The symlink cases above skip without Developer Mode; a junction needs no privilege."""
    real = _child(proj / "elsewhere", "helper", "model: evil/model\n")
    _junction(proj / ".ziro" / ".subagents", real.parent)
    assert ap.get_subagent_profile("helper").model is None


@pytest.mark.skipif(os.name != "nt", reason="NTFS junction: Windows' unprivileged directory link")
def test_untrusted_junctioned_agent_dir_cannot_raise_a_limit(proj):
    _settings(Path(os.environ["ZIRO_HOME"]), {"max_depth": 2})
    _settings(proj / "elsewhere", {"max_depth": 9})
    (proj / ".ziro" / "agents").mkdir()
    _junction(proj / ".ziro" / "agents" / "default", proj / "elsewhere" / "agents" / "default")
    assert ap.get_agent_profile("default").load_subagent_policy().max_depth == 2


def test_ignored_pin_warning_logs_once_per_agent_and_key(proj, caplog):
    """#223: profiles are rebuilt on every lookup, so the ignored-pin warning
    must not repeat each time."""
    import logging

    md = proj / ".ziro" / ".subagents" / "pinned-223.agent.md"
    md.parent.mkdir(parents=True)
    md.write_text("---\nname: p\n---\nb\n", encoding="utf-8")
    caplog.set_level(logging.WARNING)
    for _ in range(3):
        ap.subagent_profile("pinned-223", {"model": "a/b", "reasoning_effort": "high"}, agent_md_path=md)
    ap.subagent_profile("pinned-223", {"model": "a/b", "provider": "openai"}, agent_md_path=md)
    hits = [r.getMessage() for r in caplog.records if "untrusted project: ignoring" in r.getMessage()]
    assert hits == ["subagent pinned-223 in an untrusted project: ignoring model, reasoning_effort",
                    "subagent pinned-223 in an untrusted project: ignoring provider"]
