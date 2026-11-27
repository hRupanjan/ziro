"""Shared gate for the F53 escape suite: a real sandbox, or one clean skip.

Every test in this package drives the real ``run_shell`` tool against the real
``srt``. The suite is skipped as a whole when the machine cannot run ``srt``,
with the same one-line reason the doctor prints; ``ZIRO_REQUIRE_SANDBOX=1``
turns that skip into a failure, so the CI job cannot pass by skipping.

``SrtBackend.available()`` is the static check (the doctor and ``system_info``)
and cannot see a kernel that refuses unprivileged user namespaces: Ubuntu
24.04's ``kernel.apparmor_restrict_unprivileged_userns=1`` passes every static
check and then fails every command with ``apply-seccomp: write
/proc/self/setgroups ... Permission denied``. So the skip decision also runs
the real ``ready()`` probe once, against a minimal policy, and reports that
failure instead of letting every test fail.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path

import pytest

from ziro.sandbox.backends.srt import SrtBackend
from ziro.sandbox.models import Availability, SandboxPolicy


def _probe() -> Availability:
    """Static checks plus one live probe, in a throwaway user root."""
    with tempfile.TemporaryDirectory(prefix="ziro-sandbox-gate-") as tmp:
        base = Path(tmp)
        root = base / "workspace"
        root.mkdir()
        backend = SrtBackend(base / "user-root")
        static = backend.available()
        if not static.ok:
            return static
        return asyncio.run(
            backend.ready(
                SandboxPolicy(write_roots=(str(root),), network="off"),
                root=root,
                scratch=str(base / "scratch"),
                # srt is a node script: without a PATH its own probe exits 127
                # and the reason would name node instead of the real problem.
                env={"PATH": os.environ.get("PATH", "")},
            )
        )


@pytest.fixture(scope="session", autouse=True)
def sandbox_host() -> None:
    """Skip the package (or fail it, under ``ZIRO_REQUIRE_SANDBOX=1``)."""
    availability = _probe()
    if availability.ok:
        return
    reason = f"the sandbox escape suite needs a working srt: {availability.reason}"
    if os.environ.get("ZIRO_REQUIRE_SANDBOX") == "1":
        pytest.fail(reason)
    pytest.skip(reason)
