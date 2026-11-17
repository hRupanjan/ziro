"""The ``template`` backend: today's ``sandbox_launcher`` template, unchanged.

The launcher string alone defines the boundary (docker, podman, WSL, nsjail,
...). It is formatted with ``{workdir}``, ``{cwd}``, ``{image}`` and
``{scratch}`` and prepended to ``bash -lc <command>``, exactly as
``_spawn_shell`` did before F53. ``policy`` is ignored: the template decides.
"""

from __future__ import annotations

import os
import shlex
from pathlib import Path

from ziro.sandbox.models import Availability, SandboxPolicy, Wrapped


class TemplateBackend:
    name = "template"
    applies_policy = False  # the launcher alone defines the boundary

    def __init__(self, launcher: str, image: str | None) -> None:
        self.launcher = launcher
        self.image = image or ""

    def available(self) -> Availability:
        return Availability(True, "", ("launcher-defined",))

    async def ready(
        self, policy: SandboxPolicy, *, root: Path, scratch: str, env: dict[str, str]
    ) -> Availability:
        return Availability(True, "", ("launcher-defined",))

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
        # posix=(os.name != "nt") so a Windows launcher / interpolated workdir
        # with backslashes isn't mangled by POSIX escape handling.
        launcher = shlex.split(
            self.launcher.format(
                workdir=root,
                cwd=cwd,
                image=self.image,
                scratch=scratch,
            ),
            posix=(os.name != "nt"),
        )
        return Wrapped([*launcher, *argv], env)
