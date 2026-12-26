"""CapabilityManager — managed add/remove/status with guard rails (F21).

Everything sits above the graph: the manager flips policy YAML (which the existing
loaders read) and re-registers tools/backends through existing seams. ``add`` runs
a fixed step order under a per-session lock: detect env → (install if needed & safe,
else guided) → download models → flip policy → hot-load → re-detect.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Optional

import yaml

from ziro.capabilities.context import CapabilityContext
from ziro.capabilities.models import (
    AddResult,
    CapabilityInstallError,
    CapabilityState,
    InstallEnv,
    ModelArtifact,
    PolicyPatch,
    RemoveResult,
    Step,
    _artifact_present,
)
from ziro.capabilities.registry import CapabilityRegistry


class CapabilityManager:
    def __init__(self, registry: CapabilityRegistry, ctx: CapabilityContext) -> None:
        self.registry = registry
        self.ctx = ctx
        self._lock = threading.Lock()  # one cap op per session

    # ---- status -----------------------------------------------------------
    def status(self, id: Optional[str] = None) -> dict[str, CapabilityState]:
        caps = [self.registry.get(id)] if id else self.registry.all()
        return {c.id: c.detect(self.ctx) for c in caps}

    # ---- describe_missing (B4 — /voice's guided setup reads this) ---------
    def describe_missing(self, id: str) -> list[str]:
        """Human-readable reasons ``id`` isn't ``ready`` — reuses the EXACT
        primitives ``detect()``/``add()`` already check (``read_policy_value``,
        ``importlib.util.find_spec``, ``_artifact_present``) so this can never
        drift from what a real add() would actually find. Empty list ⇒ ready."""
        cap = self.registry.get(id)
        missing: list[str] = []
        for patch in cap.policy_targets:
            if read_policy_value(self.ctx, patch) != patch.on_value:
                missing.append(f"{patch.policy_file} disabled")
        for mod in cap.probe_imports:
            if importlib.util.find_spec(mod) is None:
                missing.append(f"{mod} not installed")
        for art in cap.model_artifacts:
            if art.probe_only:
                continue
            if not _artifact_present(self.ctx.models_dir / art.dest, art.sha256):
                missing.append(f"model missing: {art.dest}")
        return missing

    # ---- add --------------------------------------------------------------
    def add(self, id: str, *, mode: str = "auto") -> AddResult:
        cap = self.registry.get(id)
        with self._lock:
            env = self._detect_env()
            steps: list[Step] = []

            # 1) deps — only when the cap declares extras and they're missing.
            if cap.extras and not cap.detect(self.ctx).deps_present:
                if env.can_pip and mode == "auto":
                    steps.append(self._install(cap.extras, env))
                else:
                    steps.append(Step.guided(self._pip_command(cap.extras)))

            # 2) models — ALWAYS attempt (works in guided mode too).
            for art in cap.model_artifacts:
                steps.append(self._download_artifact(art))

            # 3) policy flip — ALWAYS (cheap, local, into the project layer).
            for patch in cap.policy_targets:
                steps.append(self._apply_policy(patch, on=True))

            # 4) hot-load when deps are now present and not restart-bound.
            state = cap.detect(self.ctx)
            if state.deps_present and not cap.requires_restart:
                cap.on_enable(self.ctx)
                if self.ctx.rebuild is not None:
                    self.ctx.rebuild()
                steps.append(Step.hotload())

            result = AddResult(cap.id, cap.detect(self.ctx), steps, env)
        self._audit("add", result)
        return result

    # ---- remove -----------------------------------------------------------
    def remove(self, id: str, *, purge_models: bool = False, uninstall: bool = False) -> RemoveResult:
        cap = self.registry.get(id)
        with self._lock:
            steps: list[Step] = []
            for patch in cap.policy_targets:
                steps.append(self._apply_policy(patch, on=False))
            cap.on_disable(self.ctx)
            if self.ctx.rebuild is not None:
                self.ctx.rebuild()
            if purge_models:
                for art in cap.model_artifacts:
                    if art.probe_only:
                        continue
                    p = self.ctx.models_dir / art.dest
                    if p.exists():
                        p.unlink()
                        steps.append(Step("model", f"purged {art.dest}"))
            # uninstall is intentionally NOT auto-run (shared-deps risk) — only recorded.
            if uninstall and cap.extras:
                steps.append(
                    Step.guided(f"{sys.executable} -m pip uninstall " + " ".join(cap.probe_imports))
                )
            result = RemoveResult(cap.id, cap.detect(self.ctx), steps)
        self._audit("remove", result)
        return result

    # ---- env detection ----------------------------------------------------
    def _detect_env(self) -> InstallEnv:
        return InstallEnv(
            frozen=bool(getattr(sys, "frozen", False)),
            in_venv=(sys.prefix != sys.base_prefix) or _is_pipx() or _is_pyapp(),
            pip_writable=_site_packages_writable(),
            network=_network_reachable(),
            installer=_detect_installer(),
        )

    # ---- install (C6 probe chain — only registry-declared extras) ---------
    def _pip_command(self, extras: tuple[str, ...]) -> str:
        """The command a guided user runs. pip form is the portable default."""
        return f'{sys.executable} -m pip install "ziro[{",".join(extras)}]"'

    def _install_argv(self, extras: tuple[str, ...], installer: str) -> list[str]:
        target = f"ziro[{','.join(extras)}]"
        if installer == "pip":
            return [sys.executable, "-m", "pip", "install", target]
        if installer == "uv":
            # uv-managed venvs ship no `pip` module; uv installs into this interpreter.
            return ["uv", "pip", "install", "--python", sys.executable, target]
        if installer == "pipx":
            return ["pipx", "inject", "ziro", target]
        raise CapabilityInstallError(f"no usable installer ({installer!r})")

    def _install(self, extras: tuple[str, ...], env: InstallEnv) -> Step:
        assert env.installer is not None  # can_pip guarantees this
        argv = self._install_argv(extras, env.installer)
        proc = subprocess.run(argv, capture_output=True, text=True)
        if proc.returncode != 0:
            raise CapabilityInstallError(
                f"{env.installer} install {extras} failed (exit {proc.returncode}):\n"
                f"{proc.stderr[-2000:]}"
            )
        return Step("pip", f"{env.installer}: ziro[{','.join(extras)}]", ok=True)

    # ---- model download (mirror startup.py → resolve_models_dir) ----------
    def _download_artifact(self, art: ModelArtifact) -> Step:
        if art.probe_only:
            # spaCy et al. install as a package — the download is a `python -m` call,
            # but presence is an import probe (see detect), not a file.
            if art.kind == "spacy" and importlib.util.find_spec(art.ref.replace("-", "_")) is None:
                try:
                    subprocess.check_call([sys.executable, "-m", "spacy", "download", art.ref])
                except Exception as exc:  # noqa: BLE001 — never a silent pass
                    return Step("model", f"{art.ref}: {exc}", ok=False)
            return Step("model", f"{art.ref} (probe)", ok=True)

        dest = self.ctx.models_dir / art.dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            return Step("model", f"{art.dest} (cached)", ok=True)
        try:
            if art.kind == "hf":
                cmd = _hf_download_cmd(art, self.ctx.models_dir)
                subprocess.check_call(cmd)
            elif art.kind == "spacy":
                subprocess.check_call([sys.executable, "-m", "spacy", "download", art.ref])
            elif art.kind == "piper":
                subprocess.check_call([
                    sys.executable, "-m", "piper.download_voices", art.ref,
                    "--download-dir", str(dest.parent),
                ])
            else:  # "url"
                _download_url(art.ref, dest)
        except Exception as exc:  # noqa: BLE001 — surface as a non-ok step, never silent
            return Step("model", f"{art.dest}: {exc}", ok=False)
        return Step("model", art.dest, ok=True)

    # ---- policy read-modify-write (the F19 project-layer flip) ------------
    def _apply_policy(self, patch: PolicyPatch, *, on: bool) -> Step:
        path = _policy_path(self.ctx, patch)
        data = _read_yaml(path)
        _set_dotted(data, patch.key, patch.on_value if on else patch.off_value)
        _write_config(path, data)
        return Step("policy", f"{patch.policy_file}:{patch.key}={'on' if on else 'off'}")

    # ---- flavour policy override (F22 public entry over _apply_policy) -----
    def apply_policy_override(self, agent_id: str, policy_file: str, key: str, value: Any) -> Step:
        """Write a single policy override into the project layer for ``agent_id``
        (F22 flavours + hand-edits produce the identical file). Targets a named
        agent's file, not necessarily the bound one."""
        path = self.ctx.layer_root / "agents" / agent_id / policy_file
        data = _read_yaml(path)
        _set_dotted(data, key, value)
        _write_config(path, data)
        return Step("policy", f"{agent_id}/{policy_file}:{key}={value!r}")

    # ---- audit ------------------------------------------------------------
    def _audit(self, op: str, result: Any) -> None:
        try:
            from ziro.capabilities.audit import log_capability_op

            log_capability_op(op, result, profile_id=self.ctx.profile.agent_id)
        except Exception:  # noqa: BLE001 — audit never breaks a capability op
            pass


def build_session_manager(
    profile: Any,
    registry: Any,
    store: Any = None,
    *,
    rebuild: Optional[Any] = None,
) -> CapabilityManager:
    """Build a manager bound to a live session/agent (F22/F23). The write layer is
    the project ``.ziro`` if present and trusted (an untrusted one's policy is
    ignored), else the user root (``~/.ziro``) — both are read back through the
    layer chain, so a flip is observed. Models land under
    ``resolve_models_dir()``."""
    from ziro.capabilities.registry import build_capability_registry
    from ziro.core.agent_profiles import _untrusted_project_ziro
    from ziro.core.paths import project_config_dir, resolve_models_dir, resolve_user_root

    project = project_config_dir() if _untrusted_project_ziro() is None else None
    layer_root = project or resolve_user_root()
    ctx = CapabilityContext(
        profile=profile,
        registry=registry,
        store=store,
        models_dir=resolve_models_dir(),
        layer_root=layer_root,
        rebuild=rebuild,
    )
    return CapabilityManager(build_capability_registry(), ctx)


# --- module helpers (shared read/write path is C8's fix) -------------------


def _write_config(path: Path, data: dict) -> None:
    """``_write_yaml`` that keeps a trusted project trusted: trust is bound to the
    config's hash, so ziro's own edit would otherwise make its next read ignore it."""
    from ziro.core import trust
    from ziro.core.paths import find_project_root

    project = find_project_root()
    trusted = project is not None and trust.is_trusted(project)
    _write_yaml(path, data)
    if trusted and project is not None and trust.is_recorded(project):
        trust.record_trust(project)


def _policy_path(ctx: CapabilityContext, patch: PolicyPatch) -> Path:
    """The SINGLE source of truth for where a policy flag is read AND written, so a
    capability reports ``enabled`` exactly when the flip would be a no-op (C8)."""
    if patch.scope == "project-default":
        return ctx.layer_root / patch.policy_file
    return ctx.layer_root / "agents" / ctx.profile.agent_id / patch.policy_file


def read_policy_value(ctx: CapabilityContext, patch: PolicyPatch) -> Any:
    """Read the current flag as the runtime sees it. For an agent-scoped patch this
    is the per-layer merged section (``_section``) — which reflects BOTH the shipped
    ``settings.yaml`` value AND a flip the manager writes (a writable-layer split
    file is merged over the bundled section by the dual-read), so a capability
    reports enabled exactly when the flip would be a no-op. Falls back to the
    direct file read for project-default scope or a profile without ``_section``
    (e.g. a test double)."""
    if patch.scope == "agent":
        section = _section_for(patch.policy_file)
        get_section = getattr(ctx.profile, "_section", None)
        if section is not None and callable(get_section):
            try:
                merged = get_section(section)
                if merged is not None:
                    return _get_dotted(merged, patch.key)
            except Exception:  # noqa: BLE001 — fall through to the file read
                pass
    path = _policy_path(ctx, patch)
    if not path.exists():
        try:
            path = ctx.profile._resolve(patch.policy_file)
        except Exception:  # noqa: BLE001
            return None
    if not path.exists():
        return None
    return _get_dotted(_read_yaml(path), patch.key)


def _section_for(policy_file: str) -> str | None:
    from ziro.core.settings_io import SECTION_MAP

    return SECTION_MAP.get(policy_file)


def _is_pipx() -> bool:
    return "pipx" in sys.prefix.lower() or "PIPX_HOME" in os.environ


def _is_pyapp() -> bool:
    # A PyApp build runs its own unpacked Python (not a venv) and sets PYAPP for the app.
    return "PYAPP" in os.environ


def _site_packages_writable() -> bool:
    import sysconfig

    purelib = sysconfig.get_paths().get("purelib", "")
    return bool(purelib) and os.access(purelib, os.W_OK)


def _network_reachable(host: str = "pypi.org", port: int = 443, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _detect_installer() -> Optional[str]:
    """Probe an installer for THIS interpreter (C6). pip module → pip; else uv on
    PATH (uv-managed venvs have no pip module) → uv; else pipx → pipx; else None."""
    if importlib.util.find_spec("pip") is not None:
        return "pip"
    if shutil.which("uv") is not None:
        return "uv"
    if shutil.which("pipx") is not None:
        return "pipx"
    return None


def _hf_download_cmd(art: ModelArtifact, models_dir: Path) -> list[str]:
    """Prefer the `huggingface-cli` binary; fall back to `python -m huggingface_hub`
    when it is not on PATH (a venv without the console script)."""
    base = ["huggingface-cli", "download"] if shutil.which("huggingface-cli") else [
        sys.executable, "-m", "huggingface_hub", "download",
    ]
    cmd = [*base, art.ref]
    if art.include:
        cmd += ["--include", art.include]
    cmd += ["--local-dir", str(models_dir)]
    return cmd


def _read_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _write_yaml(path: Path, data: dict) -> None:
    # Through dump_config so the file keeps its schema modeline. ASCII output:
    # split policy files are read back without an explicit encoding.
    from ziro.core.settings_io import dump_config, schema_for

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        dump_config(
            data,
            schema_for(path),
            note="Managed by the ziro capability manager (F21). Hand-edits are kept.",
            allow_unicode=False,
        ),
        encoding="utf-8",
    )


def _set_dotted(data: dict, dotted: str, value: Any) -> None:
    keys = dotted.split(".")
    cur = data
    for k in keys[:-1]:
        nxt = cur.get(k)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[k] = nxt
        cur = nxt
    cur[keys[-1]] = value


def _get_dotted(data: dict, dotted: str) -> Any:
    cur: Any = data
    for k in dotted.split("."):
        if not isinstance(cur, dict) or k not in cur:
            return None
        cur = cur[k]
    return cur


def _download_url(url: str, dest: Path) -> None:
    import httpx

    with httpx.stream("GET", url, follow_redirects=True, timeout=60.0) as r:
        r.raise_for_status()
        with dest.open("wb") as f:
            for chunk in r.iter_bytes():
                f.write(chunk)
