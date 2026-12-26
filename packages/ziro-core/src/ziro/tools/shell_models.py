"""Policy + decision models for the F10 ``run_shell`` tool.

``ShellConfig`` is loaded from a per-agent ``shell_policy.yaml`` (mirrors
``WebFetchConfig`` / ``HandoffConfig``). A missing file yields ``ShellConfig()`` —
``enabled=False`` — so shell is never silently available. ``GateDecision`` is the
pure verdict produced by ``ShellGate.check`` (``ziro/tools/shell.py``): it carries
the resolved cwd and the parsed argv (for the sandbox / exec path).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator
from pydantic.json_schema import SkipJsonSchema

from ziro.core.background import BackgroundMode
from ziro.sandbox.config import SandboxConfig

ExecMode = Literal["host", "sandbox"]
Interpreter = Literal["bash", "host"]
SessionMode = Literal["oneshot", "persistent"]

# Shipped hardened denylist (regex). NON-REMOVABLE: per-agent ``deny`` entries are
# ADDED to these via ``ShellConfig.effective_deny`` — an agent can extend the
# backstop but never weaken it.
DEFAULT_DENY: list[str] = [
    r"\brm\b\s+-[a-z]*r",  # rm -r / -rf
    r"\bsudo\b",
    r"\bsu\b",
    r"\bshutdown\b",
    r"\breboot\b",
    r"\bmkfs\b",
    r"\bdd\b",
    r":\(\)\s*\{",  # fork bomb
    r">\s*/dev/sd",
    r"\bchmod\b\s+777",
]


class ShellConfig(BaseModel):
    # Master switch. Default OFF — the mere presence of shell_policy.yaml does not
    # enable it; an operator must set enabled:true AND allow-list shell:run_shell.
    enabled: bool = False

    # Execution target.
    #   host    → run on the host machine (Claude-Code default).
    #   sandbox → run inside the configured secure shell environment.
    mode: ExecMode = "host"

    # Working directory. None → the workspace root (WORKSPACE_ROOT). A per-call ``cwd``
    # resolves against this. Confinement is OPT-IN (see ``confine``).
    workdir: str | None = None

    # When True, a requested ``cwd`` resolving outside ``workdir`` (or project root)
    # is denied. Default False in host mode (Claude-Code runs anywhere in the repo);
    # recommended True for sandbox mode.
    confine: bool = False

    # OPTIONAL command allowlist (regex over the raw command string). Empty list ⇒
    # allow everything not denied (subject to the F06 permission gate). NOT
    # fail-closed — the fail-closed safety lives in F06 (shell:* default-deny).
    allow: list[str] = []

    # Per-agent denylist EXTENSIONS (regex). These are ADDED to ``DEFAULT_DENY``
    # (see ``effective_deny``); the shipped defaults can never be removed.
    deny: list[str] = []

    # Execution limits.
    # 120s matches Claude Code's Bash default. It was 30s when a timeout DESTROYED
    # the work; now that a timeout escalates to a handle, a short budget only buys
    # extra poll round-trips.
    timeout_s: float = 120.0
    max_output_bytes: int = 16_000  # ~4k tokens; capped again at ingestion

    # Foreground/background routing. "auto" honors the model's `background` param;
    # "always" and "never" override it. See ziro/core/background.py.
    background: BackgroundMode = "auto"
    # Cap on concurrently DETACHED shells per thread. A run being awaited inline
    # does not count, so inline work never consumes the background budget.
    max_background: int = 4

    # Durable background shells (opt-in). Off ⇒ today's in-memory registry +
    # kill-on-exit, byte-identical. On ⇒ a detached run's output is file-backed and
    # its handle is mirrored to the store, so a shell survives a ziro restart and is
    # reattached (queried/killed) on the next session — with a psutil PID-reuse
    # guard. See docs/superpowers/specs/2026-07-24-durable-background-shells-design.md.
    persist_background: bool = False
    bg_shell_ttl_hours: int = 24  # GC bound for a tracked still-running orphan

    # F27 Bash parity. "bash" → run the command through bash on EVERY OS via
    # `create_subprocess_exec(<bash>, "-lc", command)` (Git Bash / WSL located on
    # Windows), so quoting, heredocs, and `$'…'` behave identically everywhere —
    # the Claude-Code contract. "host" → legacy behavior below (host default shell
    # via create_subprocess_shell; cmd.exe on Windows, /bin/sh on POSIX).
    interpreter: Interpreter = "bash"
    # Optional explicit path to bash (overrides auto-location). Only consulted when
    # interpreter=="bash".
    bash_path: str | None = None

    # F27 Phase 4. "oneshot" → a fresh bash process per call (default; hermetic).
    # "persistent" → one long-lived `bash -li` per thread_id, fed commands over
    # stdin and read back to a unique sentinel, so `cd`, exported vars, and
    # `source .venv/bin/activate` survive across calls (Claude-Code parity) and
    # state setup is not re-paid every call. Only honored for interpreter=="bash"
    # + mode=="host"; every other combination falls back to oneshot. The session is
    # bound per thread, killed on timeout / thread switch, never shared across
    # threads. stdout+stderr are merged in this mode (the sentinel rides one stream).
    session: SessionMode = "oneshot"

    # Shell interpretation for interpreter=="host" ONLY. Default TRUE (real shell:
    # pipelines, redirects, &&, globbing). The permission gate + HITL is the primary
    # control. Ignored when interpreter=="bash" (bash always interprets).
    use_shell: bool = True
    shell_executable: str | None = None  # host mode: pin the interpreter

    # Environment hygiene: only these env vars reach the child; everything else
    # (OPENROUTER_API_KEY, DATABASE_URL, LANGFUSE_*, …) is stripped.
    env_passthrough: list[str] = [
        "PATH",
        "LANG",
        "LC_ALL",
        "HOME",
        "USERPROFILE",
        "TEMP",
        "TMP",
        "SYSTEMROOT",  # Windows: many tools (cmd, python) need this to run
        "ZIRO_SCRATCH",  # thread's scratch dir (set by make_shell_tool, not the host env)
    ]
    # F57 item 8: secret names whose values (from the secret store) every run_shell child gets.
    # Empty by default: a command never sees a key unless the agent's own config grants it.
    secrets: list[str] = []

    # Sandbox executor. A launcher template prepended to argv when mode=="sandbox".
    # {workdir}, {cwd}, {image}, {scratch} are interpolated ({scratch} is the
    # thread's scratch dir — see ``ziro.core.paths.resolve_scratch_dir``; it is
    # "" when no thread_id is available, e.g. a headless one-off call). e.g.
    #   "docker run --rm --network none -v {workdir}:{workdir} -w {cwd} {image}"
    #   "docker run --rm --network none -v {workdir}:/work -v {scratch}:/scratch -w /work {image}"
    #   "wsl -e bash -lc"
    sandbox_launcher: str | None = None
    sandbox_image: str = ""  # filled into {image}

    # F53. The resolved ``sandbox:`` section: attached by the loader, never read
    # from ``shell:`` (a ``sandbox`` key there is ignored). Excluded from dumps and
    # from the published shell schema: the section is the only source.
    sandbox: SkipJsonSchema[SandboxConfig] = Field(default_factory=SandboxConfig, exclude=True)

    @property
    def effective_deny(self) -> list[str]:
        """Shipped hardened defaults + per-agent extensions (de-duplicated)."""
        seen: dict[str, None] = {}
        for pat in [*DEFAULT_DENY, *self.deny]:
            seen.setdefault(pat, None)
        return list(seen)

    @model_validator(mode="after")
    def _check(self) -> "ShellConfig":
        # The launcher is one backend's requirement, not sandbox mode's: a
        # ``backend: null`` config without a launcher resolves to ``srt``.
        if (
            self.mode == "sandbox"
            and self.enabled
            and self.sandbox.backend == "template"
            and not self.sandbox_launcher
        ):
            raise ValueError(
                "sandbox.backend=template requires a sandbox_launcher template "
                "(e.g. 'docker run --rm --network none -v {workdir}:{workdir} "
                "-w {cwd} {image}')."
            )
        return self


class GateDecision(BaseModel):
    allow: bool
    reason: str = ""
    resolved_cwd: str = ""
    argv: list[str] = []  # parsed exec vector (sandbox mode / use_shell=False)
