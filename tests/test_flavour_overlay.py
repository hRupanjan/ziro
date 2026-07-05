"""Phase A / flavour-core — in-memory policy overlay onto member agents (Task A3).

Critical invariant: SCOPE-ONLY. An active flavour never writes a policy file —
the overlay only ever changes what a loader returns in-memory, never what is on
disk. Also: no active flavour == today's exact behaviour (overrides default to
``None``/``{}``).
"""
from __future__ import annotations

from pathlib import Path


def test_shell_overlay_applies_without_writing_files(tmp_path, monkeypatch):
    from ziro.core import flavour_runtime as fr
    from ziro.core.flavours import FlavourManifest
    from ziro.core.agent_profiles import get_agent_profile

    prof = get_agent_profile("researcher")  # ships a shell_policy.yaml
    shell_path = prof._resolve("shell_policy.yaml")
    before_bytes = Path(shell_path).read_bytes()
    before = prof.load_shell_config()
    m = FlavourManifest(name="f", description="", default_agent="researcher",
                        agents=("researcher",),
                        shared_policies={"shell_policy.yaml": {"enabled": False}})
    fr.set_active_flavour(m)
    try:
        after = prof.load_shell_config()
        assert after.enabled is False           # overlay applied in memory
        # SCOPE-ONLY: the on-disk file is untouched even while the flavour is active.
        assert Path(shell_path).read_bytes() == before_bytes
    finally:
        fr.set_active_flavour(None)
    assert prof.load_shell_config().enabled == before.enabled  # no file mutation
    assert Path(shell_path).read_bytes() == before_bytes


def test_research_flavour_keeps_docker_sandbox():
    """The `research` flavour's shared shell override is `mode: host`, applied to
    BOTH member agents. researcher_docker's whole point is `mode: sandbox`
    (--network none Docker isolation), so research.yaml MUST carry a per-agent
    `policies` override restoring it. Per-agent wins over shared, so:
      - researcher       → host    (shared override)
      - researcher_docker → sandbox (per-agent override beats the shared host)
    """
    from ziro.core import flavour_runtime as fr
    from ziro.core.agent_profiles import get_agent_profile, get_flavour

    fr.set_active_flavour(get_flavour("research"))
    try:
        assert get_agent_profile("researcher").load_shell_config().mode == "host"
        assert get_agent_profile("researcher_docker").load_shell_config().mode == "sandbox"
    finally:
        fr.set_active_flavour(None)


def test_no_flavour_is_identity(monkeypatch):
    from ziro.core import flavour_runtime as fr
    from ziro.core.flavours import FlavourManifest
    from ziro.core.agent_profiles import get_agent_profile

    prof = get_agent_profile("researcher")  # ships a shell_policy.yaml

    # Baseline: no active flavour → the loader is pure identity over the file.
    fr.set_active_flavour(None)
    baseline = prof.load_shell_config().model_dump()

    # A second load with no flavour is byte-for-byte the same config.
    assert prof.load_shell_config().model_dump() == baseline

    # And a flavour that targets a DIFFERENT (agent, file) — so its overrides for
    # this (agent, file) are empty — is also identical: the overlay is a true no-op
    # when it has nothing to say about this agent's file.
    m = FlavourManifest(name="f", description="", default_agent="default",
                        agents=("default",),
                        shared_policies={"voice_policy.yaml": {"enabled": True}},
                        policies={"someoneelse/shell_policy.yaml": {"mode": "sandbox"}})
    fr.set_active_flavour(m)
    try:
        assert prof.load_shell_config().model_dump() == baseline
    finally:
        fr.set_active_flavour(None)
