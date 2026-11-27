"""The ``sandbox:`` settings section (F53): what the OS sandbox enforces.

The section is the ONLY source of sandbox settings. It is read like every other
section (``AgentProfile._section``, layered deep merge) and attached to the
``ShellConfig`` the shell spawns from; ``shell.mode: sandbox`` alone says WHO
wraps the command (``select.resolve_backend``), never what the boundary is.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, Field, field_validator


def network_level(value: object) -> object:
    """An unquoted ``off``/``on`` is a YAML 1.1 boolean, not the level it names."""
    if value is True:
        return "on"
    if value is False:
        return "off"
    return value


NetworkLevel = Annotated[Literal["off", "allowlist", "on"], BeforeValidator(network_level)]


class SandboxConfig(BaseModel):
    """One agent's sandbox policy settings."""

    backend: Literal["srt", "template"] | None = Field(
        default=None,
        description="srt or template. null: template when shell.sandbox_launcher is set, else srt.",
    )
    network: NetworkLevel = Field(
        default="off", description="off, allowlist (allowed_domains only) or on. srt refuses on."
    )
    allowed_domains: list[str] = Field(
        default_factory=list,
        description="Hosts reachable with network: allowlist, e.g. pypi.org, registry.npmjs.org.",
    )
    deny_read: list[str] = Field(
        default_factory=list,
        description=(
            "Absolute, workspace-relative or ~ paths and globs, added to the built-ins. "
            "A relative entry is resolved against the workspace before it reaches srt."
        ),
    )
    deny_write: list[str] = Field(
        default_factory=list,
        description=(
            "Absolute or workspace-relative paths, added to the built-ins. A glob is "
            "rendered as a pattern, which only macOS enforces: Linux drops glob write "
            "patterns."
        ),
    )
    extra_write_roots: list[str] = Field(
        default_factory=list, description="Absolute paths outside the workspace and scratch."
    )

    @field_validator("extra_write_roots")
    @classmethod
    def _absolute_roots(cls, roots: list[str]) -> list[str]:
        """A relative write root would resolve against whatever cwd the command
        happens to have, so it is refused instead of guessed."""
        relative = [root for root in roots if not Path(root).is_absolute()]
        if relative:
            raise ValueError(f"extra_write_roots must be absolute paths: {', '.join(relative)}")
        return roots
