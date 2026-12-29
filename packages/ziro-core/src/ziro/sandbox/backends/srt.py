"""The ``srt`` backend: Anthropic's sandbox-runtime for Linux and macOS.

``available()`` is the static check (the doctor and ``system_info``): no probe,
no side effect. ``ready()`` runs before a command and adds what only a live run
can tell you: a policy-specific settings file is accepted by ``srt``, and the
kernel really lets it start a sandbox. A success is cached by the settings
file's content hash; a failure is not, so every later command retries and
refuses again (installing ``srt`` mid-session works without a restart).
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path

from ziro.core.proctree import spawning, track, untrack
from ziro.sandbox.models import (
    Availability,
    SandboxPolicy,
    SandboxUnavailable,
    Wrapped,
)
from ziro.sandbox.policy import _within, render_srt_settings, write_settings

# Tested minimums (spec 4.3). A newer version passes; the doctor warns.
SRT_MIN_VERSION = (0, 0, 83)
NODE_MIN_VERSION = (22, 12, 0)
TESTED_SRT = "0.0.83"
SRT_INSTALL = f"npm install -g @anthropic-ai/sandbox-runtime@{TESTED_SRT}"

VERSION_TIMEOUT_S = 5
PROBE_TIMEOUT_S = 15

# Spec 4.4, verbatim: what an srt boundary does not cover.
SRT_GAPS = (
    "reads outside the deny list are allowed",
    "MCP servers, hooks and LSP servers run on the host",
    "traffic to an allowed domain is not inspected",
    "tools that ignore HTTP(S)_PROXY, and all UDP, have no network",
    "nested sandboxes (rootless podman, Chromium) fail",
)

_LINUX_TOOLS = (("bwrap", "bubblewrap"), ("socat", "socat"), ("rg", "ripgrep"))


def _platform() -> str:
    """The platform to check (a function so tests can fake it)."""
    return sys.platform


def parse_version(text: str) -> tuple[int, int, int] | None:
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text)
    if match is None:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))


def _tmpdir_prefix(scratch: str) -> list[str]:
    """``env TMPDIR=<scratch>/tmp`` for the command INSIDE the sandbox, or ``[]``.

    The directory is created first (0o700, under the scratch write root) so a
    tool that needs a temp file inside the sandbox has one it may write to.

    This must NOT go on srt's own environment: on Linux srt bakes the socat unix
    sockets of its network bridges into ``os.tmpdir()`` of ITS process
    (``claude-http-<16 hex>.sock`` in ``linux-sandbox-utils.js``), and a scratch
    path (a per-user temp root plus a 36-character thread id) pushes that past
    the 108-byte ``sun_path`` limit, so srt refuses to start with "Failed to
    create bridge sockets after 5 attempts". Prefixing the inner argv sets
    ``TMPDIR`` for the sandboxed command only and leaves srt on the caller's.
    """
    if not scratch:
        return []
    tmp = Path(scratch).resolve() / "tmp"
    tmp.mkdir(parents=True, exist_ok=True, mode=0o700)
    return ["env", f"TMPDIR={tmp}"]


def _run_probe(
    argv: list[str], *, cwd: str, env: dict[str, str], timeout: float
) -> subprocess.CompletedProcess[str]:
    """Run the probe in its own session; on a timeout kill the whole group.

    ``subprocess.run`` kills only the direct child, which leaves bwrap and the
    socat bridges it started running. The probe is POSIX only (srt refuses
    Windows before this)."""
    with spawning():
        proc = subprocess.Popen(
            argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, start_new_session=True,
        )
        tracked = track(proc)  # a hangup or a quit ends the probe too
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if sys.platform != "win32":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:  # unreachable in practice (srt refuses Windows); keeps mypy --platform win32 green
            proc.kill()
        # wait(), not communicate(): a process outside the group may still hold the pipes
        proc.wait()
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()
        raise
    finally:
        untrack(proc)
    # not tracked: the session is over and the probe was killed, so it proves nothing
    return subprocess.CompletedProcess(argv, proc.returncode if tracked else proc.returncode or -9, stdout, stderr)


_USERNS_FAILURE = re.compile(
    r"userns|user namespace|dependencies not available|setgroups|uid.map"
    r"|Operation not permitted|namespace",
    re.I,
)


def _probe_reason(proc: subprocess.CompletedProcess[str]) -> str:
    stderr = proc.stderr or ""
    detail = next((line.strip() for line in stderr.splitlines() if line.strip()), "")
    suffix = f": {detail[:300]}" if detail else ""
    reason = f"srt could not start the probe (exit {proc.returncode}){suffix}"
    # Empty stderr says nothing either way, so it still gets the hint.
    if stderr.strip() and not _USERNS_FAILURE.search(stderr):
        return reason
    return (
        f"{reason}; "
        "if user namespaces are refused, set kernel.apparmor_restrict_unprivileged_userns=0 "
        "and unload Ubuntu's bwrap-userns-restrict AppArmor profile "
        "(sudo apparmor_parser -R /etc/apparmor.d/bwrap-userns-restrict)"
    )


class SrtBackend:
    name = "srt"
    applies_policy = True

    def __init__(self, user_root: Path) -> None:
        # The settings files live here, so it must stay outside every write root.
        self.user_root = Path(user_root).resolve()
        # The srt version the last ``available()`` saw, for the doctor's
        # "newer than tested" warning.
        self.version: str | None = None
        self._verified: set[str] = set()

    def available(self) -> Availability:
        return self._available(shutil.which("srt"))

    def _available(self, srt: str | None) -> Availability:
        if _platform() == "win32":
            return self._no("srt is not supported on Windows; use backend: template or WSL")

        if srt is None:
            return self._no(f"srt is not installed; run: {SRT_INSTALL}")
        node = shutil.which("node")
        if node is None:
            return self._no("node is not installed; install Node 22.12 or newer")

        node_raw = self._version([node, "--version"])
        node_version = parse_version(node_raw) if node_raw is not None else None
        if node_version is None:
            return self._no("could not read the node version; install Node 22.12 or newer")
        if node_version < NODE_MIN_VERSION:
            return self._no(f"node {node_raw} is older than 22.12; upgrade Node")

        srt_raw = self._version([srt, "--version"])
        srt_version = parse_version(srt_raw) if srt_raw is not None else None
        if srt_version is None:
            return self._no(f"could not read the srt version; run: {SRT_INSTALL}")
        if srt_version < SRT_MIN_VERSION:
            return self._no(f"srt {srt_raw} is older than {TESTED_SRT}; run: {SRT_INSTALL}")
        self.version = srt_raw

        if _platform().startswith("linux"):
            for tool, package in _LINUX_TOOLS:
                if shutil.which(tool) is None:
                    return self._no(
                        f"{tool} is not installed; run: sudo apt-get install {package}"
                    )
        return Availability(True, "", SRT_GAPS)

    def policy_refusal(
        self, policy: SandboxPolicy, srt_path: str | None = None
    ) -> str | None:
        """The policy-only refusals ``ready`` applies on every call, or ``None``.

        Synchronous and side-effect free, so the doctor can report exactly what
        the runtime would refuse without writing a settings file or probing.
        """
        # The whole user root must stay outside every write root in BOTH
        # directions: srt re-binds a write root that a denyRead tmpfs wiped, so a
        # write root under the user root would let the command replace the
        # settings file a later command reuses. The settings files and the srt
        # binary are policy too.
        srt_path = srt_path or shutil.which("srt")
        resolved_srt = Path(srt_path).resolve() if srt_path is not None else None
        for write_root in policy.write_roots:
            path = Path(write_root).resolve()
            if _within(path, self.user_root):
                return (
                    f"sandbox write root {path} is inside the user root {self.user_root}; "
                    "remove it from extra_write_roots"
                )
            if _within(self.user_root, path):
                return (
                    f"{self.user_root} is inside a sandbox write root; "
                    "set ZIRO_HOME outside the workspace"
                )
            if resolved_srt is not None and _within(resolved_srt, path):
                return (
                    f"srt at {resolved_srt} is inside a sandbox write root; "
                    "install srt outside the workspace"
                )
        if policy.network == "on":
            return "srt cannot run with open network; use allowlist"
        return None

    async def ready(
        self, policy: SandboxPolicy, *, root: Path, scratch: str, env: dict[str, str]
    ) -> Availability:
        # Every call: the sandbox must not be able to replace its own policy or
        # the srt binary, and srt cannot express open network.
        srt = shutil.which("srt")
        refusal = self.policy_refusal(policy, srt)
        if refusal is not None:
            return self._no(refusal)

        try:
            settings_path = write_settings(render_srt_settings(policy), self.user_root)
        except OSError as exc:
            return self._no(f"cannot write the srt settings file: {exc.strerror or exc}")

        key = settings_path.stem
        if key in self._verified:
            return Availability(True, "", SRT_GAPS)

        availability = await asyncio.to_thread(self._available, srt)
        if not availability.ok:
            return availability
        assert srt is not None  # _available refuses a missing srt
        try:
            proc = await asyncio.to_thread(
                _run_probe,
                [
                    srt, "--settings", str(settings_path), "--",
                    *_tmpdir_prefix(scratch), "true",
                ],
                cwd=str(root),
                env=dict(env),
                timeout=PROBE_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            return self._no(f"the srt probe timed out after {PROBE_TIMEOUT_S}s")
        except (OSError, subprocess.SubprocessError) as exc:
            return self._no(f"the srt probe could not start: {exc}")
        if proc.returncode != 0:
            return self._no(_probe_reason(proc))

        self._verified.add(key)
        return Availability(True, "", SRT_GAPS)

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
        srt = shutil.which("srt")
        if srt is None:
            raise SandboxUnavailable(f"srt is not installed; run: {SRT_INSTALL}")
        try:
            settings_path = write_settings(render_srt_settings(policy), self.user_root)
        except OSError as exc:
            raise SandboxUnavailable(
                f"cannot write the srt settings file: {exc.strerror or exc}"
            ) from exc
        return Wrapped(
            [
                srt, "--settings", str(settings_path), "--",
                *_tmpdir_prefix(scratch), *argv,
            ],
            dict(env),
        )

    def _version(self, argv: list[str]) -> str | None:
        try:
            proc = subprocess.run(
                argv, capture_output=True, text=True, timeout=VERSION_TIMEOUT_S
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            return None
        output = (proc.stdout or "").strip()
        return output or None

    @staticmethod
    def _no(reason: str) -> Availability:
        return Availability(False, reason, SRT_GAPS)
