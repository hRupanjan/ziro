"""Capability descriptors — the uniform shape over the optional features (F21).

A ``Capability`` unites a feature's pip extra, dependency probe, model artifacts,
and policy-flip target, plus three lifecycle hooks (detect / on_enable /
on_disable). The default ``detect()`` is pure path+import math (no heavy import),
so status reads are cheap and CI-safe. Capabilities with no extras (shell,
webfetch, fs_write) are always ``deps_present`` — their "add" is a policy flip +
tool re-registration only.
"""
from __future__ import annotations

import hashlib
import importlib.util
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Literal, Optional

if TYPE_CHECKING:
    from ziro.capabilities.context import CapabilityContext


class CapabilityInstallError(RuntimeError):
    """Raised when an in-process install fails. Never silently swallowed."""


@dataclass(frozen=True)
class ModelArtifact:
    kind: Literal["hf", "url", "spacy", "piper"]  # download mechanism selector
    ref: str                       # hf repo id, pinned URL, spaCy model, or piper voice id
    dest: str                      # relative to resolve_models_dir()
    sha256: Optional[str] = None   # verified when present; no user-supplied targets
    include: Optional[str] = None  # hf: --include glob (e.g. the single GGUF file)
    probe_only: bool = False       # spaCy: presence is really an import probe, not a file


@dataclass(frozen=True)
class PolicyPatch:
    policy_file: str               # e.g. "voice_policy.yaml", "guardrails_policy.yaml"
    key: str                       # dotted key, e.g. "enabled" or "enable_input_guard"
    on_value: object = True
    off_value: object = False
    # "agent"           → <layer>/agents/<agent_id>/<file>  (only the bound agent)
    # "project-default" → <layer>/<file>                    (project-wide default)
    scope: Literal["agent", "project-default"] = "agent"


@dataclass(frozen=True)
class CapabilityState:
    deps_present: bool
    models_present: bool
    enabled: bool                  # policy flag currently on
    requires_restart: bool = False

    @property
    def ready(self) -> bool:
        return self.deps_present and self.models_present and self.enabled


@dataclass(frozen=True)
class Capability:
    id: str                        # "voice-local" | "guardrails-local" | "shell" | "webfetch" | "fs_write"
    summary: str
    extras: tuple[str, ...] = ()           # pip extras → ziro[<extra>]; empty = no install
    probe_imports: tuple[str, ...] = ()    # modules whose importability = deps_present
    model_artifacts: tuple[ModelArtifact, ...] = ()
    policy_targets: tuple[PolicyPatch, ...] = ()
    requires_restart: bool = False
    _on_enable: Optional[Callable[["CapabilityContext"], None]] = field(default=None, repr=False)
    _on_disable: Optional[Callable[["CapabilityContext"], None]] = field(default=None, repr=False)

    def on_enable(self, ctx: "CapabilityContext") -> None:
        if self._on_enable is not None:
            self._on_enable(ctx)

    def on_disable(self, ctx: "CapabilityContext") -> None:
        if self._on_disable is not None:
            self._on_disable(ctx)

    def detect(self, ctx: "CapabilityContext") -> CapabilityState:
        """Pure probe: import-availability + artifact-presence + policy-flag read."""
        from ziro.capabilities.manager import read_policy_value  # local: avoid cycle

        deps = all(importlib.util.find_spec(m) is not None for m in self.probe_imports)
        models = all(
            _artifact_present(ctx.models_dir / a.dest, a.sha256)
            for a in self.model_artifacts
            if not a.probe_only
        )
        if self.policy_targets:
            enabled = all(
                read_policy_value(ctx, p) == p.on_value for p in self.policy_targets
            )
        else:
            enabled = False
        return CapabilityState(deps, models, enabled, self.requires_restart)


def _artifact_present(path: Path, sha256: Optional[str]) -> bool:
    if not path.exists():
        return False
    if sha256 is None:
        return True
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest() == sha256


@dataclass(frozen=True)
class InstallEnv:
    frozen: bool
    in_venv: bool
    pip_writable: bool
    network: bool
    installer: Optional[str] = None  # "pip" | "uv" | "pipx" | None (probe result)

    @property
    def can_pip(self) -> bool:
        return (
            (not self.frozen)
            and self.in_venv
            and self.pip_writable
            and self.network
            and self.installer is not None
        )


@dataclass(frozen=True)
class Step:
    kind: Literal["pip", "model", "policy", "hotload", "guided"]
    detail: str
    ok: bool = True

    @classmethod
    def guided(cls, command: str) -> "Step":
        return cls("guided", command, ok=True)

    @classmethod
    def hotload(cls) -> "Step":
        return cls("hotload", "re-registered live", ok=True)


@dataclass(frozen=True)
class AddResult:
    id: str
    state: CapabilityState
    steps: list[Step]
    env: InstallEnv

    @property
    def deps_pending(self) -> bool:
        return not self.state.deps_present


@dataclass(frozen=True)
class RemoveResult:
    id: str
    state: CapabilityState
    steps: list[Step]
