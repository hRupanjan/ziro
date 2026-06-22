# Shell Execution Plan

> ## 🛑 STATUS: DEFERRED / NOT SCHEDULED — reference only
>
> **This feature is explicitly dropped for now** (locked decision; see
> [`README.md`](README.md) and [`../../ROADMAP.md`](../../ROADMAP.md) F10).
> **Do not start implementation.** This document is written in full so the design
> is ready the day it is revisited — it is *not* a green light.
>
> **Do not begin until ALL of the following hold:**
> 1. The **Tool Permission system (plan [06](06-tool-permission-system.md))** has
>    shipped and been **proven in production** — `ask`/`deny`/`allow-always` paths
>    exercised on real traffic, not just unit-tested.
> 2. The **Hooks framework (plan [01](01-hooks-framework.md))** is in place so every
>    invocation is audited via `pre_tool`/`post_tool`.
> 3. A decision has been taken on the **sandbox tier**. The light in-process gate
>    described here (cwd confinement + matcher + timeout + output cap) is the
>    *minimum* and is **explicitly not considered sufficient on its own** for a
>    network-reachable deployment. The strong option — a **container/jail sandbox**
>    (§ Security model) — should precede actual scheduling. Shipping shell behind
>    only the light gate is a conscious, signed-off risk acceptance, never a default.
>
> Until then: `run_shell` is **not registered**, **not in any agent's tool policy**,
> and **default-deny** in every `permissions.yaml`. The crux of this entire feature
> is the security gate; the tool itself is ~80 lines. Treat the § *Security model &
> risks* section as the real deliverable.

---

## Context

DeepAgent today has **no ability to execute shell commands**, by design. Every
tool is a Python callable or an MCP tool dispatched through the single choke point
`make_dynamic_tool_node` ([`app/graph/nodes.py:217-302`](../../app/graph/nodes.py)).
The closest thing to "running something" is an MCP `stdio` server the operator
configured deliberately — never an arbitrary command the *model* chose.

A `run_shell` tool changes that risk class entirely: it lets the LLM author a
command string that runs on the host. This is the highest-blast-radius capability
in the roadmap, which is exactly why it is sequenced **last, behind the permission
system**, and why it is currently deferred. The implementation is small; the
*safety envelope* around it is the whole job.

The roadmap card (F10) is intentionally terse:

> A tool that runs shell commands, strictly gated by the permission system and
> hooks… It registers like any local tool but defaults to `ask`/deny in
> permissions… async subprocess with timeout, output-size cap (reuse the
> `_cap_tool_text` philosophy), working-directory confinement, and an allow/deny
> command matcher… default-deny; require explicit per-agent enablement plus
> approval; hooks log every invocation.

This plan expands that into concrete files, wiring, and — most importantly — a
defense-in-depth security model.

### How it relates to existing work

- **Progressive tool loading** ([`progressive-tool-loading.md`](../progressive-tool-loading.md)):
  `run_shell` is a *deferred* tool. It is never in `core_tools`; the model must
  `search_tools("shell")` → `load_tools(["local:run_shell"])` before it is even
  callable — and the meta-tool `denylist`
  ([`app/tools/meta_tools.py:41,73-74`](../../app/tools/meta_tools.py)) can block
  even *loading* it.
- **Tool Permission (06)**: the actual gate. Loading ≠ running. Even an active
  `run_shell` must pass a `pre_tool` permission check that is **default-deny** for
  the `shell` capability.
- **Hooks (01)**: `pre_tool` audits the *intent* (command, cwd, agent, user);
  `post_tool` audits the *outcome* (exit code, bytes, duration, truncation).
- **Compaction** ([`chat-compression.md`](../chat-compression.md)): a shell command
  can emit a megabyte of stdout. The output-size cap here is the first line of the
  same defense `_cap_tool_text` provides at `ToolMessage` ingestion
  ([`app/graph/nodes.py:173-193`](../../app/graph/nodes.py)).

## Key Abstraction: `ShellGate`

The tool body itself is dumb — it spawns a subprocess and returns text. **Every
safety decision lives in a separate, testable `ShellGate`** built once from
config, so the gate logic is unit-testable without ever spawning a process, and
the dispatch path can short-circuit before any side effect.

```
shell_policy.yaml
    └─► ShellConfig (Pydantic)
            └─► ShellGate.check(command, cwd) -> GateDecision(allow|deny, reason, resolved_cwd, argv)
                    └─► run_shell tool  ── (only on allow) ──► asyncio.create_subprocess_exec(...)
                                                                    └─► ShellResult (capped, timed)
```

The gate answers, **before** any process is spawned:
1. Is shell enabled for *this* agent at all? (default **no**)
2. Does the command match the **allow** matcher and *not* the **deny** matcher?
3. Does it parse to an `argv` we are willing to exec (no shell metacharacters
   unless `shell=true` is explicitly, dangerously enabled)?
4. Does the resolved working directory stay **inside** the confinement root?

Only an `allow` `GateDecision` reaches the subprocess. This mirrors the
`GuardrailEvaluator` shape ([`guardrails.md`](../guardrails.md) — a pure decision
object the node consumes) and the permission `pre_tool` hook shape from plan 06.

**Layering — the gate is the second of four checks, not the only one:**

```
load_tools denylist  →  permission pre_tool (06)  →  ShellGate.check  →  sandbox (container/jail)
  (can it be loaded?)     (allow|deny|ask + HITL)     (cwd/matcher/argv)    (blast-radius containment)
```

The `ShellGate` is the *tool-local* check. It is **not** a substitute for the
permission gate (06) or the sandbox — it is the innermost in-process belt, and the
weakest of the four for a determined adversary. Never let the gate be the only
thing standing between the model and the host.

## Architecture

No graph topology change. `run_shell` enters the **existing** deferred-discovery
and dispatch path; the new logic is entirely inside the tool body plus the
permission/hook checks that wrap *every* tool in plan 06.

```
                 (deferred — NOT in core_tools, NOT auto-loaded)
search_tools("shell") ─► load_tools(["local:run_shell"])         ← denylist may block here
                              │  (added to active_tools state)
                              ▼
   agent decides ──► AIMessage(tool_calls=[run_shell(cmd, cwd?)])
                              │
                              ▼
   make_dynamic_tool_node  (app/graph/nodes.py:217-302)
        │
        ├─ (06) pre_tool permission hook ──[deny]──► ToolMessage(error)   ← DEFAULT for shell
        │                                  ──[ask ]──► HITL interrupt ──► human approves? ──┐
        │                                  ──[allow]──────────────────────────────────────►│
        │                                                                                   ▼
        ├─ (01) pre_tool audit hook  ── logs {agent, user, command, cwd, ts} ──► audit sink
        │
        ▼
   run_shell tool body
        │
        ├─ ShellGate.check(command, cwd) ──[deny]──► return "[blocked: <reason>]"
        │                                  ──[allow]─┐
        │                                            ▼
        ├─ asyncio.create_subprocess_exec(*argv, cwd=resolved, env=scrubbed,
        │                                  stdout=PIPE, stderr=PIPE)
        │        └─ asyncio.wait_for(..., timeout) ──[expired]──► kill tree, "[timeout]"
        │
        ├─ _cap_shell_output(stdout, stderr, max_bytes)   ← _cap_tool_text philosophy
        │
        ▼
   ShellResult → str  ── (01) post_tool audit hook logs {exit_code, bytes, dur, truncated} ──► sink
        │
        ▼
   ToolMessage(result)  ──► _cap_tool_text again at ingestion (nodes.py:295) ──► agent
```

Two independent size caps apply (defense in depth): the tool's own
`_cap_shell_output` (bytes, before the result ever leaves the tool) and the
existing `_cap_tool_text` at `ToolMessage` ingestion
([`app/graph/nodes.py:295`](../../app/graph/nodes.py)). A runaway `find /` can't
balloon the context window even if the inner cap were misconfigured.

## New / changed files

```
app/tools/shell.py            # NEW — ShellGate, run_shell tool, ShellResult, output cap
app/tools/shell_models.py     # NEW — ShellConfig, GateDecision (pydantic)
app/agents/<agent_id>/shell_policy.yaml   # NEW per-agent — enabled flag + matchers + limits (default: enabled:false)
app/core/config.py            # CHANGED — load_shell_config() loader (mirrors load_tool_policy)
app/core/agent_profiles.py    # CHANGED — AgentProfile.load_shell_config() (per-file root fallback)
app/tools/bootstrap.py        # CHANGED — conditionally register run_shell when shell enabled for the agent
permissions.yaml (06)         # CHANGED — default-deny `local:run_shell` / `shell` capability
hooks.yaml (01)               # CHANGED — pre_tool + post_tool audit hooks matching run_shell
app/agents/<agent_id>/tool_policy.yaml    # CHANGED only on explicit opt-in (NOT default)
tests/test_shell.py           # NEW
docs/audit-log.md             # NEW (or section) — audit sink location + format
```

### `app/tools/shell_models.py`

```python
from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, model_validator


class ShellConfig(BaseModel):
    # Master switch. Default OFF — shell is never silently available.
    enabled: bool = False

    # Confinement root. Commands run with cwd inside this dir; a requested cwd
    # that resolves outside it is denied. Relative → resolved against project data dir.
    workdir: str = "./data/shell"

    # Command matchers (regex, matched against the raw command string).
    # allow is an allowlist: a command must match at least one allow pattern.
    # deny is a denylist: a command matching any deny pattern is rejected even if allowed.
    # deny wins over allow.
    allow: list[str] = []                      # empty allow = allow NOTHING (fail closed)
    deny: list[str] = [                        # always-on dangerous defaults
        r"\brm\b\s+-[a-z]*r",                  # rm -r / -rf
        r"\bsudo\b", r"\bsu\b",
        r"\bshutdown\b", r"\breboot\b", r"\bmkfs\b", r"\bdd\b",
        r":\(\)\s*\{",                         # fork bomb
        r"\bcurl\b", r"\bwget\b",              # network egress (default deny)
        r"\bnc\b", r"\bncat\b", r"\bssh\b", r"\bscp\b",
        r">\s*/dev/sd", r"\bchmod\b\s+777",
        r"\$\(", r"`",                         # command substitution
    ]

    # Execution limits.
    timeout_s: float = 20.0
    max_output_bytes: int = 16_000             # ~4k tokens; capped again at ingestion
    use_shell: bool = False                    # False → exec argv (no shell metachars). True is DANGEROUS.
    allow_pipelines: bool = False              # |, &&, ; etc. Requires use_shell — gated separately.

    # Environment hygiene: only these env vars are passed through; everything else stripped.
    env_passthrough: list[str] = ["PATH", "LANG", "LC_ALL"]

    # Which shell to invoke when use_shell=True (cross-platform — see § Cross-platform).
    shell_executable: str | None = None        # null → OS default resolution

    @model_validator(mode="after")
    def _fail_closed(self):
        if self.enabled and not self.allow:
            raise ValueError(
                "shell enabled with an empty allow-list: that denies every command. "
                "Set explicit allow patterns or disable shell."
            )
        if self.use_shell and not self.enabled:
            return self
        if self.allow_pipelines and not self.use_shell:
            raise ValueError("allow_pipelines requires use_shell=true")
        return self


class GateDecision(BaseModel):
    allow: bool
    reason: str = ""
    resolved_cwd: str = ""
    argv: list[str] = []           # parsed exec vector when use_shell=False
```

`allow == []` means **deny everything** — fail closed. The validator refuses a
config that enables shell without saying *what* is allowed, so a careless
`enabled: true` can never mean "anything goes".

### `app/tools/shell.py`

```python
from __future__ import annotations

import asyncio
import re
import shlex
from pathlib import Path
from typing import Annotated

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg, tool
from loguru import logger

from app.core.paths import DATA_DIR
from app.tools.shell_models import GateDecision, ShellConfig


def _cap_shell_output(text: str, max_bytes: int) -> tuple[str, bool]:
    """Bound a single stream's size — the _cap_tool_text philosophy (nodes.py:173-193),
    applied at the *source* so the oversized payload never leaves the tool. Returns
    (capped_text, was_truncated). Byte-based (shell output is bytes, not tokens)."""
    raw = text.encode("utf-8", "replace")
    if len(raw) <= max_bytes:
        return text, False
    head = raw[:max_bytes].decode("utf-8", "ignore")
    dropped = len(raw) - max_bytes
    return head + f"\n\n[...truncated {dropped} bytes: shell output exceeded "
    f"max_output_bytes={max_bytes}...]", True


class ShellGate:
    """Pure decision object — no side effects. Built once from ShellConfig."""

    def __init__(self, cfg: ShellConfig):
        self._cfg = cfg
        self._root = (DATA_DIR / cfg.workdir).resolve() if not Path(cfg.workdir).is_absolute() else Path(cfg.workdir).resolve()
        self._allow = [re.compile(p) for p in cfg.allow]
        self._deny = [re.compile(p) for p in cfg.deny]

    @property
    def root(self) -> Path:
        return self._root

    def check(self, command: str, cwd: str | None) -> GateDecision:
        cfg = self._cfg
        if not cfg.enabled:
            return GateDecision(allow=False, reason="shell disabled for this agent")

        # 1) deny wins over allow.
        for pat in self._deny:
            if pat.search(command):
                return GateDecision(allow=False, reason=f"matched deny pattern: {pat.pattern}")
        # 2) must match the allowlist (empty allow already rejected by validator).
        if not any(pat.search(command) for pat in self._allow):
            return GateDecision(allow=False, reason="no allow pattern matched")

        # 3) parse to argv unless shell mode is explicitly enabled.
        argv: list[str] = []
        if not cfg.use_shell:
            try:
                argv = shlex.split(command, posix=(os.name != "nt"))
            except ValueError as exc:
                return GateDecision(allow=False, reason=f"unparseable command: {exc}")
            if not argv:
                return GateDecision(allow=False, reason="empty command")
            # Reject shell metacharacters that exec() would treat literally but a
            # human would expect to be interpreted — they signal an injection attempt.
            if any(re.search(r"[;&|<>$`]", a) for a in argv) and not cfg.allow_pipelines:
                return GateDecision(allow=False, reason="shell metacharacters require use_shell+allow_pipelines")

        # 4) confine cwd inside the root.
        target = (self._root / cwd).resolve() if cwd else self._root
        try:
            target.relative_to(self._root)
        except ValueError:
            return GateDecision(allow=False, reason=f"cwd escapes confinement root {self._root}")
        if not target.exists():
            return GateDecision(allow=False, reason=f"cwd does not exist: {target}")

        return GateDecision(allow=True, resolved_cwd=str(target), argv=argv)


def make_shell_tool(cfg: ShellConfig):
    gate = ShellGate(cfg)
    gate.root.mkdir(parents=True, exist_ok=True)

    @tool
    async def run_shell(
        command: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
        cwd: str | None = None,
    ) -> str:
        """Run a shell command inside a confined working directory and return its
        output. Strictly gated: most commands are denied. Network and destructive
        commands are refused. Use only for local, read-mostly inspection tasks."""
        decision = gate.check(command, cwd)
        if not decision.allow:
            logger.warning("run_shell blocked: {} | command={!r}", decision.reason, command)
            return f"[blocked: {decision.reason}]"

        env = _scrub_env(cfg.env_passthrough)
        try:
            if cfg.use_shell:
                proc = await asyncio.create_subprocess_shell(
                    command, cwd=decision.resolved_cwd, env=env,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    executable=cfg.shell_executable,
                )
            else:
                proc = await asyncio.create_subprocess_exec(
                    *decision.argv, cwd=decision.resolved_cwd, env=env,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                )
            try:
                out, err = await asyncio.wait_for(proc.communicate(), timeout=cfg.timeout_s)
            except asyncio.TimeoutError:
                _kill_tree(proc)
                return f"[timeout: command exceeded {cfg.timeout_s}s and was killed]"
        except Exception as exc:                       # spawn failed (ENOENT, perms…)
            logger.warning("run_shell spawn error: {}", exc)
            return f"[error: {exc}]"

        out_s, out_trunc = _cap_shell_output(out.decode("utf-8", "replace"), cfg.max_output_bytes)
        err_s, err_trunc = _cap_shell_output(err.decode("utf-8", "replace"), cfg.max_output_bytes)
        parts = [f"exit_code={proc.returncode}"]
        if out_s.strip():
            parts.append(f"stdout:\n{out_s}")
        if err_s.strip():
            parts.append(f"stderr:\n{err_s}")
        return "\n".join(parts)

    return run_shell
```

> Note: the snippet uses `os.name` / `os` — `import os` is added at the top of the
> real file. `_scrub_env` and `_kill_tree` are small helpers defined alongside
> (`_scrub_env` returns `{k: os.environ[k] for k in passthrough if k in os.environ}`;
> `_kill_tree` terminates the process and any children — see § Cross-platform for
> the Windows/POSIX split). The `_cap_shell_output` `return`/implicit-concat in
> the sketch is a single expression in the real file.

`run_shell` is **async**, matching the dispatch path: `make_dynamic_tool_node`
already calls `await tool_map[name].ainvoke(...)`
([`app/graph/nodes.py:270`](../../app/graph/nodes.py)), so an async tool drops in
with no node change. It takes `config: InjectedToolArg` exactly like `save_memory`
([`app/graph/nodes.py:308-318`](../../app/graph/nodes.py)) so it can read
`user_id`/`agent_id` from `config["configurable"]` for the audit hook context.

### `app/agents/<agent_id>/shell_policy.yaml`

```yaml
# DEFAULT for every agent: shell OFF. This file's mere presence does not enable it.
enabled: false

# Where commands run. Confinement root — a requested cwd outside this is denied.
workdir: ./data/shell

# Allowlist (regex). Empty = nothing runs. Only meaningful when enabled:true.
allow:
  - '^ls\b'
  - '^cat\b'
  - '^head\b'
  - '^tail\b'
  - '^wc\b'
  - '^grep\b'
  - '^python -m pytest\b'      # example: an agent allowed to run the test suite

# Denylist (regex). Wins over allow. The library ships a hardened default set
# (rm -rf, sudo, curl/wget, ssh, dd, fork bombs, command substitution…); these
# are *added* to those, never replacing them.
deny:
  - '\.\./'                    # path traversal in arguments

timeout_s: 20
max_output_bytes: 16000
use_shell: false               # exec argv only; no shell interpretation
allow_pipelines: false
env_passthrough: [PATH, LANG, LC_ALL]
```

A missing `shell_policy.yaml` resolves to `ShellConfig()` — `enabled: false`.
**No file ⇒ no shell.** Identical degrade-to-default pattern as
`load_tool_policy` ([`app/core/config.py:63-73`](../../app/core/config.py)) and
`load_compaction_config` ([`app/core/config.py:76-90`](../../app/core/config.py)).

### `app/core/config.py` — loader (mirror existing pattern)

```python
def load_shell_config(path: str | Path | None = None):
    """Load shell_policy.yaml → ShellConfig. Missing file → ShellConfig()
    (enabled=False). Mirrors load_tool_policy / load_compaction_config."""
    from app.tools.shell_models import ShellConfig

    path = Path(path) if path is not None else Path("shell_policy.yaml")
    if not path.exists():
        return ShellConfig()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    return ShellConfig(**data)
```

### `app/core/agent_profiles.py` — `AgentProfile.load_shell_config()`

Add a `load_shell_config()` method resolving the agent's `shell_policy.yaml` with
the same per-file root fallback the other four loaders use (`load_agent_config`,
`load_tool_policy`, `load_mcp_config`, `load_policies`, `load_compaction_config`).
One-line addition; no new pattern.

### `app/tools/bootstrap.py` — conditional registration

`run_shell` is registered **only** when the resolved profile enables it. This is
the registration-time gate; permission (06) is the runtime gate. `build_local_registry`
gains an optional `profile` argument so it can read the shell policy:

```python
def build_local_registry(store: BaseStore, profile=None) -> ToolRegistry:
    from app.graph.nodes import make_memory_tools
    from app.rag.retriever import make_rag_tools

    registry = ToolRegistry()
    for t in make_rag_tools():
        registry.register(t, "rag")
    for t in make_memory_tools(store):
        registry.register(t, "memory")

    # Shell: registered ONLY when the agent's policy enables it. Off by default,
    # so the tool is not even discoverable (search_tools won't surface it).
    if profile is not None:
        shell_cfg = profile.load_shell_config()
        if shell_cfg.enabled:
            from app.tools.shell import make_shell_tool
            registry.register(make_shell_tool(shell_cfg), "local")
            from loguru import logger
            logger.warning(
                "run_shell REGISTERED for agent '{}' (enabled in shell_policy.yaml). "
                "Ensure permissions.yaml default-denies it.", profile.agent_id
            )
    return registry
```

`build_graph` already constructs the fallback registry via
`build_local_registry(store)` ([`app/graph/graph.py:201-202`](../../app/graph/graph.py))
and has the `profile` in scope ([`app/graph/graph.py:192-195`](../../app/graph/graph.py)) —
pass it through. The real wiring point in `main.py` / `chat_once.py` (which build
the registry before `build_graph`) passes the selected profile the same way.

Because it registers under the `local` namespace, its qualified name is
`local:run_shell`, the natural permission key for plan 06.

## Integration points (exact file:line refs)

| Where | File:line (current) | Change |
|---|---|---|
| Tool dispatch (async `ainvoke`) | [`app/graph/nodes.py:270`](../../app/graph/nodes.py) | **No change.** `run_shell` is async; the path already `await`s. |
| Output ingestion cap | [`app/graph/nodes.py:295`](../../app/graph/nodes.py) (`_cap_tool_text`) | **No change.** Second-layer cap on the `ToolMessage`. Reuse the philosophy at the tool source (`_cap_shell_output`). |
| Cap helper to mirror | [`app/graph/nodes.py:173-193`](../../app/graph/nodes.py) | Source pattern for `_cap_shell_output` (truncate + visible marker). |
| Permission check (06) | [`app/graph/nodes.py:254-263`](../../app/graph/nodes.py) (the "not active" / error `ToolMessage` shape) | 06 inserts a `pre_tool` permission check *before* `ainvoke`; shell is **default-deny** there. |
| Local tool registration | [`app/tools/bootstrap.py:22-32`](../../app/tools/bootstrap.py) | Conditional `make_shell_tool` registration when `profile.load_shell_config().enabled`. |
| Deferred-load denylist | [`app/tools/meta_tools.py:41,73-74`](../../app/tools/meta_tools.py) | Optionally add `local:run_shell` to a profile's `tool_policy.denylist` to block even *loading* it. |
| Tool policy (opt-in) | [`app/agents/default/tool_policy.yaml:12`](../../app/agents/default/tool_policy.yaml) (`denylist: []`) | Never add `run_shell` to `core_tools`. It stays deferred. Opt-in is an explicit per-agent change. |
| Registry namespace key | [`app/tools/registry.py:66-76`](../../app/tools/registry.py) | `register(tool, "local")` → `local:run_shell` qualified name = permission key. |
| Config loader | [`app/core/config.py:63-90`](../../app/core/config.py) | Add `load_shell_config()` beside `load_tool_policy` / `load_compaction_config`. |
| Profile loader | [`app/core/agent_profiles.py`](../../app/core/agent_profiles.py) | Add `load_shell_config()` with per-file root fallback (matches the existing four loaders). |
| Compaction tool cap | [`app/graph/graph.py:226-238`](../../app/graph/graph.py) | `_tool_cap` already bounds `ToolMessage` size per-model — shell output rides the same cap. |

## Dependencies

| Dep | Type | Why |
|---|---|---|
| **Plan 06 — Tool Permission** | **Hard. Never ship ungated.** | The *only* runtime gate that turns "loaded" into "may run". Shell must be **default-deny** in `permissions.yaml`; `ask` interrupts for human approval via plan 02 HITL. The `ShellGate` is the innermost belt, not the gate. |
| **Plan 01 — Hooks Framework** | **Hard (audit).** | `pre_tool` logs the *intent*, `post_tool` logs the *outcome*. Without hooks there is no audit trail — unacceptable for command execution. |
| **Plan 02 — HITL plumbing** | Transitive (via 06) | The `ask` permission decision raises the shared HITL interrupt for approval. |
| Python stdlib `asyncio.subprocess`, `shlex`, `re` | Library | No new third-party dependency for the light gate. |
| Container/jail runtime (Docker / nsjail / firejail / Windows sandbox) | **Hard for production scheduling** | The light gate is in-process and bypassable; a real deployment needs OS-level isolation (§ Security model). This dependency is why the feature is deferred. |

No new entry in `pyproject.toml` for the light gate — it is stdlib only. The
sandbox tier (Phase 4) introduces an external runtime dependency.

## Security model & risks (the crux)

**Threat model.** The adversary is *the model's own output*, which may be steered
by a prompt-injection embedded in RAG documents, tool results, or user text. The
guardrail layer ([`guardrails.md`](../guardrails.md)) catches *some* of this, but
**must not be relied on** as the shell gate — a guardrail miss must not equal host
compromise. Assume the model will, at some point, attempt to author a hostile
command. The job is to make that attempt **harmless**.

### Defense in depth — four independent layers

| # | Layer | Bypasses if… | Strength |
|---|---|---|---|
| 1 | **Not loaded** — deferred tool + meta-tool `denylist` | model never `load_tools` it / denylist absent | weak (model-controllable) |
| 2 | **Permission gate (06)** — default-deny, `ask`+HITL | misconfigured to `allow`; no human at `ask` | medium (config + human) |
| 3 | **`ShellGate`** — allowlist/denylist/argv/cwd | regex bypass; `use_shell:true`; allowlist too broad | medium (in-process, regex) |
| 4 | **Sandbox** — container/jail, no network, read-only FS, ulimits | sandbox escape (kernel bug) | **strong** (OS-enforced) |

**No single layer is trusted.** The light gate (this plan, Phases 1–3) ships
layers 1–3. **Layer 4 is required before production scheduling** and is the reason
for deferral. The matcher (layer 3) is a *regex over a string* — it is a
convenience and a speed bump, **not** a security boundary. A regex allowlist is
defeatable (encoding tricks, unusual whitespace, argument injection within an
allowed binary, e.g. `find . -exec sh -c …`). **Treat layer 3 as best-effort and
put the real boundary in layer 4.**

### Concrete mitigations (light gate, layers 1–3)

- **Default-deny everywhere.** `ShellConfig.enabled=False` default; empty `allow`
  ⇒ deny all (validator-enforced fail-closed); `permissions.yaml` default-deny;
  not in any `core_tools`. Four "off" switches; **all** must be flipped to run.
- **cwd confinement.** Every command runs with cwd resolved *inside*
  `workdir`; a requested `cwd` is `.resolve()`d and checked with `relative_to`
  against the root — symlink/`..` traversal is rejected because resolution happens
  before the containment test.
- **No shell by default.** `use_shell=False` ⇒ `create_subprocess_exec(*argv)`,
  not `_shell(...)`. Shell metacharacters (`; & | < > $ \` `) are rejected in argv.
  Pipelines/redirection require *both* `use_shell` and `allow_pipelines` — two
  explicit, dangerous opt-ins, each logged loudly.
- **Network egress denied by default.** `curl`, `wget`, `nc`, `ssh`, `scp` are in
  the shipped deny defaults. (Real enforcement is layer 4 with no network
  namespace — the regex only stops the *obvious* cases.)
- **Destructive patterns denied by default.** `rm -rf`, `sudo`/`su`, `dd`, `mkfs`,
  `shutdown`/`reboot`, `chmod 777`, fork bombs — shipped denylist, *added to* (not
  replaceable by) per-agent config.
- **Timeout.** `asyncio.wait_for(..., timeout_s)`; on expiry the process **tree**
  is killed (a bare `proc.kill()` orphans children — see § Cross-platform).
- **Output cap, twice.** `_cap_shell_output` at the source (bytes) +
  `_cap_tool_text` at ingestion ([`nodes.py:295`](../../app/graph/nodes.py)).
  Prevents context-window DoS from a chatty command.
- **Environment scrubbing.** Only `env_passthrough` vars reach the child —
  secrets in the parent process env (`OPENROUTER_API_KEY`, `DATABASE_URL`,
  `LANGFUSE_*`) are **not** inherited. This is critical: an allowed `env` or
  `printenv` must not exfiltrate credentials.
- **Audit, always (plan 01).** `pre_tool` logs `{agent_id, user_id, thread_id,
  command, cwd, ts}`; `post_tool` logs `{exit_code, stdout_bytes, stderr_bytes,
  duration_ms, truncated}`. Both fire even on `deny`/`timeout`. The audit record is
  written *before* approval is even sought, so a denied attempt is still recorded.

### The strong option — container / jail sandbox (precede scheduling)

The light gate cannot contain a kernel-level adversary or a clever
argument-injection that escapes the regex. Before shell is actually scheduled,
implement **layer 4**, one of:

- **Container (Docker/Podman):** run each command in a throwaway container —
  `--network none`, read-only root FS with a single writable bind-mount at the
  confinement root, `--pids-limit`, `--memory`, `--cpus`, `--cap-drop ALL`, a
  non-root user, `--read-only`, no `--privileged`. Strongest portable option.
- **`nsjail` / `bubblewrap` / `firejail` (Linux):** namespace + seccomp jail
  without full container overhead. Lower latency than Docker per call.
- **Windows sandbox / Job Objects:** on Windows, a Job Object with memory/active-
  process limits + a restricted token; or Windows Sandbox for heavyweight
  isolation. (Cross-platform parity is itself a design question — § Cross-platform.)

The `ShellGate`/tool body is designed so layer 4 slots in **behind** the same
`GateDecision`: `create_subprocess_exec(*argv)` becomes
`create_subprocess_exec("docker","run","--rm","--network","none", …, *argv)` with
no change to the gate or the audit hooks. The decision boundary stays; only the
*executor* is swapped.

### Residual risks (documented, accepted only with sign-off)

- **Regex allowlist defeat / argument injection** (e.g. `find -exec`, `git` with
  `core.fsmonitor`, an allowed interpreter running attacker code): the in-process
  gate cannot fully prevent this. **Layer 4 mitigates; light gate does not.**
- **TOCTOU on cwd:** the dir is checked then used. A concurrent rename could move
  it; confinement root should be agent-owned and not writable by other principals.
- **Resource exhaustion** beyond CPU time (fork storms, disk fill): timeout +
  byte-cap don't bound disk or process count. Layer 4 `--pids-limit`/quota does.
- **Approval fatigue** (06): if every shell call is `ask`, operators rubber-stamp.
  Mitigate with a *narrow* allow-always scoped to a specific command pattern, not
  blanket `local:run_shell`.
- **Cross-platform shell-injection asymmetry:** a deny regex tuned for POSIX may
  miss a PowerShell equivalent (and vice-versa) — § Cross-platform.

## Cross-platform shell invocation (Windows + Bash)

This project runs on **Windows (PowerShell primary)** and also uses a **Bash
tool** (Git Bash / POSIX `sh`). `run_shell` must behave predictably on both.

- **Default mode (`use_shell=False`) is OS-agnostic** for the common case: the
  command is parsed with `shlex.split(command, posix=(os.name != "nt"))` and run
  via `create_subprocess_exec(*argv)`. The binary is resolved on `PATH`. `ls`,
  `python`, `git`, etc. work the same way on both OSes; this is the recommended,
  safest mode and avoids the entire shell-quoting/injection surface.
- **Shell mode (`use_shell=True`) needs an explicit interpreter.** Do **not** rely
  on the OS default (`cmd.exe` on Windows, `/bin/sh` on POSIX) — they have
  different metacharacter semantics, which means a denylist tuned for one shell is
  blind to the other. `shell_executable` pins it: e.g.
  `C:\Program Files\Git\bin\bash.exe` to force POSIX `sh` semantics on Windows, or
  `pwsh` for PowerShell. The chosen shell determines which deny patterns are
  meaningful — the config must document which shell its deny list targets.
- **Process-tree kill differs by OS.** `_kill_tree`:
  - **POSIX:** spawn with `start_new_session=True` (own process group), then
    `os.killpg(os.getpgid(proc.pid), signal.SIGKILL)` on timeout — kills children
    too.
  - **Windows:** spawn with `creationflags=CREATE_NEW_PROCESS_GROUP`, then
    `proc.kill()` plus a `taskkill /T /F /PID <pid>` fallback to reap the tree
    (Windows has no process groups in the POSIX sense).
- **Path confinement is case-insensitive on Windows.** `relative_to` after
  `.resolve()` handles drive letters and `..`, but the deny patterns for traversal
  (`\.\./`) should also account for backslashes (`\.\.\\`).
- **Recommendation:** ship with `use_shell=False` only. Treat `use_shell=True` as
  an advanced, per-agent, signed-off escape hatch, never a default — it reopens
  the metacharacter-injection surface the exec path closes.

## Audit log destination

Deployment is **dev-first** ([`README.md`](README.md)); the audit sink must be
defined regardless of backend:

- **Dev (no `DATABASE_URL`):** structured JSON lines via **loguru** (already the
  project logger — used throughout `nodes.py`, `graph.py`, `bootstrap.py`) to a
  dedicated sink `./data/audit/shell-audit.jsonl`. Plan 01's `post_tool` hook
  writes the record; one line per invocation (intent + outcome merged on
  completion, or two correlated lines keyed by `tool_call_id`).
- **Prod (`DATABASE_URL` set):** the same hook writes to a `tool_audit` table
  (append-only) alongside the loguru line, so the audit survives container
  restarts and is queryable. Schema: `(ts, user_id, agent_id, thread_id,
  tool_call_id, command, cwd, decision, exit_code, bytes_out, duration_ms,
  truncated)`.
- **Observability:** also emit a Langfuse span (the handler is already wired in
  `main.py`) per shell call for tracing, but Langfuse is **not** the system of
  record — the JSONL/table is, because audit must not depend on a third-party
  service being reachable.

A `deny`/`timeout`/`blocked` outcome is logged with the same fidelity as a
success — **denied attempts are the most security-relevant records.**

## Acceptance criteria

1. **Default-deny.** With no opt-in, `run_shell` is not registered, not
   discoverable via `search_tools`, not loadable, and `permissions.yaml`
   default-denies it. A fresh agent cannot run any command.
2. **Approval-gated.** With shell enabled + permission set to `ask`, a command
   call raises the HITL interrupt and runs **only** after human approval; on
   denial it returns a clean error `ToolMessage` (same shape as the "not active"
   path, [`nodes.py:254-263`](../../app/graph/nodes.py)).
3. **Timeout-bounded.** A command exceeding `timeout_s` is killed (tree) and
   returns `[timeout: …]`; no orphaned child survives.
4. **Size-bounded.** Output over `max_output_bytes` is truncated with a visible
   marker at the source and again capped at ingestion.
5. **cwd-confined.** A command with `cwd` resolving outside `workdir` is denied;
   `..`/symlink traversal is rejected.
6. **Matcher works.** A command matching the deny list (or not matching allow) is
   blocked *before* any process spawns; deny wins over allow.
7. **Fully audited.** Every invocation — allow, deny, timeout, error — produces an
   audit record (intent + outcome) at the defined sink.
8. **Secrets not leaked.** `env`/`printenv` (if allowed) shows only
   `env_passthrough` vars; no `OPENROUTER_API_KEY`/`DATABASE_URL` in the child env.
9. **Cross-platform.** The same `allow`ed `ls`/`python --version` command works on
   Windows and POSIX in `use_shell=False` mode.
10. **No regression.** `mypy .` clean; with shell disabled (default) the graph,
    tool dispatch, and all existing tests behave identically — zero overhead.

## Testing

All gate tests run **without spawning a real process** (test `ShellGate.check`
directly), so they are deterministic and CI-safe.

- **Gate unit** (`ShellGate.check`): deny wins over allow; empty allow denies all;
  unmatched command denied; argv parse failure denied; shell metacharacters in
  argv denied (when `allow_pipelines=false`); cwd inside root allowed; cwd outside
  root denied; `..` traversal denied; non-existent cwd denied; `enabled=false`
  always denies.
- **Config validator**: `enabled:true` + empty `allow` raises; `allow_pipelines`
  without `use_shell` raises; missing file → `ShellConfig(enabled=False)`.
- **Output cap**: `_cap_shell_output` truncates at byte boundary with marker;
  under-limit returns unchanged + `was_truncated=False`.
- **Tool body** (with a *fake* benign command on a temp dir, gated to allow): exit
  code captured; stdout/stderr rendered; timeout path kills and returns `[timeout]`
  (use a sleep command bounded to a sub-second `timeout_s`); spawn-error path
  returns `[error: …]`.
- **Env scrub**: child env excludes a sentinel secret set in the parent.
- **Registration**: `build_local_registry(store, profile)` registers
  `local:run_shell` iff `shell_policy.yaml.enabled`; absent/false ⇒ not in
  `registry.all_descriptors()`.
- **Permission integration (with 06)**: default-deny blocks; `ask` interrupts;
  approval runs; allow-always skips the second prompt.
- **Audit integration (with 01)**: `pre_tool`/`post_tool` records written for
  allow, deny, and timeout outcomes.
- **Cross-platform**: parametrize the benign-command test for `os.name in {"nt",
  "posix"}`; assert process-tree kill on each.
- **Verification gate**: `mypy .` + the suite; a manual smoke test on **both**
  Windows and a POSIX shell before any merge; a security review sign-off on the
  shipped deny defaults and the decision on layer 4.

## Phased task checklist

> **Phase 0 is a precondition gate, not a build step. Do not enter Phase 1 until
> Phase 0 is satisfied.**

- [ ] **Phase 0 — Precondition gate (DEFERRAL HOLD).**
  - [ ] Plan 06 (Tool Permission) shipped **and proven in production** (real
        `ask`/`deny`/`allow-always` traffic).
  - [ ] Plan 01 (Hooks) `pre_tool`/`post_tool` available and audited.
  - [ ] Plan 02 (HITL) interrupt/resume validated (the `ask` path).
  - [ ] Explicit sign-off on the **sandbox tier** to ship (light gate only =
        documented risk acceptance; otherwise layer 4 required first).

- [ ] **Phase 1 — Gate + tool (offline, no process needed for the gate).**
  - [ ] `app/tools/shell_models.py` — `ShellConfig`, `GateDecision`, fail-closed
        validator.
  - [ ] `app/tools/shell.py` — `ShellGate`, `_cap_shell_output`, `_scrub_env`,
        `_kill_tree`, `make_shell_tool` (async).
  - [ ] `app/core/config.py` — `load_shell_config()`.
  - [ ] `app/core/agent_profiles.py` — `AgentProfile.load_shell_config()`.
  - [ ] `app/agents/<agent_id>/shell_policy.yaml` — `enabled:false` default for
        every agent.
  - [ ] `tests/test_shell.py` — full gate + validator + cap + env-scrub unit
        suite.

- [ ] **Phase 2 — Registration + permission wiring.**
  - [ ] `app/tools/bootstrap.py` — conditional `make_shell_tool` registration via
        `profile.load_shell_config().enabled`; thread `profile` into
        `build_local_registry` (and from `main.py`/`chat_once.py`).
  - [ ] `permissions.yaml` (06) — default-deny `local:run_shell`; `ask` template.
  - [ ] Confirm deferred-only: never in `core_tools`; optional `denylist` entry.
  - [ ] Permission integration tests (default-deny, `ask`→approve, allow-always).

- [ ] **Phase 3 — Audit + observability + cross-platform hardening.**
  - [ ] `hooks.yaml` (01) — `pre_tool`/`post_tool` audit hooks matching
        `local:run_shell`.
  - [ ] Audit sink: `./data/audit/shell-audit.jsonl` (dev) + `tool_audit` table
        (prod); `docs/audit-log.md`.
  - [ ] Cross-platform `_kill_tree` (POSIX process group / Windows `taskkill /T`);
        `os.name`-aware `shlex`; Windows path-traversal deny patterns.
  - [ ] Manual smoke test on Windows **and** POSIX; Langfuse span per call.
  - [ ] Security review of shipped deny defaults + env scrub.

- [ ] **Phase 4 — Sandbox tier (REQUIRED before real scheduling).**
  - [ ] Choose layer 4 (Docker/Podman vs nsjail/bubblewrap vs Windows Job Object).
  - [ ] Swap the *executor* behind the unchanged `GateDecision`: wrap `argv` in the
        sandbox launcher (`--network none`, read-only FS, writable confinement
        mount, pids/memory/cpu limits, `--cap-drop ALL`, non-root).
  - [ ] Add the sandbox runtime as a `pyproject.toml` / deployment dependency.
  - [ ] Re-run the full acceptance suite *inside* the sandbox; pen-test the
        argument-injection escapes (`find -exec`, interpreter abuse).
  - [ ] Final security sign-off → only now is shell eligible for scheduling.
```
