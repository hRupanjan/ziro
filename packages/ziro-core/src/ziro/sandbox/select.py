"""Choosing the sandbox backend: the one place that decides.

``_spawn_shell`` asks here and does not branch on a backend name, so a later
backend kind (``srt``, or a remote one) is added in this module alone.
"""

from __future__ import annotations

from ziro.sandbox.backends.template import TemplateBackend
from ziro.sandbox.models import SandboxBackend, SandboxUnavailable
from ziro.tools.shell_models import ShellConfig


def resolve_backend(shell_cfg: ShellConfig) -> SandboxBackend:
    """The backend ``shell_cfg`` asks for.

    Today ``mode: sandbox`` always means the launcher template. A sandbox config
    without a launcher is refused: it never runs on the host.
    """
    launcher = shell_cfg.sandbox_launcher
    if not launcher:
        raise SandboxUnavailable("no sandbox launcher is configured")
    return TemplateBackend(launcher, shell_cfg.sandbox_image)
