"""Shared srt-backend fakes for the F53 sandbox unit tests."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ziro.sandbox.backends import srt as S


class _Toolchain:
    """Fake ``shutil.which``, version commands and the probe for one test."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        platform: str = "linux",
        srt: str | None = "/opt/srt/bin/srt",
        node: str | None = "/opt/node/bin/node",
        srt_version: str = "0.0.83",
        node_version: str = "v24.21.0",
        system_tools: tuple[str, ...] = ("bwrap", "socat", "rg"),
        probe_rc: int = 0,
        probe_stderr: str = "",
    ) -> None:
        self.paths: dict[str, str | None] = {"srt": srt, "node": node}
        self.paths.update({name: f"/usr/bin/{name}" for name in system_tools})
        self.srt_version = srt_version
        self.node_version = node_version
        self.probe_rc = probe_rc
        self.probe_stderr = probe_stderr
        self.calls: list[tuple[list[str], dict[str, object]]] = []
        self.platform = platform
        monkeypatch.setattr(S, "_platform", lambda: self.platform)
        monkeypatch.setattr(S.shutil, "which", self._which)
        monkeypatch.setattr(S.subprocess, "run", self._run)
        monkeypatch.setattr(
            S, "_run_probe", lambda argv, **kwargs: self._run(argv, **kwargs)
        )

    def _which(self, name: str) -> str | None:
        return self.paths.get(name)

    def _run(self, argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), kwargs))
        if argv[1] == "--version":
            version = self.srt_version if Path(argv[0]).name == "srt" else self.node_version
            return subprocess.CompletedProcess(argv, 0, stdout=f"{version}\n", stderr="")
        return subprocess.CompletedProcess(argv, self.probe_rc, stdout="", stderr=self.probe_stderr)

    @property
    def probes(self) -> list[tuple[list[str], dict[str, object]]]:
        return [call for call in self.calls if len(call[0]) > 1 and call[0][1] == "--settings"]

    @property
    def version_calls(self) -> list[tuple[list[str], dict[str, object]]]:
        return [call for call in self.calls if len(call[0]) > 1 and call[0][1] == "--version"]
