"""BUILTIN_CAPABILITIES — the optional features as Capability descriptors (F21).

Default-off posture and function-local heavy imports are unchanged: this module
only adds a uniform front door over the SAME switches ``build_local_registry`` and
the guard nodes already read.

- shell / webfetch / fs_write: no extras (stdlib / base httpx). ``add`` = policy
  flip + live tool re-registration through the shared ``register_optional_tool``
  seam; ``remove`` = flip off + ``unregister_namespace``.
- voice-local: the ``voice-local`` extra + a Piper voice artifact. ``on_enable`` is
  policy-flip + registration only — voice rides the driver loop, and its backends
  lazy-load per turn (no device/model init at add time), so no backend is built here.
- guardrails-local: the ``guardrails-local`` extra + spaCy / Llama-Guard artifacts.
  The guards are graph-conditional (``load_policies`` reads ``enable_*_guard``), so
  the flip alone is enough — no ``on_enable`` re-register.
"""
from __future__ import annotations

from ziro.capabilities.context import CapabilityContext
from ziro.capabilities.models import Capability, ModelArtifact, PolicyPatch


# --- shell -----------------------------------------------------------------
def _enable_shell(ctx: CapabilityContext) -> None:
    if ctx.registry is None:  # headless / init: no live registry to register into
        return
    from ziro.tools.bootstrap import register_optional_tool

    register_optional_tool(ctx.registry, ctx.profile, "shell")


def _disable_shell(ctx: CapabilityContext) -> None:
    if ctx.registry is not None:
        ctx.registry.unregister_namespace("shell")


SHELL = Capability(
    id="shell",
    summary="Run real shell commands on the host or in a sandbox (F10). HITL-gated.",
    extras=(),
    probe_imports=(),
    policy_targets=(PolicyPatch("shell_policy.yaml", "enabled"),),
    _on_enable=_enable_shell,
    _on_disable=_disable_shell,
)


# --- webfetch --------------------------------------------------------------
def _enable_webfetch(ctx: CapabilityContext) -> None:
    if ctx.registry is None:
        return
    from ziro.tools.bootstrap import register_optional_tool

    register_optional_tool(ctx.registry, ctx.profile, "webfetch")


def _disable_webfetch(ctx: CapabilityContext) -> None:
    if ctx.registry is not None:
        ctx.registry.unregister_namespace("webfetch")


WEBFETCH = Capability(
    id="webfetch",
    summary="Fetch an http/https page, return cleaned text (F-webfetch). SSRF-guarded.",
    extras=(),
    probe_imports=("httpx",),
    policy_targets=(PolicyPatch("webfetch_policy.yaml", "enabled"),),
    _on_enable=_enable_webfetch,
    _on_disable=_disable_webfetch,
)


# --- fs_write (F27 mutating file tools) ------------------------------------
def _enable_fs_write(ctx: CapabilityContext) -> None:
    if ctx.registry is None:
        return
    from ziro.tools.bootstrap import register_optional_tool

    register_optional_tool(ctx.registry, ctx.profile, "fs_write")


def _disable_fs_write(ctx: CapabilityContext) -> None:
    if ctx.registry is not None:
        ctx.registry.unregister_namespace("fs_write")


FS_WRITE = Capability(
    id="fs_write",
    summary="Mutating file tools write_file / edit_file (F27). Path-confined.",
    extras=(),
    probe_imports=(),
    policy_targets=(PolicyPatch("fs_policy.yaml", "allow_write"),),
    _on_enable=_enable_fs_write,
    _on_disable=_disable_fs_write,
)


# --- voice-local -----------------------------------------------------------
VOICE_LOCAL = Capability(
    id="voice-local",
    summary="Local push-to-talk STT/TTS (faster-whisper + Piper) (F11).",
    extras=("voice-local",),
    probe_imports=("faster_whisper", "piper"),
    model_artifacts=(
        ModelArtifact(kind="piper", ref="en_US-amy-medium", dest="voices/en_US-amy-medium.onnx"),
    ),
    policy_targets=(PolicyPatch("voice_policy.yaml", "enabled"),),
    # Backends lazy-load per turn (no device/model init at add) → no restart, no on_enable.
    requires_restart=False,
)


# --- guardrails-local ------------------------------------------------------
GUARDRAILS_LOCAL = Capability(
    id="guardrails-local",
    summary="Local PII (Presidio/spaCy) + Llama-Guard guardrail backends.",
    extras=("guardrails-local",),
    probe_imports=("presidio_analyzer", "llama_cpp", "spacy"),
    model_artifacts=(
        ModelArtifact(kind="spacy", ref="en_core_web_lg", dest="_spacy_probe", probe_only=True),
        ModelArtifact(
            kind="hf",
            ref="QuantFactory/Llama-Guard-3-1B-GGUF",
            include="Llama-Guard-3-1B.Q4_K_M.gguf",
            dest="Llama-Guard-3-1B.Q4_K_M.gguf",
        ),
    ),
    # Guards are graph-conditional (load_policies reads enable_*_guard); the flip is
    # enough — the loaded backends initialize on the next turn. No hot re-register.
    policy_targets=(
        PolicyPatch("guardrails_policy.yaml", "enable_input_guard"),
        PolicyPatch("guardrails_policy.yaml", "enable_output_guard"),
    ),
)


BUILTIN_CAPABILITIES: tuple[Capability, ...] = (
    GUARDRAILS_LOCAL,
    VOICE_LOCAL,
    SHELL,
    WEBFETCH,
    FS_WRITE,
)
