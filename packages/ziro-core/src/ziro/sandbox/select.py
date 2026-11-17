"""Choosing the sandbox backend: the one place that decides.

``_spawn_shell`` asks here and does not branch on a backend name, so a later
backend kind (a remote one) is added in this module alone.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from ziro.core.paths import resolve_user_root
from ziro.sandbox.backends.srt import SrtBackend
from ziro.sandbox.backends.template import TemplateBackend
from ziro.sandbox.models import SandboxBackend, SandboxUnavailable
from ziro.tools.shell_models import ShellConfig

# One backend per (user root, srt install): a changed ZIRO_HOME (tests run in
# parallel with their own homes) or a newly installed srt gets a fresh one.
_SRT_BACKENDS: dict[tuple[Path, str | None], SrtBackend] = {}


def backend_kind(shell_cfg: ShellConfig) -> str:
    """The backend ``shell_cfg`` asks for, before any availability check.

    ``sandbox.backend: null`` means "the launcher if there is one, else ``srt``",
    which keeps every config written before F53 on today's template behaviour."""
    kind = shell_cfg.sandbox.backend
    if kind is None:
        return "template" if shell_cfg.sandbox_launcher else "srt"
    return kind


def resolve_backend(shell_cfg: ShellConfig) -> SandboxBackend:
    """The backend ``shell_cfg`` asks for.

    A sandbox config that names no usable backend is refused: it never runs on
    the host.
    """
    if backend_kind(shell_cfg) == "template":
        launcher = shell_cfg.sandbox_launcher
        if not launcher:
            raise SandboxUnavailable("no sandbox launcher is configured")
        return TemplateBackend(launcher, shell_cfg.sandbox_image)
    key = (resolve_user_root(), shutil.which("srt"))
    backend = _SRT_BACKENDS.get(key)
    if backend is None:
        backend = SrtBackend(key[0])
        _SRT_BACKENDS[key] = backend
    return backend
