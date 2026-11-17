"""Choosing the sandbox backend: the one place that decides.

``_spawn_shell`` asks here and does not branch on a backend name, so a later
backend kind (``srt``, or a remote one) is added in this module alone.
"""

from __future__ import annotations

from ziro.sandbox.backends.template import TemplateBackend
from ziro.sandbox.models import SandboxBackend, SandboxUnavailable
from ziro.tools.shell_models import ShellConfig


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
    # Task 3 builds the srt backend; no released config reaches this branch.
    raise SandboxUnavailable("srt backend not built")
