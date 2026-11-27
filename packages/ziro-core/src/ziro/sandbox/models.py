"""Value types and the backend protocol of the F53 sandbox.

``SandboxPolicy`` is the boundary the shell asks a backend to enforce for one
command. ``Wrapped`` is what a backend hands back to the spawn seam: the argv to
exec and the environment for the child. ``Availability`` is a backend's answer
to "can you run", used by ``ready`` (before a command, fail closed) and by the
static ``available`` (the doctor and ``system_info``, no side effects).
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal, NamedTuple, Protocol

from pydantic import BaseModel, ConfigDict


class SandboxPolicy(BaseModel):
    """What one command is allowed to touch, and whether it has a network."""

    model_config = ConfigDict(frozen=True)

    write_roots: tuple[str, ...] = ()  # absolute; workspace root and scratch
    deny_write: tuple[str, ...] = ()  # inside the write roots
    deny_read: tuple[str, ...] = ()
    network: Literal["off", "allowlist", "on"] = "off"
    allowed_domains: tuple[str, ...] = ()


class Availability(NamedTuple):
    ok: bool
    reason: str  # why not, in one line
    gaps: tuple[str, ...]  # what this backend does not cover


class Wrapped(NamedTuple):
    argv: list[str]
    env: dict[str, str]


class SandboxUnavailable(RuntimeError):
    """The backend cannot run the command. ``str()`` is the one-line reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def unavailable_message(reason: str) -> str:
    """The exact fail-closed text a sandboxed command returns (spec 4.4).

    One place for the wording: ``run_shell`` and the plugin monitors both use it,
    and neither ever runs the command.
    """
    return f"Error: sandbox unavailable ({reason}). The command was not run."


class SandboxBackend(Protocol):
    name: str
    # Whether ``policy`` bounds the command. The ``template`` backend applies
    # none: its launcher string alone defines the boundary (and it keeps the raw
    # ``{scratch}``, exactly as before F53).
    applies_policy: bool

    def available(self) -> Availability:
        """Static check: no probe, no side effect (the doctor and ``system_info``)."""
        ...

    async def ready(
        self, policy: SandboxPolicy, *, root: Path, scratch: str, env: dict[str, str]
    ) -> Availability:
        """Can this policy run right now? Called before every sandboxed spawn."""
        ...

    def wrap(
        self,
        argv: list[str],
        policy: SandboxPolicy,
        *,
        root: Path,
        cwd: str | None,
        scratch: str,
        env: dict[str, str],
    ) -> Wrapped:
        """The argv and env to spawn for ``argv`` under ``policy``."""
        ...
