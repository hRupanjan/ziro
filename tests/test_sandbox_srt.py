"""F53 task 3: the ``srt`` backend, its policy rendering and the live probe.

Unit tests only: the toolchain (``shutil.which``, ``srt --version``, ``node
--version``, the probe) and the platform are faked, so no ``srt`` install,
``socat`` or network is needed. Every path the policy renders is asserted to be
absolute and resolved: ``srt`` resolves relative entries against the command's
cwd, which is whatever directory the command runs in.

One rendered key (``network.deniedDomains``) is not policy-derived: ``srt``
0.0.83's schema requires it to be present, and refuses the whole file without
it, so the rendered document always carries it as an empty list.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from ziro.sandbox import policy as P
from ziro.sandbox.backends import srt as S
from ziro.sandbox.backends.srt import SRT_GAPS, SrtBackend
from ziro.sandbox.config import SandboxConfig
from ziro.sandbox.models import SandboxPolicy, SandboxUnavailable
from ziro.tools.shell_models import ShellConfig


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


def _roots(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    """An existing workspace, home, user root and a data dir inside the workspace."""
    root = tmp_path / "workspace"
    root.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    user_root = tmp_path / "user-root"
    user_root.mkdir()
    return root, home, user_root, root / "data"


# --- rendering -----------------------------------------------------------------


def test_render_settings_shape() -> None:
    policy = SandboxPolicy(
        write_roots=("/ws", "/scratch"),
        deny_write=("/ws/.git/hooks", "/ws/**/.env"),
        deny_read=("/home/u/.ssh", "/ws/**/.env"),
        network="allowlist",
        allowed_domains=("pypi.org", "files.pythonhosted.org"),
    )

    assert P.render_srt_settings(policy) == {
        "network": {
            "allowedDomains": ["pypi.org", "files.pythonhosted.org"],
            # srt 0.0.83 refuses a settings file without this key.
            "deniedDomains": [],
        },
        "filesystem": {
            "allowWrite": [
                {"path": "/ws", "literal": True},
                {"path": "/scratch", "literal": True},
            ],
            "denyWrite": [
                # A path that names one thing is marked, a pattern is a string.
                {"path": "/ws/.git/hooks", "literal": True},
                "/ws/**/.env",
            ],
            "denyRead": ["/home/u/.ssh", "/ws/**/.env"],
        },
    }


def test_secret_file_globs_deny_write(tmp_path: Path) -> None:
    """The read-denied secrets are write-denied too.

    The workspace is a write root, and a seatbelt ``denyRead`` does not deny a
    write to it, so the same patterns must appear in ``denyWrite`` as patterns.
    """
    root, home, user_root, data = _roots(tmp_path)
    policy = P.build_policy(
        SandboxConfig(), root=root, scratch=None, data_dir=data,
        user_root=user_root, home=home,
    )
    rendered = P.render_srt_settings(policy)
    filesystem = rendered["filesystem"]
    assert isinstance(filesystem, dict)
    deny_write = filesystem["denyWrite"]
    assert isinstance(deny_write, list)

    for name in (".env", ".env.*", "*.pem", "*.key", "id_rsa*", "id_ed25519*"):
        pattern = str(root.resolve() / "**" / name)
        assert pattern in deny_write, name
        assert pattern in policy.deny_read, name
    # A path that names one thing keeps the marked-literal reading.
    assert {"path": str(root.resolve() / ".ziro"), "literal": True} in deny_write


def test_network_off_renders_empty_allowlist() -> None:
    rendered = P.render_srt_settings(
        SandboxPolicy(network="off", allowed_domains=("pypi.org",))
    )
    assert rendered["network"] == {"allowedDomains": [], "deniedDomains": []}  # type: ignore[index]


def test_rendered_paths_absolute_and_resolved(tmp_path: Path) -> None:
    root, home, user_root, data = _roots(tmp_path)
    real = tmp_path / "real-workspace"
    real.mkdir()
    link = tmp_path / "linked-workspace"
    if sys.platform == "win32":
        pytest.skip("symlink creation needs a privilege on Windows")
    link.symlink_to(real, target_is_directory=True)

    outside = tmp_path / "outside" / "secret"
    cfg = SandboxConfig(
        deny_write=["sub/secret", str(outside)],
        deny_read=["readsecrets", "globs/*.txt"],
    )
    policy = P.build_policy(
        cfg, root=link, scratch=None, data_dir=data, user_root=user_root, home=home
    )
    rendered = P.render_srt_settings(policy)  # type: ignore[arg-type]
    filesystem = rendered["filesystem"]
    assert isinstance(filesystem, dict)

    allow_write = filesystem["allowWrite"]
    deny_write = filesystem["denyWrite"]
    deny_read = filesystem["denyRead"]
    assert isinstance(allow_write, list) and isinstance(deny_write, list)
    assert isinstance(deny_read, list)

    for entry in allow_write:
        assert isinstance(entry, dict)
        path = Path(entry["path"])
        assert path.is_absolute()
        assert entry["path"] == str(path.resolve())
    for entry in deny_write:
        if isinstance(entry, str):
            # A pattern: srt reads a plain string as one, and a marked path is
            # a name. Only the built-in secret files are patterns.
            assert "*" in entry
            continue
        assert isinstance(entry, dict)
        path = Path(entry["path"])
        assert path.is_absolute()
        assert entry["path"] == str(path.resolve())
    for entry in deny_read:
        assert isinstance(entry, str)
        if "*" not in entry:
            assert Path(entry).is_absolute()
            assert entry == str(Path(entry).resolve())

    assert allow_write[0]["path"] == str(real.resolve())
    deny_paths = {entry["path"] for entry in deny_write if isinstance(entry, dict)}
    assert str((real / "sub" / "secret").resolve()) in deny_paths
    assert str(outside.resolve()) in deny_paths
    assert str(real / ".claude") in deny_paths
    # A relative deny_read is resolved against the (symlink-resolved) workspace,
    # and a glob keeps its pattern with an absolute prefix.
    assert str((real / "readsecrets").resolve()) in deny_read
    assert str(real.resolve() / "globs" / "*.txt") in deny_read


def test_deny_read_home_entry_is_expanded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, home, user_root, data = _roots(tmp_path)
    monkeypatch.setenv("HOME", str(home))

    policy = P.build_policy(
        SandboxConfig(deny_read=["~/private/*.txt"]),
        root=root, scratch=None, data_dir=data, user_root=user_root, home=home,
    )

    assert str(home.resolve() / "private" / "*.txt") in policy.deny_read


def test_data_dir_inside_root_denied_write(tmp_path: Path) -> None:
    root, home, user_root, _ = _roots(tmp_path)
    cfg = SandboxConfig()

    inside = P.build_policy(
        cfg, root=root, scratch=None, data_dir=root / "data",
        user_root=user_root, home=home,
    )
    assert str((root / "data").resolve()) in inside.deny_write

    outside_data = tmp_path / "elsewhere" / "data"
    outside = P.build_policy(
        cfg, root=root, scratch=None, data_dir=outside_data,
        user_root=user_root, home=home,
    )
    assert str(outside_data.resolve()) not in outside.deny_write


def test_no_scratch_is_not_cwd(tmp_path: Path) -> None:
    root, home, user_root, data = _roots(tmp_path)
    policy = P.build_policy(
        SandboxConfig(), root=root, scratch=None, data_dir=data,
        user_root=user_root, home=home,
    )
    assert policy.write_roots == (str(root.resolve()),)
    assert str(Path.cwd().resolve()) not in policy.write_roots


def test_write_roots_include_scratch_and_extras(tmp_path: Path) -> None:
    root, home, user_root, data = _roots(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    extra = tmp_path / "extra"
    extra.mkdir()
    policy = P.build_policy(
        SandboxConfig(extra_write_roots=[str(extra)]),
        root=root, scratch=scratch, data_dir=data,
        user_root=user_root, home=home,
    )
    assert policy.write_roots == (
        str(root.resolve()), str(scratch.resolve()), str(extra.resolve())
    )


# --- available(): static checks ------------------------------------------------


def test_unavailable_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    _Toolchain(monkeypatch, platform="win32")
    availability = SrtBackend(Path("/tmp/user")).available()
    assert availability.ok is False
    assert "Windows" in availability.reason
    assert "template" in availability.reason


def test_unavailable_missing_srt(monkeypatch: pytest.MonkeyPatch) -> None:
    _Toolchain(monkeypatch, srt=None)
    availability = SrtBackend(Path("/tmp/user")).available()
    assert availability.ok is False
    assert "srt" in availability.reason
    assert "npm install -g @anthropic-ai/sandbox-runtime" in availability.reason


def test_unavailable_missing_node(monkeypatch: pytest.MonkeyPatch) -> None:
    _Toolchain(monkeypatch, node=None)
    availability = SrtBackend(Path("/tmp/user")).available()
    assert availability.ok is False
    assert "node" in availability.reason.lower()
    assert "22.12" in availability.reason


def test_unavailable_old_node(monkeypatch: pytest.MonkeyPatch) -> None:
    _Toolchain(monkeypatch, node_version="v20.11.1")
    availability = SrtBackend(Path("/tmp/user")).available()
    assert availability.ok is False
    assert "22.12" in availability.reason


def test_unavailable_old_srt(monkeypatch: pytest.MonkeyPatch) -> None:
    _Toolchain(monkeypatch, srt_version="0.0.50")
    availability = SrtBackend(Path("/tmp/user")).available()
    assert availability.ok is False
    assert "0.0.83" in availability.reason
    assert "npm install -g @anthropic-ai/sandbox-runtime@0.0.83" in availability.reason


def test_unavailable_missing_bwrap(monkeypatch: pytest.MonkeyPatch) -> None:
    _Toolchain(monkeypatch, system_tools=("socat", "rg"))
    availability = SrtBackend(Path("/tmp/user")).available()
    assert availability.ok is False
    assert "bwrap" in availability.reason
    assert "bubblewrap" in availability.reason


def test_unavailable_missing_socat(monkeypatch: pytest.MonkeyPatch) -> None:
    _Toolchain(monkeypatch, system_tools=("bwrap", "rg"))
    availability = SrtBackend(Path("/tmp/user")).available()
    assert availability.ok is False
    assert "socat" in availability.reason


def test_unavailable_missing_rg(monkeypatch: pytest.MonkeyPatch) -> None:
    _Toolchain(monkeypatch, system_tools=("bwrap", "socat"))
    availability = SrtBackend(Path("/tmp/user")).available()
    assert availability.ok is False
    assert "rg" in availability.reason
    assert "ripgrep" in availability.reason


def test_newer_srt_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    toolchain = _Toolchain(monkeypatch, srt_version="0.1.0")
    backend = SrtBackend(Path("/tmp/user"))
    availability = backend.available()
    assert availability.ok is True
    assert availability.reason == ""
    assert availability.gaps == (
        "reads outside the deny list are allowed",
        "MCP servers, hooks and LSP servers run on the host",
        "traffic to an allowed domain is not inspected",
        "tools that ignore HTTP(S)_PROXY, and all UDP, have no network",
        "nested sandboxes (rootless podman, Chromium) fail",
    )
    assert availability.gaps == SRT_GAPS
    assert backend.version == "0.1.0"
    assert all(call[1]["timeout"] == 5 for call in toolchain.version_calls)


# --- ready(): containment, the probe and its cache -----------------------------


def _backend(user_root: Path) -> SrtBackend:
    return SrtBackend(user_root)


async def test_user_root_inside_workspace_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, _, _ = _roots(tmp_path)
    user_root = root / "user-home"
    user_root.mkdir()
    toolchain = _Toolchain(monkeypatch)
    backend = _backend(user_root)

    availability = await backend.ready(
        SandboxPolicy(write_roots=(str(root),)), root=root, scratch="", env={}
    )

    assert availability.ok is False
    assert str(user_root.resolve()) in availability.reason
    assert "sandbox write root" in availability.reason
    assert "ZIRO_HOME" in availability.reason
    assert toolchain.calls == []


async def test_srt_inside_workspace_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, user_root, _ = _roots(tmp_path)
    srt_path = root / "bin" / "srt"
    toolchain = _Toolchain(monkeypatch, srt=str(srt_path))
    backend = _backend(user_root)

    availability = await backend.ready(
        SandboxPolicy(write_roots=(str(root),)), root=root, scratch="", env={}
    )

    assert availability.ok is False
    assert str(srt_path.resolve()) in availability.reason
    assert "sandbox write root" in availability.reason
    assert toolchain.calls == []


async def test_write_root_inside_user_root_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """srt re-binds a write root under a denyRead tmpfs, so a write root inside
    the user root would let the command replace its own settings file."""
    root, _, user_root, _ = _roots(tmp_path)
    settings_dir = user_root / "sandbox"
    settings_dir.mkdir()
    toolchain = _Toolchain(monkeypatch)
    backend = _backend(user_root)

    availability = await backend.ready(
        SandboxPolicy(write_roots=(str(root), str(settings_dir))),
        root=root, scratch="", env={},
    )

    assert availability.ok is False
    assert str(settings_dir.resolve()) in availability.reason
    assert "user root" in availability.reason
    assert "extra_write_roots" in availability.reason
    assert toolchain.calls == []
    assert list(settings_dir.iterdir()) == []  # refused before any write


async def test_network_on_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _, user_root, _ = _roots(tmp_path)
    toolchain = _Toolchain(monkeypatch)
    backend = _backend(user_root)

    availability = await backend.ready(
        SandboxPolicy(write_roots=(str(root),), network="on"),
        root=root, scratch="", env={},
    )

    assert availability.ok is False
    assert availability.reason == "srt cannot run with open network; use allowlist"
    assert toolchain.calls == []


async def test_ready_checks_each_policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _, user_root, _ = _roots(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    toolchain = _Toolchain(monkeypatch)
    backend = _backend(user_root)

    policy_a = SandboxPolicy(
        write_roots=(str(root), str(scratch)), deny_read=("/secrets",)
    )
    assert (await backend.ready(policy_a, root=root, scratch=str(scratch), env={})).ok
    assert len(toolchain.probes) == 1

    policy_b = SandboxPolicy(
        write_roots=(str(root), str(scratch), str(user_root)),
        deny_read=("/secrets",),
    )
    refused = await backend.ready(policy_b, root=root, scratch=str(scratch), env={})
    assert refused.ok is False
    assert str(user_root.resolve()) in refused.reason

    assert (await backend.ready(policy_a, root=root, scratch=str(scratch), env={})).ok
    assert len(toolchain.probes) == 1

    network_on = policy_a.model_copy(update={"network": "on"})
    assert not (await backend.ready(network_on, root=root, scratch=str(scratch), env={})).ok
    network_off = policy_a.model_copy(update={"network": "off"})
    assert (await backend.ready(network_off, root=root, scratch=str(scratch), env={})).ok


async def test_probe_uses_real_policy_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, user_root, _ = _roots(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    toolchain = _Toolchain(monkeypatch)
    backend = _backend(user_root)
    policy = SandboxPolicy(
        write_roots=(str(root), str(scratch)),
        deny_write=(str(root / ".ziro"),),
        deny_read=(str(root / "**" / ".env"),),
        network="allowlist",
        allowed_domains=("pypi.org",),
    )

    availability = await backend.ready(
        policy, root=root, scratch=str(scratch), env={"PATH": "/usr/bin"}
    )

    assert availability.ok is True
    assert len(toolchain.probes) == 1
    argv, kwargs = toolchain.probes[0]
    settings_path = Path(argv[2])
    assert settings_path.parent == (user_root / "sandbox").resolve()
    # The probe exercises the same path a command does: TMPDIR is set for the
    # command inside the sandbox, never on srt's own environment.
    assert argv[3:] == ["--", "env", f"TMPDIR={scratch.resolve() / 'tmp'}", "true"]
    assert json.loads(settings_path.read_text(encoding="utf-8")) == P.render_srt_settings(policy)
    assert kwargs["cwd"] == str(root)
    assert kwargs["timeout"] == 15
    probe_env = kwargs["env"]
    assert isinstance(probe_env, dict)
    assert probe_env == {"PATH": "/usr/bin"}
    assert "TMPDIR" not in probe_env
    assert (scratch / "tmp").is_dir()


async def test_probe_success_cached_by_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, user_root, _ = _roots(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    toolchain = _Toolchain(monkeypatch)
    backend = _backend(user_root)
    policy = SandboxPolicy(write_roots=(str(root), str(scratch)))
    other = policy.model_copy(update={"deny_write": (str(root / ".github"),)})

    assert (await backend.ready(policy, root=root, scratch=str(scratch), env={})).ok
    assert (await backend.ready(policy, root=root, scratch=str(scratch), env={})).ok
    assert len(toolchain.probes) == 1
    assert len(toolchain.version_calls) == 2

    assert (await backend.ready(other, root=root, scratch=str(scratch), env={})).ok
    assert len(toolchain.probes) == 2


async def test_probe_failure_is_not_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, user_root, _ = _roots(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    toolchain = _Toolchain(
        monkeypatch, probe_rc=1, probe_stderr="Error: Sandbox dependencies not available\n"
    )
    backend = _backend(user_root)
    policy = SandboxPolicy(write_roots=(str(root), str(scratch)))

    first = await backend.ready(policy, root=root, scratch=str(scratch), env={})
    assert first.ok is False
    assert "Sandbox dependencies not available" in first.reason
    assert "unprivileged_userns" in first.reason
    assert "bwrap-userns-restrict" in first.reason

    toolchain.probe_rc = 0
    second = await backend.ready(policy, root=root, scratch=str(scratch), env={})
    assert second.ok is True
    assert len(toolchain.probes) == 2


async def test_cached_hash_skips_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, user_root, _ = _roots(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    _Toolchain(monkeypatch)
    backend = _backend(user_root)
    policy = SandboxPolicy(write_roots=(str(root), str(scratch)))

    assert (await backend.ready(policy, root=root, scratch=str(scratch), env={})).ok

    def boom() -> None:
        raise AssertionError("available() must not run for a cached settings hash")

    monkeypatch.setattr(backend, "available", boom)
    assert (await backend.ready(policy, root=root, scratch=str(scratch), env={})).ok


# --- settings files -------------------------------------------------------------


def test_settings_file_content_addressed_and_not_rewritten(tmp_path: Path) -> None:
    user_root = tmp_path / "user-root"
    user_root.mkdir()
    settings = P.render_srt_settings(SandboxPolicy(write_roots=("/ws",)))

    first = P.write_settings(settings, user_root)

    content = first.read_bytes()
    assert first.parent == (user_root / "sandbox").resolve()
    assert first.name == hashlib.sha256(content).hexdigest() + ".json"
    assert json.loads(content) == settings
    if sys.platform != "win32":
        assert stat.S_IMODE(first.stat().st_mode) == 0o600

    before = first.stat()
    second = P.write_settings(settings, user_root)
    after = second.stat()
    assert second == first
    assert after.st_ino == before.st_ino
    assert second.read_bytes() == content


def test_reused_settings_file_refreshes_mtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An in-use policy must not look stale to another process's sweep."""
    monkeypatch.setattr(P, "_swept", True)  # isolate the reuse path from the sweep
    user_root = tmp_path / "user-root"
    user_root.mkdir()
    settings = P.render_srt_settings(SandboxPolicy(write_roots=("/ws",)))

    path = P.write_settings(settings, user_root)
    before = path.stat()
    old = 1_000_000_000
    os.utime(path, (old, old))

    again = P.write_settings(settings, user_root)

    after = again.stat()
    assert again == path
    assert after.st_ino == before.st_ino  # reused, not rewritten
    assert after.st_mtime > old


def test_stale_settings_files_swept_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    user_root = tmp_path / "user-root"
    sandbox_dir = user_root / "sandbox"
    sandbox_dir.mkdir(parents=True)
    stale = sandbox_dir / ("0" * 64 + ".json")
    stale.write_text("{}", encoding="utf-8")
    old = 1_000_000_000
    stale.touch()
    os.utime(stale, (old, old))
    monkeypatch.setattr(P, "_swept", False)

    P.write_settings(P.render_srt_settings(SandboxPolicy()), user_root)
    assert not stale.exists()

    another = sandbox_dir / ("1" * 64 + ".json")
    another.write_text("{}", encoding="utf-8")
    os.utime(another, (old, old))
    P.write_settings(P.render_srt_settings(SandboxPolicy(write_roots=("/x",))), user_root)
    assert another.exists()


# --- the no-thread process scratch ----------------------------------------------


def test_no_thread_gets_process_scratch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch_root = tmp_path / "scratch-root"
    scratch_root.mkdir()
    monkeypatch.setattr(P, "_process_scratch", None)
    monkeypatch.setattr(P, "scratch_root", lambda: scratch_root)

    first = P.process_scratch()
    second = P.process_scratch()

    assert first == second
    assert first.parent == scratch_root
    assert first.name.startswith("sandbox-")
    assert first.is_dir()
    if sys.platform != "win32":
        assert stat.S_IMODE(first.stat().st_mode) == 0o700


def test_no_thread_scratch_not_predictable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch_root = tmp_path / "scratch-root"
    scratch_root.mkdir()
    monkeypatch.setattr(P, "_process_scratch", None)
    monkeypatch.setattr(P, "scratch_root", lambda: scratch_root)
    calls: list[dict[str, object]] = []
    real_mkdtemp = tempfile.mkdtemp

    def fake_mkdtemp(
        suffix: str | None = None, prefix: str | None = None, dir: str | None = None
    ) -> str:
        calls.append(
            {key: value for key, value in
             (("suffix", suffix), ("prefix", prefix), ("dir", dir)) if value is not None}
        )
        return real_mkdtemp(suffix=suffix, prefix=prefix, dir=dir)

    monkeypatch.setattr(P.tempfile, "mkdtemp", fake_mkdtemp)

    made = P.process_scratch()

    assert calls == [{"dir": scratch_root, "prefix": "sandbox-"}]
    assert made.parent == scratch_root
    assert not (scratch_root / "sandbox").exists()
    assert len(made.name) > len("sandbox-") + 6  # mkdtemp's random suffix


# --- the user root deny list ----------------------------------------------------


def _literal_denies(policy: SandboxPolicy) -> list[Path]:
    return [Path(entry) for entry in policy.deny_read if "*" not in entry]


def test_user_root_children_denied_except_readable(tmp_path: Path) -> None:
    root, home, user_root, data = _roots(tmp_path)
    readable = {"versions", "bin", "skills", "plugins"}
    children = [
        ".env", "sandbox", "trusted.json", "custom_providers.json", "cache_salt",
        "data", "agents", "settings.yaml", "sessions", "projects", "projects.json",
        "users.json", "models", "notes.txt", *sorted(readable),
    ]
    for name in children:
        (user_root / name).mkdir()

    policy = P.build_policy(
        SandboxConfig(), root=root, scratch=None, data_dir=data,
        user_root=user_root, home=home,
    )
    denied = set(policy.deny_read)
    for name in children:
        path = str((user_root / name).resolve())
        if name in readable:
            assert path not in denied
        else:
            assert path in denied


def test_user_skill_script_readable(tmp_path: Path) -> None:
    root, home, user_root, data = _roots(tmp_path)
    script = user_root / "skills" / "demo" / "run.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\n", encoding="utf-8")

    policy = P.build_policy(
        SandboxConfig(), root=root, scratch=None, data_dir=data,
        user_root=user_root, home=home,
    )

    literals = _literal_denies(policy)
    assert not any(script.resolve().is_relative_to(entry) for entry in literals)


def test_user_root_versions_readable(tmp_path: Path) -> None:
    root, home, user_root, data = _roots(tmp_path)
    release = user_root / "versions" / "0.1.0" / "bin" / "ziro"
    release.parent.mkdir(parents=True)
    release.write_text("", encoding="utf-8")

    policy = P.build_policy(
        SandboxConfig(), root=root, scratch=None, data_dir=data,
        user_root=user_root, home=home,
    )

    assert not any(
        release.resolve().is_relative_to(entry) for entry in _literal_denies(policy)
    )


def test_plugin_data_denied(tmp_path: Path) -> None:
    root, home, user_root, data = _roots(tmp_path)
    policy = P.build_policy(
        SandboxConfig(), root=root, scratch=None, data_dir=data,
        user_root=user_root, home=home,
    )
    assert str((user_root / "plugins" / "data").resolve()) in policy.deny_read


def test_plugin_config_json_and_bad_denied(tmp_path: Path) -> None:
    import fnmatch

    root, home, user_root, data = _roots(tmp_path)
    policy = P.build_policy(
        SandboxConfig(), root=root, scratch=None, data_dir=data,
        user_root=user_root, home=home,
    )
    pattern = str((user_root / "plugins").resolve() / "config.json*")
    assert pattern in policy.deny_read
    assert fnmatch.fnmatch("config.json", "config.json*")
    assert fnmatch.fnmatch("config.json.bad", "config.json*")


def test_user_root_tmp_files_denied_without_hash_change(tmp_path: Path) -> None:
    root, home, user_root, data = _roots(tmp_path)
    (user_root / "first.tmp").write_text("", encoding="utf-8")
    (user_root / "first.lock").write_text("", encoding="utf-8")

    first = P.build_policy(
        SandboxConfig(), root=root, scratch=None, data_dir=data,
        user_root=user_root, home=home,
    )
    assert str((user_root / "first.tmp").resolve()) not in first.deny_read
    assert str((user_root / "first.lock").resolve()) not in first.deny_read
    assert str((user_root / "*.tmp").resolve()) in first.deny_read
    assert str((user_root / "*.lock").resolve()) in first.deny_read

    (user_root / "second.tmp").write_text("", encoding="utf-8")
    (user_root / "second.lock").write_text("", encoding="utf-8")
    second = P.build_policy(
        SandboxConfig(), root=root, scratch=None, data_dir=data,
        user_root=user_root, home=home,
    )

    assert second == first
    assert P.write_settings(
        P.render_srt_settings(first), user_root
    ) == P.write_settings(P.render_srt_settings(second), user_root)


# --- wrap() and backend caching -------------------------------------------------


def test_wrap_argv_and_tmpdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _, user_root, _ = _roots(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    _Toolchain(monkeypatch, srt="/opt/srt/bin/srt")
    backend = _backend(user_root)
    policy = SandboxPolicy(write_roots=(str(root), str(scratch)))

    wrapped = backend.wrap(
        ["bash", "-lc", "echo hi"],
        policy,
        root=root,
        cwd=None,
        scratch=str(scratch),
        env={"PATH": "/usr/bin"},
    )

    settings_path = Path(wrapped.argv[2])
    expected = P.write_settings(P.render_srt_settings(policy), user_root)
    assert wrapped.argv == [
        "/opt/srt/bin/srt", "--settings", str(expected), "--",
        "env", f"TMPDIR={scratch.resolve() / 'tmp'}",
        "bash", "-lc", "echo hi",
    ]
    assert settings_path == expected
    assert wrapped.env == {"PATH": "/usr/bin"}
    assert (scratch / "tmp").is_dir()


def test_wrap_leaves_srt_process_env_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scratch ``TMPDIR`` must never reach srt's own environment.

    srt puts the unix sockets of its Linux network bridges under ``os.tmpdir()``
    of ITS process, and a scratch path (per-user temp root + a 36-character
    thread id) is long enough to pass the 108-byte socket path limit, which made
    every sandboxed command fail with "Failed to create bridge sockets after 5
    attempts". The caller's own ``TMPDIR`` is passed through untouched.
    """
    root, _, user_root, _ = _roots(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    _Toolchain(monkeypatch, srt="/opt/srt/bin/srt")
    backend = _backend(user_root)
    policy = SandboxPolicy(write_roots=(str(root), str(scratch)))

    wrapped = backend.wrap(
        ["bash", "-lc", "echo hi"],
        policy,
        root=root,
        cwd=None,
        scratch=str(scratch),
        env={"PATH": "/usr/bin", "TMPDIR": "/host/tmp"},
    )

    assert wrapped.env["TMPDIR"] == "/host/tmp"
    # It is on the command's own argv instead, so only the sandboxed command
    # (and what it starts) sees it.
    assert wrapped.argv[4:6] == ["env", f"TMPDIR={scratch.resolve() / 'tmp'}"]


def test_wrap_without_scratch_sets_no_tmpdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, user_root, _ = _roots(tmp_path)
    _Toolchain(monkeypatch, srt="/opt/srt/bin/srt")
    backend = _backend(user_root)
    policy = SandboxPolicy(write_roots=(str(root),))

    wrapped = backend.wrap(
        ["bash", "-lc", "echo hi"],
        policy,
        root=root,
        cwd=None,
        scratch="",
        env={"PATH": "/usr/bin"},
    )

    assert wrapped.argv[3:] == ["--", "bash", "-lc", "echo hi"]
    assert wrapped.env == {"PATH": "/usr/bin"}


def test_wrap_write_error_is_sandbox_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``wrap`` fails closed like ``ready``: a write error is a refusal, not a
    stray ``OSError`` for the caller to interpret."""
    root, _, user_root, _ = _roots(tmp_path)
    _Toolchain(monkeypatch)
    backend = _backend(user_root)

    def boom(*_args: object, **_kwargs: object) -> Path:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(S, "write_settings", boom)

    with pytest.raises(SandboxUnavailable) as caught:
        backend.wrap(
            ["bash", "-lc", "echo hi"],
            SandboxPolicy(write_roots=(str(root),)),
            root=root,
            cwd=None,
            scratch="",
            env={},
        )

    assert "cannot write the srt settings file" in caught.value.reason
    assert "No space left on device" in caught.value.reason


def test_backend_cache_keyed_on_user_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ziro.sandbox import select

    root_a = tmp_path / "home-a"
    root_a.mkdir()
    root_b = tmp_path / "home-b"
    root_b.mkdir()
    monkeypatch.setattr(
        select.shutil, "which", lambda name: "/opt/srt" if name == "srt" else None
    )
    cfg = ShellConfig(
        enabled=True, mode="sandbox", sandbox=SandboxConfig(backend="srt")
    )

    monkeypatch.setenv("ZIRO_HOME", str(root_a))
    first = select.resolve_backend(cfg)
    assert isinstance(first, SrtBackend)
    assert first is select.resolve_backend(cfg)
    assert first.user_root == root_a.resolve()

    monkeypatch.setenv("ZIRO_HOME", str(root_b))
    second = select.resolve_backend(cfg)
    assert isinstance(second, SrtBackend)
    assert second is not first
    assert second.user_root == root_b.resolve()

    monkeypatch.setattr(
        select.shutil, "which", lambda name: "/opt/srt2" if name == "srt" else None
    )
    third = select.resolve_backend(cfg)
    assert isinstance(third, SrtBackend)
    assert third is not second


async def test_ready_resolves_srt_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, user_root, _ = _roots(tmp_path)
    _Toolchain(monkeypatch)
    lookups: list[str] = []
    real_which = S.shutil.which

    def counting(name: str) -> str | None:
        lookups.append(name)
        return real_which(name)

    monkeypatch.setattr(S.shutil, "which", counting)

    availability = await _backend(user_root).ready(
        SandboxPolicy(write_roots=(str(root),)), root=root, scratch="", env={}
    )

    assert availability.ok, availability.reason
    assert lookups.count("srt") == 1


def test_backend_cache_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.sandbox import select

    monkeypatch.setattr(select.shutil, "which", lambda name: "/opt/srt")
    cfg = ShellConfig(enabled=True, mode="sandbox", sandbox=SandboxConfig(backend="srt"))
    for index in range(50):
        home = tmp_path / f"home-{index}"
        home.mkdir()
        monkeypatch.setenv("ZIRO_HOME", str(home))
        select.resolve_backend(cfg)

    assert select._srt_backend.cache_info().currsize <= 16


def test_probe_timeout_kills_the_process_group(tmp_path: Path) -> None:
    """A timed-out probe leaves no grandchild (bwrap, socat) running."""
    pid_file = tmp_path / "grandchild.pid"
    script = f"sleep 60 & echo $! > {pid_file}; wait"

    with pytest.raises(subprocess.TimeoutExpired):
        S._run_probe(["sh", "-c", script], cwd=str(tmp_path), env=dict(os.environ), timeout=1)

    grandchild = int(pid_file.read_text())
    for _ in range(50):
        try:
            os.kill(grandchild, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    os.kill(grandchild, 9)
    raise AssertionError("the probe's grandchild survived the timeout")
