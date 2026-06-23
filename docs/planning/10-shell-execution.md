# Shell Execution Plan

> ## ✅ STATUS: SCHEDULED — preconditions met
>
> The deferral preconditions (Tool Permission **F06**, Hooks **F01**, HITL **F02**)
> have **all shipped** and are present on this branch
> (`app/permissions/`, `app/hooks/`, F02 interrupts wired into
> [`app/graph/nodes.py`](../../app/graph/nodes.py)). F10 is therefore moved from
> *deferred* to *scheduled*.
>
> **Design intent (locked with the user):** a **Claude-Code-like** capability — the
> model can run real shell commands **on the host by default**, gated by the
> already-shipped permission system (ask/allow/deny + HITL), with a **config flip**
> that routes execution into a **secure sandboxed shell environment** instead of the
> host. This is a deliberate, signed-off increase in blast radius relative to the
> original deferred design; the trust model is the same as Claude Code's — **a human
> approves what runs.**

---

## Context

DeepAgent today has **no ability to execute shell commands**. Every tool is a
Python callable or an MCP tool dispatched through the single choke point
`make_dynamic_tool_node` ([`app/graph/nodes.py:279-`](../../app/graph/nodes.py)).
A `run_shell` tool lets the LLM author a command string that runs on the host —
the highest-blast-radius capability in the roadmap, which is why it was sequenced
last, behind the permission system.

The good news: the gate it depends on already exists. **F06 shipped with
`dangerous_default_deny=["shell:*"]` baked into `PermissionPolicy`'s defaults**
([`app/permissions/models.py:39`](../../app/permissions/models.py)) — the codebase
was pre-wired in anticipation of this feature. Registering the tool under the
`shell` namespace (qualified name `shell:run_shell`) makes it **default-deny
unless an agent explicitly allow-lists it**, for free.

### Design decisions (locked)

| # | Decision | Choice |
|---|---|---|
| 1 | Default execution target | **Host** (project root cwd), like Claude Code. Config flips to a secure sandbox. |
| 2 | Gating model | **Permission-system primary** (F06 ask/allow/deny + HITL). Optional per-agent regex allowlist; always-on hardcoded denylist backstop. |
| 3 | Sandbox backend | **Pluggable launcher prefix** (config template string). Backend-agnostic — Docker/Podman/WSL/nsjail — no hard dependency. |
| 4 | Shell interpretation | **Real shell, pipelines on** (`use_shell=true`) in host mode. Pipelines/redirects/`&&`/globs work via the configured shell. |
| 5 | Working directory | **Project root by default**, `cwd` overridable per call, optional confinement root (`confine`, off by default in host mode). |
| 6 | Tool tier | **Deferred** — discovered via `search_tools("shell")` → `load_tools(["shell:run_shell"])`. Permission gate is the real control. |

### How it relates to existing work

- **Progressive tool loading** — `run_shell` is *deferred*: never in `core_tools`;
  the model must `search_tools("shell")` → `load_tools(["shell:run_shell"])` before
  it is callable. The meta-tool `denylist` can block even *loading* it.
- **Tool Permission (F06, shipped)** — the runtime gate. Loading ≠ running. The
  inline gate in `dynamic_tool_node`
  ([`app/graph/nodes.py:411-461`](../../app/graph/nodes.py)) classifies every call
  `allow | deny | ask` on its resolved qualified name; `ask` raises the shared F02
  HITL interrupt. `shell:*` is default-deny-unless-allowlisted.
- **Hooks (F01, shipped)** — `pre_tool` audits the *intent* (command, cwd, agent,
  user); `post_tool` audits the *outcome* (exit code, bytes, duration, truncation).
  Both fire today around every tool call
  ([`app/graph/nodes.py:463-`](../../app/graph/nodes.py)).
- **Compaction** — a command can emit a megabyte of stdout. The tool's own
  `_cap_shell_output` is the first cap; `_cap_tool_text` at ingestion
  ([`app/graph/nodes.py:256-276`](../../app/graph/nodes.py)) is the second.

## Key Abstraction: `ShellGate` + pluggable executor

The tool body is dumb: it asks the gate, then hands the approved command to an
**executor**. **Every tool-local safety decision lives in a separate, testable
`ShellGate`** built once from config; the **executor** is the swap point between
host and sandbox.

```
shell_policy.yaml
   └─► ShellConfig (Pydantic)
         ├─► ShellGate.check(command, cwd) -> GateDecision(allow|deny, reason, resolved_cwd, argv)
         └─► Executor (mode-selected):
               host    : asyncio.create_subprocess_shell(command, cwd=…)        ← default
               sandbox : asyncio.create_subprocess_exec(*launcher, *argv, …)    ← config flip
                         launcher = sandbox_launcher.format(workdir=…, cwd=…, image=…)
```

**Four layers of control, in order (the same defense-in-depth, re-ranked for the
Claude-Code posture):**

```
load_tools denylist  →  F06 permission (ask+HITL)  →  ShellGate (denylist/allowlist/cwd)  →  Executor (host | sandbox)
  (can it load?)          PRIMARY GATE — human            tool-local backstop                    blast-radius mode
                          approves (Claude-Code model)
```

The **F06 permission gate is the primary control** in this design (it was the
*secondary* belt in the deferred doc). `ShellGate` is a backstop for obvious
footguns, not a security boundary. The sandbox executor is the strong containment
tier and is selected by config, not assumed.

## Architecture

No graph topology change. `run_shell` enters the **existing** deferred-discovery
and dispatch path; the permission gate and pre/post_tool hooks that wrap *every*
tool already do the gating and auditing.

```
            (deferred — NOT in core_tools, NOT auto-loaded)
search_tools("shell") ─► load_tools(["shell:run_shell"])         ← denylist may block here
                             │  (added to active_tools state)
                             ▼
  agent ──► AIMessage(tool_calls=[run_shell(command, cwd?)])
                             │
                             ▼
  dynamic_tool_node  (app/graph/nodes.py:322-)
       │
       ├─ (F06) inline permission gate ──[deny]──► error ToolMessage   ← DEFAULT for shell:*
       │   (nodes.py:411-461)            ──[ask ]──► request_permission() HITL ─► approved? ─┐
       │                                 ──[allow]─────────────────────────────────────────►│
       │                                                                                     ▼
       ├─ (F01) pre_tool hook ── logs {agent, user, thread, command, cwd, ts} ──► audit sink
       │   (nodes.py:463-475)
       │
       ▼
  run_shell tool body  (app/tools/shell.py)
       │
       ├─ ShellGate.check(command, cwd) ──[deny]──► "[blocked: <reason>]"
       │                                 ──[allow]─┐
       │                                           ▼
       ├─ Executor.run(decision):
       │     host    → create_subprocess_shell(command, cwd=resolved, env=scrubbed)
       │     sandbox → create_subprocess_exec(*launcher, *argv, cwd=…, env=scrubbed)
       │        └─ asyncio.wait_for(..., timeout_s) ──[expired]──► _kill_tree, "[timeout]"
       │
       ├─ _cap_shell_output(stdout, stderr, max_output_bytes)
       │
       ▼
  ShellResult → str ── (F01) post_tool hook logs {exit_code, bytes, dur, truncated} ──► sink
       │
       ▼
  ToolMessage(result) ──► _cap_tool_text at ingestion (nodes.py:256) ──► agent
```

Two independent size caps apply (defense in depth): the tool's own
`_cap_shell_output` (bytes, before the result leaves the tool) and the existing
`_cap_tool_text` at `ToolMessage` ingestion.

## New / changed files

```
app/tools/shell_models.py      # NEW — ShellConfig, GateDecision, ExecMode (pydantic)
app/tools/shell.py             # NEW — ShellGate, host+sandbox executors, run_shell, caps, kill-tree
app/agents/<agent_id>/shell_policy.yaml   # NEW per-agent — enabled flag + mode + matchers + limits (default: enabled:false)
app/core/config.py             # CHANGED — load_shell_config() loader (mirrors load_webfetch_config)
app/core/agent_profiles.py     # CHANGED — AgentProfile.load_shell_config() (per-file root fallback)
app/tools/bootstrap.py         # CHANGED — conditionally register run_shell under "shell" ns when enabled
app/agents/<agent_id>/permissions.yaml    # DOC/CHANGE — allow+ask recipe to opt in (no code change to F06)
app/agents/<agent_id>/hooks.yaml          # DOC/CHANGE — pre_tool+post_tool audit hooks matching shell:*
tests/test_shell.py            # NEW
docs/audit-log.md              # NEW — audit sink location + format
```

### `app/tools/shell_models.py`

```python
from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, model_validator

ExecMode = Literal["host", "sandbox"]


class ShellConfig(BaseModel):
    # Master switch. Default OFF — shell is never silently available. The mere
    # presence of shell_policy.yaml does not enable it.
    enabled: bool = False

    # Execution target.
    #   host    → run on the host machine (Claude-Code default).
    #   sandbox → run inside the configured secure shell environment.
    mode: ExecMode = "host"

    # Working directory. None → the project root (PROJECT_ROOT). A per-call `cwd`
    # is resolved against this. Confinement is OPT-IN (see `confine`).
    workdir: str | None = None

    # When True, a requested `cwd` that resolves outside `workdir` (or project root)
    # is denied. Default False in host mode (Claude-Code runs anywhere in the repo);
    # set True to lock commands inside a subtree, and it is implied/recommended for
    # sandbox mode.
    confine: bool = False

    # OPTIONAL command allowlist (regex over the raw command string). Empty list ⇒
    # allow everything that is not denied (subject to the permission gate). This is
    # the "optional allowlist" decision — NOT fail-closed like the deferred doc.
    allow: list[str] = []

    # Always-on denylist backstop (regex). The library ships hardened defaults;
    # per-agent `deny` entries are ADDED to these, never replace them.
    deny: list[str] = [
        r"\brm\b\s+-[a-z]*r",                  # rm -r / -rf
        r"\bsudo\b", r"\bsu\b",
        r"\bshutdown\b", r"\breboot\b", r"\bmkfs\b", r"\bdd\b",
        r":\(\)\s*\{",                         # fork bomb
        r">\s*/dev/sd", r"\bchmod\b\s+777",
    ]

    # Execution limits.
    timeout_s: float = 30.0
    max_output_bytes: int = 16_000             # ~4k tokens; capped again at ingestion

    # Shell interpretation. Default TRUE in host mode (real shell: pipelines,
    # redirects, &&, globbing). The permission gate + HITL is the primary control,
    # so the metacharacter surface is acceptable here (unlike the deferred doc).
    use_shell: bool = True
    shell_executable: str | None = None        # pin the interpreter (see § Cross-platform)

    # Environment hygiene: only these env vars are passed through; everything else
    # (OPENROUTER_API_KEY, DATABASE_URL, LANGFUSE_*, …) is stripped.
    env_passthrough: list[str] = ["PATH", "LANG", "LC_ALL", "HOME", "USERPROFILE", "TEMP", "TMP"]

    # Sandbox executor. A launcher template prepended to the command/argv when
    # mode=="sandbox". `{workdir}`, `{cwd}`, `{image}` are interpolated.
    # e.g. "docker run --rm --network none -v {workdir}:{workdir} -w {cwd} {image}"
    #      "wsl -e bash -lc"
    sandbox_launcher: str | None = None
    sandbox_image: str = ""                    # filled into {image}

    @model_validator(mode="after")
    def _check(self):
        if self.mode == "sandbox" and self.enabled and not self.sandbox_launcher:
            raise ValueError(
                "mode=sandbox requires a sandbox_launcher template "
                "(e.g. 'docker run --rm --network none -v {workdir}:{workdir} -w {cwd} {image}')."
            )
        return self


class GateDecision(BaseModel):
    allow: bool
    reason: str = ""
    resolved_cwd: str = ""
    argv: list[str] = []           # parsed exec vector (sandbox mode / use_shell=False)
```

Unlike the deferred doc, an empty `allow` means **allow-all subject to the
permission gate + denylist** (the "optional allowlist" decision), not deny-all.
The fail-closed safety now lives in F06 (`shell:*` default-deny) — the agent must
opt in via `permissions.yaml`.

### `app/tools/shell.py` (sketch)

```python
from __future__ import annotations

import asyncio
import os
import re
import shlex
import signal
from pathlib import Path
from typing import Annotated

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg, tool
from loguru import logger

from app.core.paths import PROJECT_ROOT
from app.tools.shell_models import GateDecision, ShellConfig


def _cap_shell_output(text: str, max_bytes: int) -> tuple[str, bool]:
    """Bound a stream's size at the SOURCE (the _cap_tool_text philosophy,
    nodes.py:256-276). Byte-based. Returns (capped_text, was_truncated)."""
    raw = text.encode("utf-8", "replace")
    if len(raw) <= max_bytes:
        return text, False
    head = raw[:max_bytes].decode("utf-8", "ignore")
    dropped = len(raw) - max_bytes
    return head + f"\n\n[...truncated {dropped} bytes: output exceeded {max_bytes}...]", True


def _scrub_env(passthrough: list[str]) -> dict:
    return {k: os.environ[k] for k in passthrough if k in os.environ}


def _kill_tree(proc) -> None:
    """Kill the process AND its children (a bare proc.kill orphans children)."""
    try:
        if os.name == "nt":
            import subprocess
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           capture_output=True)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


class ShellGate:
    """Pure decision object — no side effects. Built once from ShellConfig."""

    def __init__(self, cfg: ShellConfig):
        self._cfg = cfg
        root = Path(cfg.workdir) if cfg.workdir else PROJECT_ROOT
        self._root = root.resolve()
        self._allow = [re.compile(p) for p in cfg.allow]
        self._deny = [re.compile(p) for p in cfg.deny]

    @property
    def root(self) -> Path:
        return self._root

    def check(self, command: str, cwd: str | None) -> GateDecision:
        cfg = self._cfg
        if not cfg.enabled:
            return GateDecision(allow=False, reason="shell disabled for this agent")

        # 1) denylist backstop wins.
        for pat in self._deny:
            if pat.search(command):
                return GateDecision(allow=False, reason=f"matched deny pattern: {pat.pattern}")
        # 2) optional allowlist: empty ⇒ allow-all (gate handled by F06 + denylist).
        if self._allow and not any(p.search(command) for p in self._allow):
            return GateDecision(allow=False, reason="no allow pattern matched")

        # 3) parse to argv when we will not use a shell (sandbox/exec path).
        argv: list[str] = []
        if not cfg.use_shell or cfg.mode == "sandbox":
            try:
                argv = shlex.split(command, posix=(os.name != "nt"))
            except ValueError as exc:
                return GateDecision(allow=False, reason=f"unparseable command: {exc}")
            if not argv:
                return GateDecision(allow=False, reason="empty command")

        # 4) optional cwd confinement.
        target = (self._root / cwd).resolve() if cwd else self._root
        if cfg.confine:
            try:
                target.relative_to(self._root)
            except ValueError:
                return GateDecision(allow=False, reason=f"cwd escapes confinement root {self._root}")
        if not target.exists():
            return GateDecision(allow=False, reason=f"cwd does not exist: {target}")

        return GateDecision(allow=True, resolved_cwd=str(target), argv=argv)


def make_shell_tool(cfg: ShellConfig):
    gate = ShellGate(cfg)

    async def _spawn(decision: GateDecision, env: dict):
        kwargs = dict(cwd=decision.resolved_cwd, env=env,
                      stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        if os.name != "nt":
            kwargs["start_new_session"] = True           # own process group → killpg
        else:
            kwargs["creationflags"] = 0x00000200          # CREATE_NEW_PROCESS_GROUP

        if cfg.mode == "sandbox":
            launcher = shlex.split(
                cfg.sandbox_launcher.format(
                    workdir=gate.root, cwd=decision.resolved_cwd, image=cfg.sandbox_image
                )
            )
            return await asyncio.create_subprocess_exec(*launcher, *decision.argv, **kwargs)
        if cfg.use_shell:
            return await asyncio.create_subprocess_shell(
                decision_command, executable=cfg.shell_executable, **kwargs
            )
        return await asyncio.create_subprocess_exec(*decision.argv, **kwargs)

    @tool
    async def run_shell(
        command: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
        cwd: str | None = None,
    ) -> str:
        """Run a shell command on the host (or in the configured sandbox) and
        return its output. Gated by the permission system — most calls require
        human approval. Use for local inspection, builds, tests, and scripted tasks."""
        decision = gate.check(command, cwd)
        if not decision.allow:
            logger.warning("run_shell blocked: {} | command={!r}", decision.reason, command)
            return f"[blocked: {decision.reason}]"

        env = _scrub_env(cfg.env_passthrough)
        try:
            proc = await _spawn(decision, env)          # `decision_command` == command in host shell mode
            try:
                out, err = await asyncio.wait_for(proc.communicate(), timeout=cfg.timeout_s)
            except asyncio.TimeoutError:
                _kill_tree(proc)
                return f"[timeout: command exceeded {cfg.timeout_s}s and was killed]"
        except Exception as exc:
            logger.warning("run_shell spawn error: {}", exc)
            return f"[error: {exc}]"

        out_s, _ = _cap_shell_output(out.decode("utf-8", "replace"), cfg.max_output_bytes)
        err_s, _ = _cap_shell_output(err.decode("utf-8", "replace"), cfg.max_output_bytes)
        parts = [f"exit_code={proc.returncode}"]
        if out_s.strip():
            parts.append(f"stdout:\n{out_s}")
        if err_s.strip():
            parts.append(f"stderr:\n{err_s}")
        return "\n".join(parts)

    return run_shell
```

> The sketch elides one detail: in host `use_shell` mode the first positional to
> `create_subprocess_shell` is the raw `command`; in sandbox/exec mode it is
> `*decision.argv`. The real `_spawn` branches on that cleanly. `run_shell` is
> **async**, matching the dispatch path (`await tool.ainvoke`,
> [`nodes.py:511`](../../app/graph/nodes.py)), and takes
> `config: InjectedToolArg` like `save_memory` so it can read
> `user_id`/`agent_id`/`thread_id` for the audit hooks.

### `app/agents/<agent_id>/shell_policy.yaml`

```yaml
# DEFAULT for every agent: shell OFF. Presence of this file does not enable it.
enabled: false

# host → run on the host (Claude-Code default). sandbox → secure shell env.
mode: host

# null → project root. A per-call cwd resolves against this.
workdir: null
confine: false           # host mode: commands may run anywhere in the repo

# OPTIONAL allowlist (regex). Empty = allow-all subject to permission gate + denylist.
allow: []

# Denylist backstop (added to the shipped hardened defaults; cannot remove them).
deny: []

timeout_s: 30
max_output_bytes: 16000
use_shell: true          # real shell: pipelines, redirects, &&, globbing
shell_executable: null   # null → OS default; pin for predictable metachar semantics

env_passthrough: [PATH, LANG, LC_ALL, HOME, USERPROFILE, TEMP, TMP]

# --- secure sandbox (only used when mode: sandbox) ---
sandbox_launcher: null   # e.g. "docker run --rm --network none -v {workdir}:{workdir} -w {cwd} {image}"
sandbox_image: ""        # e.g. "python:3.12-slim"
```

A missing `shell_policy.yaml` resolves to `ShellConfig()` — `enabled: false`.
**No file ⇒ no shell.** Identical degrade-to-default pattern as
`load_webfetch_config` / `load_handoff_config`
([`app/core/config.py:155-169`](../../app/core/config.py)).

### `app/core/config.py` — loader (mirror existing pattern)

```python
def load_shell_config(path: str | Path | None = None):
    """Load shell_policy.yaml → ShellConfig. Missing file → ShellConfig()
    (enabled=False). Mirrors load_webfetch_config / load_handoff_config."""
    from app.tools.shell_models import ShellConfig

    path = Path(path) if path is not None else Path("shell_policy.yaml")
    if not path.exists():
        return ShellConfig()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    return ShellConfig(**data)
```

### `app/core/agent_profiles.py` — `AgentProfile.load_shell_config()`

One-line addition beside the other loaders
([`app/core/agent_profiles.py:174-177`](../../app/core/agent_profiles.py)):

```python
def load_shell_config(self) -> "ShellConfig":
    from app.core.config import load_shell_config
    return load_shell_config(self._resolve("shell_policy.yaml"))
```

### `app/tools/bootstrap.py` — conditional registration under `shell`

`run_shell` is registered **only** when the resolved profile enables it, under the
`shell` namespace so its qualified name is `shell:run_shell` — the natural key for
F06's shipped `dangerous_default_deny=["shell:*"]`. Mirrors the webfetch/handoff
registration already in `build_local_registry`
([`app/tools/bootstrap.py:43-54`](../../app/tools/bootstrap.py)):

```python
# F10 Shell: registered ONLY when the agent's policy enables it. Off by default,
# so the tool is not even discoverable (search_tools won't surface it). Under the
# "shell" namespace → qualified name "shell:run_shell" (F06 default-deny key).
scfg = profile.load_shell_config() if profile is not None else load_shell_config()
if scfg.enabled:
    from app.tools.shell import make_shell_tool

    registry.register(make_shell_tool(scfg), "shell")
    logger.warning(
        "run_shell REGISTERED for agent '%s' (mode=%s). Ensure permissions.yaml "
        "allow+ask gates shell:run_shell.", getattr(profile, "agent_id", "?"), scfg.mode,
    )
```

`build_graph` already threads `profile` into `build_local_registry`, and
`main.py` / `chat_once.py` build the registry from the selected profile — the same
wiring webfetch and handoff use. No new wiring pattern.

## Opting in — the permission recipe (Claude-Code "ask")

Because `shell:*` is dangerous-default-deny in F06
([`policy.py:44-50`](../../app/permissions/policy.py)), an agent that wants shell
edits its `permissions.yaml`. The 7-step precedence is `deny > ask > allow`, and
the dangerous-default-deny is only lifted by an explicit `allow` entry. So:

```yaml
# app/agents/<id>/permissions.yaml
enabled: true
allow: ["shell:run_shell"]   # lifts the shell:* dangerous-default-deny (step 2)
ask:   ["shell:run_shell"]   # ask > allow → prompts for approval every time (step 5)
```

- **Ask every time (recommended):** `allow` + `ask` as above. Each call raises the
  F02 HITL interrupt ([`nodes.py:433-461`](../../app/graph/nodes.py)); the human
  approves `once` / `thread` / `always`. An `allow_always` grant is remembered in
  the durable store and skips future prompts.
- **Allow freely (trusted/dev):** `allow: ["shell:run_shell"]` only (no `ask`).
  Runs without prompting — still subject to `ShellGate`'s denylist backstop.
- **Hard off (default):** no `allow` entry ⇒ `shell:*` stays default-deny ⇒ a clean
  error `ToolMessage`, no process spawned.

`chat_once` auto-denies at an `ask` interrupt (fail-closed) so single-shot runs
never hang.

## Audit (F01 hooks)

Every invocation is audited via the already-firing `pre_tool` / `post_tool` hooks.
Add audit hooks to the agent's `hooks.yaml` matching `shell:*`:

```yaml
# app/agents/<id>/hooks.yaml
hooks:
  - name: shell-audit-intent
    event: pre_tool
    matcher: "shell:*"
    python: "app.tools.shell_audit:log_intent"
  - name: shell-audit-outcome
    event: post_tool
    matcher: "shell:*"
    python: "app.tools.shell_audit:log_outcome"
```

- **Dev (no `DATABASE_URL`):** structured JSON lines via loguru to
  `./data/audit/shell-audit.jsonl`. `pre_tool` logs
  `{ts, user_id, agent_id, thread_id, tool_call_id, command, cwd}`; `post_tool`
  logs `{tool_call_id, exit_code, bytes_out, bytes_err, duration_ms, truncated}`.
- **Prod (`DATABASE_URL` set):** the same hook also writes an append-only
  `tool_audit` row so the trail survives restarts and is queryable.
- A `deny` / `timeout` / `blocked` outcome is logged with the same fidelity as a
  success — denied attempts are the most security-relevant records.

`docs/audit-log.md` documents the sink + schema.

## Integration points (exact file:line refs)

| Where | File:line (current) | Change |
|---|---|---|
| Tool dispatch (async `ainvoke`) | [`app/graph/nodes.py:511`](../../app/graph/nodes.py) | **No change.** `run_shell` is async; the path already `await`s. |
| F06 permission gate (inline) | [`app/graph/nodes.py:411-461`](../../app/graph/nodes.py) | **No code change.** `shell:run_shell` classified `deny`/`ask`/`allow`; `shell:*` default-deny already shipped. |
| Dangerous default-deny | [`app/permissions/models.py:39`](../../app/permissions/models.py) | **No change.** `dangerous_default_deny=["shell:*"]` already the default. |
| pre/post_tool audit hooks | [`app/graph/nodes.py:463-`](../../app/graph/nodes.py) | **No code change.** Add `hooks.yaml` entries matching `shell:*`. |
| Output ingestion cap | [`app/graph/nodes.py:256-276`](../../app/graph/nodes.py) (`_cap_tool_text`) | **No change.** Second-layer cap on the `ToolMessage`. |
| Local tool registration | [`app/tools/bootstrap.py:43-54`](../../app/tools/bootstrap.py) | Conditional `make_shell_tool` registration under `shell` ns when `profile.load_shell_config().enabled`. |
| Config loader | [`app/core/config.py:155-169`](../../app/core/config.py) | Add `load_shell_config()` beside `load_webfetch_config`. |
| Profile loader | [`app/core/agent_profiles.py:174-177`](../../app/core/agent_profiles.py) | Add `load_shell_config()` with per-file root fallback. |
| Deferred-load denylist | [`app/tools/meta_tools.py`](../../app/tools/meta_tools.py) | Optionally add `shell:run_shell` to a profile's `tool_policy.denylist` to block even *loading*. |

## Dependencies

| Dep | Type | Why |
|---|---|---|
| **F06 — Tool Permission** | **Hard. SHIPPED.** | The primary runtime gate. `shell:*` default-deny + ask/allow/deny + HITL. Present in `app/permissions/`. |
| **F01 — Hooks Framework** | **Hard (audit). SHIPPED.** | `pre_tool` / `post_tool` audit. Present in `app/hooks/`, firing around every call. |
| **F02 — HITL plumbing** | Transitive (via F06). **SHIPPED.** | The `ask` path raises `request_permission` ([`app/graph/interrupts.py`](../../app/graph/interrupts.py)). |
| Python stdlib `asyncio.subprocess`, `shlex`, `re`, `signal` | Library | No new third-party dependency. |
| Sandbox runtime (Docker / Podman / WSL / nsjail) | **Operator-provided, optional** | Only when `mode: sandbox`. Invoked via `sandbox_launcher` — no Python dependency; the operator installs the runtime. |

No new entry in `pyproject.toml`. The sandbox runtime is an external,
operator-supplied binary referenced by config string.

## Security model & risks

**Threat model.** The adversary is the model's own output, possibly steered by a
prompt-injection in RAG docs, tool results, or user text. In this Claude-Code-like
posture the **human-in-the-loop approval is the primary boundary** — the same
trust model Claude Code itself uses. Host mode therefore carries **real host blast
radius by design**; this is the accepted trade for a genuinely useful shell.

### Layers, re-ranked for this posture

| # | Layer | Bypasses if… | Role |
|---|---|---|---|
| 1 | **Not loaded** — deferred + meta denylist | model never loads it | weak (model-controllable) |
| 2 | **F06 permission + HITL** | allow-listed without `ask`; human rubber-stamps | **PRIMARY — human approves** |
| 3 | **`ShellGate` denylist/allowlist/cwd** | regex bypass; allow-all + no denylist hit | backstop (footgun guard) |
| 4 | **Sandbox executor** | sandbox escape; `mode: host` | **strong, opt-in** (config flip) |

### Mitigations that always apply (host or sandbox)

- **Default-deny to load.** `shell:*` is F06 dangerous-default-deny; an agent must
  explicitly `allow`-list `shell:run_shell` to use it at all.
- **HITL approval.** With the recommended `allow`+`ask` recipe, every command is
  human-approved before it runs (`once`/`thread`/`always` scopes).
- **Denylist backstop.** `rm -rf`, `sudo`/`su`, `dd`, `mkfs`, `shutdown`/`reboot`,
  `chmod 777`, fork bombs — shipped, non-removable, added to per-agent `deny`.
- **Timeout + process-tree kill.** `wait_for(timeout_s)`; on expiry the whole tree
  is killed (POSIX `killpg`, Windows `taskkill /T /F`) — no orphans.
- **Output cap, twice.** `_cap_shell_output` at the source + `_cap_tool_text` at
  ingestion — no context-window DoS from a chatty command.
- **Environment scrubbing.** Only `env_passthrough` vars reach the child; secrets
  (`OPENROUTER_API_KEY`, `DATABASE_URL`, `LANGFUSE_*`) are **not** inherited — an
  `env`/`printenv` cannot exfiltrate them.
- **Audit, always.** `pre_tool` (intent) + `post_tool` (outcome) on every call,
  including `deny`/`timeout`/`blocked`.

### The secure sandbox tier (the config flip)

`mode: sandbox` swaps the *executor* behind the unchanged `GateDecision`:
`create_subprocess_shell(command)` becomes
`create_subprocess_exec(*launcher, *argv)` where `launcher` is the operator's
`sandbox_launcher` template. Recommended templates:

- **Container:** `docker run --rm --network none -v {workdir}:{workdir} -w {cwd}
  --read-only --pids-limit 256 --memory 512m --cpus 1 --cap-drop ALL {image}` —
  strongest portable option (needs Docker/Podman; on Windows, Docker Desktop).
- **WSL2:** `wsl -e bash -lc` — POSIX isolation from the Windows host FS, lighter
  than a container, weaker isolation.
- **nsjail/bubblewrap (Linux):** namespace + seccomp jail.

The gate, audit hooks, and tool body are unchanged across the swap — only the
*executor* differs. Setting `confine: true` is recommended in sandbox mode.

### Residual risks (documented, accepted with the Claude-Code posture)

- **Host blast radius in `mode: host`.** By design. Mitigated by HITL approval, not
  containment. Operators wanting containment set `mode: sandbox`.
- **Approval fatigue.** Blanket `allow_always` on `shell:run_shell` removes the
  human gate. Prefer `thread`-scoped grants; reserve `always` for trusted contexts.
- **Regex denylist defeat / argument injection** (`find -exec`, interpreter abuse):
  the backstop is best-effort. Real containment is `mode: sandbox`.
- **Cross-platform metachar asymmetry:** a deny regex tuned for POSIX may miss a
  PowerShell equivalent — pin `shell_executable` so the denylist targets a known
  shell (§ Cross-platform).
- **TOCTOU on cwd** (when `confine: true`): dir checked then used; keep the
  confinement root agent-owned.

## Cross-platform shell invocation (Windows + Bash)

This project runs on **Windows (PowerShell primary)** and a **Bash tool** (Git
Bash / POSIX `sh`). `run_shell` must behave predictably on both.

- **Pin the interpreter when `use_shell=true`.** Do not rely on the OS default
  (`cmd.exe` vs `/bin/sh`) — different metacharacter semantics mean a denylist
  tuned for one shell is blind to the other. Set `shell_executable`, e.g.
  `C:\Program Files\Git\bin\bash.exe` (POSIX `sh` on Windows) or `pwsh`. The config
  documents which shell its denylist targets.
- **Exec mode (`use_shell=false` / sandbox) is OS-agnostic** for the common case:
  `shlex.split(command, posix=(os.name != "nt"))` → `create_subprocess_exec`.
- **Process-tree kill differs by OS.** POSIX: `start_new_session=True` then
  `os.killpg(os.getpgid(pid), SIGKILL)`. Windows: `CREATE_NEW_PROCESS_GROUP` then
  `taskkill /T /F /PID`.
- **Path confinement is case-insensitive on Windows.** `relative_to` after
  `.resolve()` handles drive letters and `..`; traversal deny patterns should cover
  backslashes too.

## Acceptance criteria

1. **Default off.** With no `shell_policy.yaml` (or `enabled:false`), `run_shell`
   is not registered, not discoverable, not loadable. A fresh agent cannot run any
   command.
2. **Permission-gated.** With shell enabled and the `allow`+`ask` recipe, a command
   raises the HITL interrupt and runs **only** after approval; without an `allow`
   entry, `shell:*` default-deny returns a clean error `ToolMessage`.
3. **Host execution.** In `mode: host`, an approved command runs on the host with
   cwd at the project root (or the per-call `cwd`), real shell semantics
   (pipelines/redirects work).
4. **Sandbox execution.** In `mode: sandbox`, the same approved command runs via
   the `sandbox_launcher` (verified with a stub launcher in tests); the gate, audit,
   and tool body are unchanged.
5. **Timeout-bounded.** A command exceeding `timeout_s` is killed (tree) and returns
   `[timeout: …]`; no orphaned child survives.
6. **Size-bounded.** Output over `max_output_bytes` is truncated with a visible
   marker at the source and capped again at ingestion.
7. **Denylist backstop.** A command matching a shipped/agent deny pattern is blocked
   before any process spawns, even when the permission gate would allow it.
8. **Confinement (opt-in).** With `confine:true`, a `cwd` resolving outside the root
   is denied; `..`/symlink traversal rejected.
9. **Fully audited.** Every invocation — allow, deny, timeout, error — produces an
   audit record (intent + outcome) at the defined sink.
10. **Secrets not leaked.** `env`/`printenv` shows only `env_passthrough` vars; no
    `OPENROUTER_API_KEY`/`DATABASE_URL` in the child env.
11. **Cross-platform.** The same approved command works on Windows and POSIX; the
    process-tree kill works on each.
12. **No regression.** `mypy .` clean; with shell disabled (default) the graph, tool
    dispatch, and all existing tests behave identically — zero overhead.

## Testing

All gate tests run **without spawning a real process** (test `ShellGate.check`
directly), so they are deterministic and CI-safe.

- **Gate unit:** denylist wins; empty allow ⇒ allow-all; non-empty allow with no
  match ⇒ deny; argv parse failure denied; `confine:true` cwd-outside denied;
  `..` traversal denied; non-existent cwd denied; `enabled:false` always denies.
- **Config validator:** `mode:sandbox` + `enabled` without `sandbox_launcher`
  raises; missing file → `ShellConfig(enabled=False)`.
- **Output cap:** `_cap_shell_output` truncates at byte boundary with marker;
  under-limit unchanged + `was_truncated=False`.
- **Tool body (benign command, temp dir, gated to allow):** exit code captured;
  stdout/stderr rendered; timeout path kills and returns `[timeout]` (sub-second
  `timeout_s` + a sleep); spawn-error path returns `[error: …]`.
- **Sandbox executor:** a stub `sandbox_launcher` (e.g. an echo wrapper) verifies
  the launcher prefix is prepended to argv and the result flows back.
- **Env scrub:** child env excludes a sentinel secret set in the parent.
- **Registration:** `build_local_registry(store, profile)` registers
  `shell:run_shell` iff `shell_policy.yaml.enabled`; absent/false ⇒ not in
  `registry.all_descriptors()`.
- **Permission integration (F06):** `shell:run_shell` default-denies with no
  `allow`; `allow`+`ask` interrupts; approval runs; `allow_always` skips the next
  prompt.
- **Audit integration (F01):** `pre_tool`/`post_tool` records written for allow,
  deny, and timeout outcomes.
- **Cross-platform:** parametrize the benign-command test for `os.name in {"nt",
  "posix"}`; assert process-tree kill on each.
- **Verification gate:** `mypy .` + the suite; a manual smoke on **both** Windows
  and a POSIX shell; security review of the shipped deny defaults + env scrub.

## Phased task checklist

- [ ] **Phase 1 — Gate + models + loaders (offline, no process needed).**
  - [ ] `app/tools/shell_models.py` — `ShellConfig`, `GateDecision`, `ExecMode`,
        validator (sandbox needs launcher).
  - [ ] `app/tools/shell.py` — `ShellGate`, `_cap_shell_output`, `_scrub_env`,
        `_kill_tree` (host path only this phase).
  - [ ] `app/core/config.py` — `load_shell_config()`.
  - [ ] `app/core/agent_profiles.py` — `AgentProfile.load_shell_config()`.
  - [ ] `app/agents/<agent_id>/shell_policy.yaml` — `enabled:false` default for
        every agent.
  - [ ] `tests/test_shell.py` — gate + validator + cap + env-scrub unit suite.

- [ ] **Phase 2 — Host executor + registration + permission wiring.**
  - [ ] `app/tools/shell.py` — `make_shell_tool` async, host executor
        (`create_subprocess_shell`).
  - [ ] `app/tools/bootstrap.py` — conditional registration under `shell` ns via
        `profile.load_shell_config().enabled`.
  - [ ] Document the `allow`+`ask` recipe in a shipped agent's `permissions.yaml`
        (e.g. `researcher`) as the reference opt-in.
  - [ ] Permission integration tests (default-deny, `allow`+`ask`→approve,
        allow-always).
  - [ ] Tool-body tests (exit code, stdout/stderr, timeout, spawn error).

- [ ] **Phase 3 — Audit + cross-platform hardening.**
  - [ ] `app/tools/shell_audit.py` — `log_intent` (pre_tool) / `log_outcome`
        (post_tool); sink `./data/audit/shell-audit.jsonl` (dev) + `tool_audit`
        table (prod); `docs/audit-log.md`.
  - [ ] `hooks.yaml` audit entries matching `shell:*`.
  - [ ] Cross-platform `_kill_tree` (POSIX killpg / Windows `taskkill /T`);
        `os.name`-aware `shlex`; Windows path-traversal deny patterns.
  - [ ] Manual smoke on Windows **and** POSIX; Langfuse span per call.
  - [ ] Security review of shipped deny defaults + env scrub.

- [ ] **Phase 4 — Secure sandbox executor (config flip).**
  - [ ] `app/tools/shell.py` — sandbox path: prepend `sandbox_launcher` template
        (`{workdir}`/`{cwd}`/`{image}` interpolation) to argv via
        `create_subprocess_exec`.
  - [ ] Sandbox executor tests with a stub launcher; one real Docker/WSL smoke
        documented (operator-run, not CI-gated).
  - [ ] Document recommended launcher templates (container hardening flags, WSL,
        nsjail) in `docs/audit-log.md` / the policy file comments.
  - [ ] Re-run the acceptance suite in `mode: sandbox` with the stub launcher.
```
