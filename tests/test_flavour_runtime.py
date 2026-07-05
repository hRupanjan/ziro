"""Phase A / flavour-core — process-level active flavour + override resolution."""
from __future__ import annotations


def test_active_flavour_roundtrip_and_overrides():
    from ziro.core import flavour_runtime as fr
    from ziro.core.flavours import FlavourManifest
    m = FlavourManifest(name="f", description="", default_agent="default",
                        agents=("default",),
                        shared_policies={"shell_policy.yaml": {"enabled": True, "mode": "host"}},
                        policies={"default/shell_policy.yaml": {"mode": "sandbox"}})
    fr.set_active_flavour(m)
    try:
        assert fr.active_flavour().name == "f"
        # per-agent wins over shared on the clashing key
        assert fr.flavour_overrides("default", "shell_policy.yaml") == {"enabled": True, "mode": "sandbox"}
        assert fr.flavour_overrides("other", "shell_policy.yaml") == {"enabled": True, "mode": "host"}
        assert fr.flavour_overrides("default", "voice_policy.yaml") == {}
    finally:
        fr.set_active_flavour(None)
    assert fr.active_flavour() is None
    assert fr.flavour_overrides("default", "shell_policy.yaml") == {}
