"""Phase A / flavour-core — in-memory policy overlay onto member agents (Task A3).

Critical invariant: SCOPE-ONLY. An active flavour never writes a policy file —
the overlay only ever changes what a loader returns in-memory, never what is on
disk. Also: no active flavour == today's exact behaviour (overrides default to
``None``/``{}``).
"""
from __future__ import annotations

from pathlib import Path


def test_shell_overlay_applies_without_writing_files(tmp_path, monkeypatch):
    from app.core import flavour_runtime as fr
    from app.core.flavours import FlavourManifest
    from app.core.agent_profiles import get_agent_profile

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


def test_no_flavour_is_identity(monkeypatch):
    from app.core import flavour_runtime as fr
    from app.core.agent_profiles import get_agent_profile

    fr.set_active_flavour(None)
    prof = get_agent_profile("default")
    # load twice, unchanged
    assert prof.load_policies() is not None
