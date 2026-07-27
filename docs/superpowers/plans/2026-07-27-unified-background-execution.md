# Unified Background Execution Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Collapse the foreground/background twin tools into one tool per surface, routed by a per-agent tri-state config instead of an LLM guess, with every run registered at birth so any run can be read, killed, or escalated.

**Architecture:** `run_shell` and `spawn_subagent` always register their run in the existing background registry (`_BG`, `_SUB_BG`), then either return the handle (detached) or await it up to `timeout_s`. "Foreground" stops being a separate code path and becomes a wait. A shared `resolve_background(mode, param)` decides detachment from `shell_policy.background` / `subagent_policy.background` plus the model's `background` param, where the param carries authority only under `auto`.

**Tech Stack:** Python 3.12, pydantic v2 (`BaseModel`, `model_validator`), LangChain `@tool` with `InjectedToolArg` / `InjectedState` / `InjectedToolCallId`, LangGraph `Command`, asyncio subprocess, loguru, pytest.

**Spec:** `docs/superpowers/specs/2026-07-27-unified-background-execution-design.md`

## Global Constraints

- **`app/<subsystem>/` paths are import-only.** `app.graph` aliases to `packages/ziro-core/src/ziro/graph/`. Grep and Read under `packages/ziro-core/src/ziro/`. Genuinely under `app/`: `main.py`, `cli/`, `commands/`, `tui/`, `onboarding/`.
- **No em-dashes in user-facing text.** This includes tool docstrings, tool return strings, and YAML comments.
- **`mypy .` must stay green.** Never introduce a declared `Any`; use the concrete type. `background` is `Literal["auto", "always", "never"]`, never `str`.
- **`RunnableConfig` injects only when annotated exactly `RunnableConfig`.** Writing `RunnableConfig | None` silently disables injection.
- **Never write stdout or stderr from the graph background thread.** Use `loguru`'s `logger`, never `print`.
- **Hard rename, no aliases.** `run_shell_bg`, `read_shell_bg`, `kill_shell_bg`, `spawn_subagent_bg`, `read_subagent_bg`, `kill_subagent_bg` are deleted outright. No deprecation shims, no load-time warning for stale config entries.
- **Run tests with:** `python -m pytest <path> -v` from the repo root `d:\Lab\PythonPractice\deepagent_test`.

---

## File Structure

**Created:**
- `packages/ziro-core/src/ziro/core/background.py` — the `BackgroundMode` type and the single `resolve_background` routing function, shared by both surfaces. One responsibility, no imports from either surface, so neither depends on the other.

**Modified:**
- `packages/ziro-core/src/ziro/tools/shell_models.py` — `ShellConfig` gains `background`, `max_background`; `timeout_s` default changes.
- `packages/ziro-core/src/ziro/tools/shell.py` — `BackgroundShell` gains `wait`/`read_all`/`exit_code`/`detached`; `run_shell` absorbs `run_shell_bg`; read/kill renamed.
- `packages/ziro-core/src/ziro/subagents/models.py` — `SpawnPolicy` gains `background`, `timeout_s`; loses `enable_background`; gains the `max_parallel` clamp validator.
- `packages/ziro-core/src/ziro/subagents/orchestrator.py` — `BackgroundSubagent` gains `wait`/`detached`/`mark_running`; `start_background_subagent` gains `detached`/`gate_parallel`; new `_thread_sem`, `get_background_subagent`, `drop_background_subagent`.
- `packages/ziro-core/src/ziro/subagents/tool.py` — `spawn_subagent` absorbs `spawn_subagent_bg`; `dispatch_subagents` always detaches when interactive; read/kill renamed.
- 4 x `shell_policy.yaml`, 7 x `subagent_policy.yaml`, 4 x `permissions.yaml`.
- `tests/test_shell.py`, `tests/test_bg_shell_store.py`, `tests/test_bg_shell_recovery.py`, `tests/test_background_subagents.py`.
- `AGENTS.md`, `.claude/skills/configuring-ziro-agents/SKILL.md`, `.claude/skills/configuring-ziro-agents/config-files-reference.md`.
- `app/tui/app.py`, `app/commands/builtins.py` (strings naming old tools).

---

### Task 1: Shared routing helper and config models

**Files:**
- Create: `packages/ziro-core/src/ziro/core/background.py`
- Modify: `packages/ziro-core/src/ziro/tools/shell_models.py:37-100`
- Modify: `packages/ziro-core/src/ziro/subagents/models.py:31-69`
- Test: `tests/test_background_routing.py` (new)

**Interfaces:**
- Consumes: nothing from earlier tasks.
- Produces:
  - `ziro.core.background.BackgroundMode = Literal["auto", "always", "never"]`
  - `ziro.core.background.resolve_background(mode: BackgroundMode, param: bool) -> bool`
  - `ShellConfig.background: BackgroundMode` (default `"auto"`), `ShellConfig.max_background: int` (default `4`), `ShellConfig.timeout_s: float` (default now `120.0`)
  - `SpawnPolicy.background: BackgroundMode` (default `"auto"`), `SpawnPolicy.timeout_s: float` (default `300.0`); `SpawnPolicy.enable_background` no longer exists

- [ ] **Step 1: Write the failing test**

Create `tests/test_background_routing.py`:

```python
"""Shared foreground/background routing (spec 2026-07-27)."""

from __future__ import annotations

import pytest

from ziro.core.background import resolve_background
from ziro.subagents.models import SpawnPolicy
from ziro.tools.shell_models import ShellConfig


@pytest.mark.parametrize(
    "mode,param,expected",
    [
        ("auto", False, False),
        ("auto", True, True),
        ("always", False, True),
        ("always", True, True),
        ("never", False, False),
        ("never", True, False),
    ],
)
def test_resolve_background_matrix(mode, param, expected):
    assert resolve_background(mode, param) is expected


def test_shell_config_background_defaults():
    cfg = ShellConfig()
    assert cfg.background == "auto"
    assert cfg.timeout_s == 120.0
    assert cfg.max_background == 4


def test_spawn_policy_background_defaults():
    p = SpawnPolicy()
    assert p.background == "auto"
    assert p.timeout_s == 300.0
    assert p.max_background == 4
    assert not hasattr(p, "enable_background")


def test_spawn_policy_clamps_max_parallel_to_max_background():
    p = SpawnPolicy(max_parallel=9, max_background=4)
    assert p.max_parallel == 4


def test_spawn_policy_leaves_valid_max_parallel_alone():
    p = SpawnPolicy(max_parallel=3, max_background=4)
    assert p.max_parallel == 3
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_background_routing.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ziro.core.background'`

- [ ] **Step 3: Create the routing module**

Create `packages/ziro-core/src/ziro/core/background.py`:

```python
"""Shared foreground/background routing for shell commands and subagents.

One function, deliberately. Both surfaces resolve detachment the same way so a
reader of either policy file can rely on identical semantics. Lives in
``core`` rather than in ``tools`` or ``subagents`` so neither surface has to
import the other.
"""

from __future__ import annotations

from typing import Literal

BackgroundMode = Literal["auto", "always", "never"]


def resolve_background(mode: BackgroundMode, param: bool) -> bool:
    """Decide whether a run detaches.

    ``auto`` honors the model's ``background`` param. ``always`` and ``never``
    override it, which is the point of the config: once an operator has set
    one of them, the model's param carries no authority.
    """
    if mode == "always":
        return True
    if mode == "never":
        return False
    return param
```

- [ ] **Step 4: Add the ShellConfig fields**

In `packages/ziro-core/src/ziro/tools/shell_models.py`, add the import beside the existing `from typing import Literal`:

```python
from ziro.core.background import BackgroundMode
```

Change `timeout_s` (currently `timeout_s: float = 30.0`) and add the two new fields directly beneath it:

```python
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
```

- [ ] **Step 5: Replace enable_background on SpawnPolicy**

In `packages/ziro-core/src/ziro/subagents/models.py`, add imports:

```python
from loguru import logger

from ziro.core.background import BackgroundMode
```

Delete the `enable_background: bool = False` line and its comment block, and replace with:

```python
    # Foreground/background routing. "auto" honors the model's `background` param;
    # "always" and "never" override it. See ziro/core/background.py. Headless is
    # always equivalent to "never": no event loop survives turn end, so a detached
    # child would have nothing to poll.
    background: BackgroundMode = "auto"
    # Wall-clock budget for a child awaited inline. On expiry the run is left
    # alive and its handle is returned instead (interactive), or killed (headless
    # or background: never).
    timeout_s: float = 300.0
    max_background: int = 4              # cap on concurrent DETACHED children/thread
```

Add this validator beside the existing `_nonempty` validator:

```python
    @model_validator(mode="after")
    def _clamp_parallel(self) -> "SpawnPolicy":
        """``dispatch_subagents`` detaches its whole batch and relies on the
        parallel semaphore to keep the RUNNING count under ``max_background``.
        That only holds while ``max_parallel <= max_background``, so clamp
        rather than let a config quietly exceed the cap."""
        if self.max_parallel > self.max_background:
            logger.warning(
                "subagent_policy: max_parallel={} exceeds max_background={}; "
                "clamping max_parallel down",
                self.max_parallel,
                self.max_background,
            )
            self.max_parallel = self.max_background
        return self
```

Ensure `model_validator` is imported from pydantic at the top of the file (add it to the existing pydantic import if absent).

- [ ] **Step 6: Run test to verify it passes**

Run: `python -m pytest tests/test_background_routing.py -v`
Expected: PASS, 10 tests

- [ ] **Step 7: Fix the one stale assertion in the existing subagent tests**

In `tests/test_background_subagents.py`, `test_spawn_policy_background_defaults_off` asserts `p.enable_background is False`. Replace that whole test with:

```python
def test_spawn_policy_background_defaults():
    p = SpawnPolicy()
    assert p.background == "auto"
    assert p.max_background == 4
```

Every remaining `SpawnPolicy(enable_background=True)` in that file becomes `SpawnPolicy(background="always")`.

- [ ] **Step 8: Run the affected suites**

Run: `python -m pytest tests/test_background_routing.py tests/test_background_subagents.py tests/test_shell.py -v`
Expected: PASS. `test_shell_config_defaults_off` still passes because it asserts `cfg.timeout_s > 0`.

- [ ] **Step 9: Typecheck**

Run: `mypy .`
Expected: no new errors.

- [ ] **Step 10: Commit**

```bash
git add packages/ziro-core/src/ziro/core/background.py packages/ziro-core/src/ziro/tools/shell_models.py packages/ziro-core/src/ziro/subagents/models.py tests/test_background_routing.py tests/test_background_subagents.py
git commit -m "feat(background): shared tri-state routing helper and config fields"
```

---

### Task 2: BackgroundShell gains wait, read_all, exit_code, detached

**Files:**
- Modify: `packages/ziro-core/src/ziro/tools/shell.py:258-382` (`BackgroundShell`), `:398-452` (`ReattachedBackgroundShell`)
- Test: `tests/test_shell.py` (append)

**Interfaces:**
- Consumes: nothing from Task 1 at runtime.
- Produces, on `BackgroundShell`:
  - `detached: bool` instance attribute, initialised `False`
  - `exit_code` property returning `int | None`
  - `async wait(self) -> int | None` — resolves once the process exits **and** the drain tasks have finished; cancelling the caller does not cancel the run
  - `async read_all(self, max_bytes: int) -> tuple[str, str]` — full stdout/stderr since spawn, ignoring incremental read offsets
- Produces, on `ReattachedBackgroundShell`: `detached: bool = True` class attribute

- [ ] **Step 1: Write the failing test**

Append to `tests/test_shell.py`:

```python
# --------------------------------------------------------------------------- #
# BackgroundShell inline surface (spec 2026-07-27)
# --------------------------------------------------------------------------- #
async def _raw_bg(script: str):
    """Build a BackgroundShell straight from a subprocess, with no tool layer.
    Keeps these unit tests independent of the tool collapse in the next task."""
    import sys

    from ziro.tools.shell import BackgroundShell

    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", script,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    return BackgroundShell(proc, "script", cap=16_000)


def test_background_shell_wait_returns_exit_code_and_full_output():
    """wait() resolves only after the drains finish, so read_all() sees every
    byte the command wrote. This is what the inline path depends on."""

    async def _go():
        bg = await _raw_bg(
            "import sys; print('A'); print('B', file=sys.stderr); sys.exit(3)"
        )
        assert bg.detached is False, "a fresh shell is not detached until told"
        code = await bg.wait()
        out, err = await bg.read_all(16_000)
        return code, out, err, bg.exit_code

    code, out, err, prop = asyncio.run(_go())
    assert code == 3 and prop == 3
    assert "A" in out
    assert "B" in err


def test_background_shell_wait_survives_caller_timeout():
    """A wait_for() timeout around wait() must NOT kill the run. This is the
    escalation path: the caller stops waiting, the process keeps going."""

    async def _go():
        bg = await _raw_bg("import time; time.sleep(2); print('DONE')")
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(bg.wait(), 0.2)
        still_running = bg.running
        code = await bg.wait()
        out, _ = await bg.read_all(16_000)
        return still_running, code, out

    still_running, code, out = asyncio.run(_go())
    assert still_running is True
    assert code == 0
    assert "DONE" in out


def test_background_shell_read_all_ignores_incremental_offsets():
    """read_new() advances the offsets; read_all() must still return everything,
    because the inline path returns one complete block."""

    async def _go():
        bg = await _raw_bg("print('ONCE')")
        await bg.wait()
        first, _, _, _ = await bg.read_new(16_000)
        again, _ = await bg.read_all(16_000)
        return first, again

    first, again = asyncio.run(_go())
    assert "ONCE" in first
    assert "ONCE" in again, "read_all must not be consumed by a prior read_new"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_shell.py -k "wait_returns_exit_code or wait_survives or read_all_ignores" -v`
Expected: FAIL with `AttributeError: 'BackgroundShell' object has no attribute 'detached'`

- [ ] **Step 3: Add the attributes and methods to BackgroundShell**

In `packages/ziro-core/src/ziro/tools/shell.py`, at the end of `BackgroundShell.__init__` (after the `if self._file_mode:` / `else:` block), add:

```python
        # Set True only when the run actually becomes detached: at a detached
        # spawn, or at escalation. A run awaited inline stays False so it never
        # consumes the max_background budget.
        self.detached = False
```

Add these three members after the existing `running` property:

```python
    @property
    def exit_code(self) -> int | None:
        return self._proc.returncode

    async def wait(self) -> int | None:
        """Block until the process exits AND its drain tasks have finished.

        Waiting on process exit alone is not enough: the drains may still hold
        unread bytes, and the inline caller reads the buffer immediately after
        this returns. ``shield`` keeps the shared waiter and drains alive when
        the CALLER is cancelled (the escalation path wraps this in wait_for).
        """
        await asyncio.shield(self._waiter)
        if self._drains:
            await asyncio.shield(
                asyncio.gather(*self._drains, return_exceptions=True)
            )
        return self._proc.returncode

    async def read_all(self, max_bytes: int) -> tuple[str, str]:
        """Full stdout/stderr since spawn, ignoring the incremental read offsets
        that ``read_new`` maintains. Used by the inline path, which returns
        everything in one block."""
        if self._file_mode:
            out_txt, _ = _tail_file(self.out_file, 0)
            err_txt, _ = _tail_file(self.err_file, 0)
        else:
            async with self._lock:
                out_raw = bytes(self._out)
                err_raw = bytes(self._err)
            out_txt = out_raw.decode("utf-8", "replace").replace("\r\n", "\n")
            err_txt = err_raw.decode("utf-8", "replace").replace("\r\n", "\n")
        out_s, _ = _cap_shell_output(out_txt, max_bytes)
        err_s, _ = _cap_shell_output(err_txt, max_bytes)
        return out_s, err_s
```

- [ ] **Step 4: Mark ReattachedBackgroundShell as detached**

In `packages/ziro-core/src/ziro/tools/shell.py`, immediately after the `class ReattachedBackgroundShell:` docstring, add:

```python
    # A recovered shell was detached by definition: it outlived the process that
    # spawned it. It is never awaited inline, so it needs no wait()/read_all().
    detached = True
```

- [ ] **Step 5: Run test to verify it passes**

Run: `python -m pytest tests/test_shell.py -k "wait_returns_exit_code or wait_survives or read_all_ignores" -v`
Expected: PASS, 3 tests

- [ ] **Step 6: Typecheck and commit**

Run: `mypy .`
Expected: no new errors.

```bash
git add packages/ziro-core/src/ziro/tools/shell.py tests/test_shell.py
git commit -m "feat(shell): BackgroundShell wait/read_all/exit_code/detached"
```

---

### Task 3: Collapse the shell tools

**Files:**
- Modify: `packages/ziro-core/src/ziro/tools/shell.py:731-934`
- Test: `tests/test_shell.py`, `tests/test_bg_shell_store.py`, `tests/test_bg_shell_recovery.py`

**Interfaces:**
- Consumes: `resolve_background` (Task 1); `BackgroundShell.wait/read_all/exit_code/detached` (Task 2).
- Produces: `make_shell_tool(cfg)` returns exactly `[run_shell, read_shell, kill_shell]`, with `run_shell(command, config, background: bool = False, cwd: str | None = None)`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_shell.py`:

```python
# --------------------------------------------------------------------------- #
# Collapsed shell tool surface (spec 2026-07-27)
# --------------------------------------------------------------------------- #
def test_shell_tool_surface_is_three_tools():
    from ziro.tools.shell import make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    names = {t.name for t in make_shell_tool(ShellConfig(enabled=True))}
    assert names == {"run_shell", "read_shell", "kill_shell"}


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_inline_run_returns_output_and_deregisters(tmp_path):
    from ziro.tools.shell import _BG, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(enabled=True, interpreter="bash", workdir=str(tmp_path))
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        out = await _invoke(tools["run_shell"], {"command": "echo HELLO"}, "inline-1")
        leftover = dict(_BG.get("inline-1", {}))
        return out, leftover

    out, leftover = asyncio.run(_go())
    assert "exit_code=0" in out
    assert "HELLO" in out
    assert leftover == {}, "an inline run must not linger in the registry"


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_auto_escalates_to_handle_and_leaves_process_alive(tmp_path):
    from ziro.tools.shell import _BG, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", workdir=str(tmp_path),
        background="auto", timeout_s=0.3,
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        out = await _invoke(
            tools["run_shell"], {"command": "sleep 2; echo LATE"}, "esc-1"
        )
        handle = out.split("'")[1]
        bg = _BG["esc-1"][handle]
        alive, detached = bg.running, bg.detached
        killed = await _invoke(tools["kill_shell"], {"handle": handle}, "esc-1")
        return out, alive, detached, killed

    out, alive, detached, killed = asyncio.run(_go())
    assert "still running" in out
    assert alive is True and detached is True
    assert "Killed" in killed


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_never_kills_on_timeout(tmp_path):
    from ziro.tools.shell import _BG, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", workdir=str(tmp_path),
        background="never", timeout_s=0.3,
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        out = await _invoke(tools["run_shell"], {"command": "sleep 5"}, "never-1")
        return out, dict(_BG.get("never-1", {}))

    out, leftover = asyncio.run(_go())
    assert "was killed" in out
    assert leftover == {}


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_never_ignores_the_background_param(tmp_path):
    from ziro.tools.shell import make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", workdir=str(tmp_path), background="never"
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        return await _invoke(
            tools["run_shell"], {"command": "echo X", "background": True}, "never-2"
        )

    out = asyncio.run(_go())
    assert "exit_code=0" in out, "background param must carry no authority under never"


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_detached_spawn_refused_when_cap_full(tmp_path):
    from ziro.tools.shell import close_bash_session, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", workdir=str(tmp_path), max_background=1
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        first = await _invoke(
            tools["run_shell"], {"command": "sleep 5", "background": True}, "cap-1"
        )
        second = await _invoke(
            tools["run_shell"], {"command": "sleep 5", "background": True}, "cap-1"
        )
        close_bash_session("cap-1")
        return first, second

    first, second = asyncio.run(_go())
    assert "Started background command" in first
    assert "background cap reached" in second


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_inline_run_does_not_consume_the_background_budget(tmp_path):
    """The whole point of counting detached runs only: a short inline command
    must succeed while the background budget is full."""
    from ziro.tools.shell import close_bash_session, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", workdir=str(tmp_path), max_background=1
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        await _invoke(
            tools["run_shell"], {"command": "sleep 5", "background": True}, "budget-1"
        )
        inline = await _invoke(tools["run_shell"], {"command": "echo OK"}, "budget-1")
        close_bash_session("budget-1")
        return inline

    inline = asyncio.run(_go())
    assert "OK" in inline and "exit_code=0" in inline


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_escalation_killed_when_cap_full(tmp_path):
    from ziro.tools.shell import close_bash_session, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", workdir=str(tmp_path),
        max_background=1, timeout_s=0.3,
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        await _invoke(
            tools["run_shell"], {"command": "sleep 5", "background": True}, "capesc-1"
        )
        escalated = await _invoke(
            tools["run_shell"], {"command": "sleep 5"}, "capesc-1"
        )
        close_bash_session("capesc-1")
        return escalated

    escalated = asyncio.run(_go())
    assert "background is full" in escalated
    assert "was killed" in escalated


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_persistent_session_kills_on_timeout_and_never_escalates(tmp_path):
    """A persistent bash is shared per thread, so there is no individual process
    to hand off. It cannot register-at-birth and must never escalate."""
    from ziro.tools.shell import _BG, close_bash_session, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", mode="host", session="persistent",
        workdir=str(tmp_path), background="auto", timeout_s=0.3,
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        out = await _invoke(tools["run_shell"], {"command": "sleep 5"}, "persist-1")
        close_bash_session("persist-1")
        return out, dict(_BG.get("persist-1", {}))

    out, registry = asyncio.run(_go())
    assert "was killed" in out
    assert "still running" not in out
    assert registry == {}, "the persistent path must never register a run"


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_persistent_session_bypassed_for_a_detached_run(tmp_path):
    """background=True falls through to the oneshot path, which CAN detach."""
    from ziro.tools.shell import close_bash_session, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", mode="host", session="persistent",
        workdir=str(tmp_path), background="auto",
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        out = await _invoke(
            tools["run_shell"], {"command": "sleep 5", "background": True}, "persist-2"
        )
        close_bash_session("persist-2")
        return out

    assert "Started background command" in asyncio.run(_go())
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_shell.py -k "three_tools or inline_run or escalat or never_kills or never_ignores or cap_full or budget or persistent_session" -v`
Expected: FAIL. `make_shell_tool` still returns four tools named `run_shell_bg` etc.

- [ ] **Step 3: Add the registry helper and detached counter**

In `packages/ziro-core/src/ziro/tools/shell.py`, add the import near the other `ziro` imports at the top:

```python
from ziro.core.background import resolve_background
```

Add this function immediately after `_next_bg_handle`:

```python
def _count_detached(thread_id: str) -> int:
    """Running DETACHED shells for a thread, the ``max_background`` cap.

    A run currently being awaited inline is registered but not detached, so it
    is excluded. Otherwise inline work would consume the background budget.
    """
    return sum(
        1
        for bg in _BG.get(thread_id, {}).values()
        if bg.running and getattr(bg, "detached", False)
    )
```

- [ ] **Step 4: Replace run_shell and run_shell_bg with one tool**

In `packages/ziro-core/src/ziro/tools/shell.py`, replace the entire block from `@tool` above `async def run_shell(` through the end of `run_shell_bg` (lines 731 to 896) with the following. The persistent-session branch is preserved verbatim from the current code and is now reached only when the run is not detaching.

```python
    async def _register(
        command: str, decision: GateDecision, env: dict, scratch: "Path | None",
        thread_id: str,
    ) -> tuple["BackgroundShell | None", str, str | None]:
        """Spawn and register a run. Every run goes through here, detached or not,
        which is what makes read/kill/escalation work for all of them.

        Returns ``(shell, handle, error)``; on spawn failure ``error`` is the
        ``[error: ...]`` string and ``shell`` is None.
        """
        handle = _next_bg_handle(thread_id)
        persist = cfg.persist_background and scratch is not None
        out_file = err_file = bg_dir = None
        out_fh = err_fh = None
        if persist:
            assert scratch is not None  # persist implies scratch is not None
            bg_dir = Path(scratch) / "bg"
            bg_dir.mkdir(parents=True, exist_ok=True)
            out_file = bg_dir / f"{handle}.out"
            err_file = bg_dir / f"{handle}.err"
            out_fh = open(out_file, "ab")
            err_fh = open(err_file, "ab")
        try:
            proc = await _spawn(
                command, decision, env, scratch=str(scratch) if scratch else "",
                stdout=out_fh or asyncio.subprocess.PIPE,
                stderr=err_fh or asyncio.subprocess.PIPE,
            )
        except Exception as exc:  # spawn failure (bad executable, OS error, ...)
            logger.warning("run_shell spawn error: {}", exc)
            return None, handle, f"[error: {exc}]"
        finally:
            # The child inherited its own fds; drop our copies so we do not pin them.
            for fh in (out_fh, err_fh):
                if fh is not None:
                    try:
                        fh.close()
                    except Exception:  # noqa: BLE001
                        pass
        meta = None
        if persist:
            import time

            from ziro.tools.procinfo import proc_identity

            ident = proc_identity(proc.pid) or {}
            meta = {
                "handle": handle,
                "pid": proc.pid,
                "create_time": ident.get("create_time"),
                "cmdline": ident.get("cmdline"),
                "command": command,
                "cwd": decision.resolved_cwd,
                "out_file": str(out_file),
                "err_file": str(err_file),
                "started_at": time.time(),
                "status": "running",
                "exit_code": None,
            }
        # ponytail: per-stream buffer ceiling = 10x the sync cap; a runaway producer
        # keeps the first N bytes and drops the rest (noted on read), never OOMs.
        bg = BackgroundShell(
            proc, command, cap=cfg.max_output_bytes * 10,
            out_file=out_file, err_file=err_file, meta=meta, bg_dir=bg_dir,
        )
        _BG.setdefault(thread_id, {})[handle] = bg
        return bg, handle, None

    def _handle_notice(handle: str, prefix: str) -> str:
        return (
            f"{prefix}\nPoll it with read_shell({handle!r}); "
            f"stop it with kill_shell({handle!r})."
        )

    @tool
    async def run_shell(
        command: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
        background: bool = False,
        cwd: str | None = None,
    ) -> str:
        """Run a shell command on the host (or in the configured sandbox). Gated by
        the permission system, so most calls require human approval. Use for local
        inspection, builds, tests, and scripted tasks. ``cwd`` is optional and
        resolves against the project root.

        Set ``background=True`` for a long-running command (dev server, watcher)
        you want to poll rather than block on: it returns a handle at once, and you
        read it with ``read_shell(handle)`` or stop it with ``kill_shell(handle)``.
        A command run in the foreground that outlives the configured timeout is not
        killed; it keeps running and you get its handle back instead.

        Note: this agent's shell policy may force foreground or background
        regardless of what you pass here.
        """
        decision, env, scratch_dir, err = _prep(config, command, cwd)
        if err is not None:
            return err
        assert decision is not None
        thread_id = (config.get("configurable") or {}).get("thread_id") or "_default"
        detach = resolve_background(cfg.background, background)

        # F27 Phase 4: persistent-session path (bash host mode only). One bash per
        # thread_id keeps cd/venv/env across calls. A shared session has no
        # individual process to hand off, so it cannot register-at-birth and never
        # escalates; a detaching run falls through to the oneshot path below.
        if (
            not detach
            and cfg.session == "persistent"
            and cfg.interpreter == "bash"
            and cfg.mode == "host"
        ):
            sess = _SESSIONS.get(thread_id)
            if sess is None:
                try:
                    sess = PersistentBashSession(
                        _resolve_bash(cfg), decision.resolved_cwd, env, cfg.timeout_s
                    )
                except Exception as exc:  # no bash located
                    logger.warning("run_shell persistent spawn error: {}", exc)
                    return f"[error: {exc}]"
                _SESSIONS[thread_id] = sess
            # Only pass an explicit per-call cwd (None means stay where the session
            # is, so a prior `cd` persists, which is the point of the session).
            try:
                out_raw, code = await sess.run(command, cwd)
            except asyncio.TimeoutError:
                sess.close()
                _SESSIONS.pop(thread_id, None)
                return f"[timeout: command exceeded {cfg.timeout_s}s and was killed]"
            except Exception as exc:  # session died mid-command, drop it and report
                logger.warning("run_shell persistent session error: {}", exc)
                sess.close()
                _SESSIONS.pop(thread_id, None)
                return f"[error: {exc}]"
            out_txt = out_raw.replace("\r\n", "\n")
            out_s, _ = _cap_shell_output(out_txt, cfg.max_output_bytes)
            parts = [f"exit_code={code}"]
            if out_s.strip():
                parts.append(f"output:\n{out_s}")  # stdout+stderr merged in this mode
            return "\n".join(parts)

        if detach and _count_detached(thread_id) >= cfg.max_background:
            return (
                f"[background cap reached: {cfg.max_background} concurrent background "
                f"shells; wait for one to finish or kill_shell one]"
            )

        bg, handle, spawn_err = await _register(
            command, decision, env, scratch_dir, thread_id
        )
        if spawn_err is not None:
            return spawn_err
        assert bg is not None

        if detach:
            bg.detached = True
            return _handle_notice(
                handle, f"Started background command as {handle!r} (still running)."
            )

        def _drop_and_kill() -> None:
            _BG.get(thread_id, {}).pop(handle, None)
            bg.close()

        try:
            await asyncio.wait_for(bg.wait(), cfg.timeout_s)
        except asyncio.TimeoutError:
            if cfg.background == "never":
                _drop_and_kill()
                return f"[timeout: command exceeded {cfg.timeout_s}s and was killed]"
            if _count_detached(thread_id) >= cfg.max_background:
                _drop_and_kill()
                return (
                    f"[timeout: exceeded {cfg.timeout_s}s; background is full "
                    f"({cfg.max_background}/{cfg.max_background}), so the command was "
                    f"killed. Kill one with kill_shell(<handle>) and retry.]"
                )
            bg.detached = True
            return _handle_notice(
                handle,
                f"[timeout: exceeded {cfg.timeout_s}s; still running as {handle!r}.]",
            )

        out_s, err_s = await bg.read_all(cfg.max_output_bytes)
        _BG.get(thread_id, {}).pop(handle, None)
        parts = [f"exit_code={bg.exit_code}"]
        if out_s.strip():
            parts.append(f"stdout:\n{out_s}")
        if err_s.strip():
            parts.append(f"stderr:\n{err_s}")
        return "\n".join(parts)
```

- [ ] **Step 5: Rename the read and kill tools**

In the same file, rename `read_shell_bg` to `read_shell` and `kill_shell_bg` to `kill_shell`, leaving their bodies unchanged except for the two return strings and the final return list:

```python
    @tool
    async def read_shell(
        handle: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Read output produced by a running command SINCE THE LAST read (or since
        it started, on the first read). Returns its running/finished status and,
        once finished, its exit code. Call repeatedly to follow a long command."""
```

```python
    @tool
    async def kill_shell(
        handle: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Kill a running command (and its child processes) and drop its handle."""
```

Change the last line of `make_shell_tool` from:

```python
    return [run_shell, run_shell_bg, read_shell_bg, kill_shell_bg]
```

to:

```python
    return [run_shell, read_shell, kill_shell]
```

- [ ] **Step 6: Run the new tests**

Run: `python -m pytest tests/test_shell.py -v`
Expected: PASS, including the Task 2 tests that were blocked.

- [ ] **Step 7: Update the two other shell test files**

In `tests/test_bg_shell_store.py` and `tests/test_bg_shell_recovery.py`, replace every `run_shell_bg` with `run_shell` plus `"background": True` in the args dict, every `read_shell_bg` with `read_shell`, and every `kill_shell_bg` with `kill_shell`. For example:

```python
        started = await _invoke(
            run_bg, {"command": "sleep 5"}, tid
        )
```

becomes:

```python
        started = await _invoke(
            run_tool, {"command": "sleep 5", "background": True}, tid
        )
```

Any local helper that unpacks four tools from `make_shell_tool` now unpacks three.

- [ ] **Step 8: Run the full shell suite**

Run: `python -m pytest tests/test_shell.py tests/test_bg_shell_store.py tests/test_bg_shell_recovery.py -v`
Expected: PASS

- [ ] **Step 9: Typecheck and commit**

Run: `mypy .`
Expected: no new errors.

```bash
git add packages/ziro-core/src/ziro/tools/shell.py tests/test_shell.py tests/test_bg_shell_store.py tests/test_bg_shell_recovery.py
git commit -m "feat(shell): collapse run_shell_bg into run_shell with register-at-birth"
```

---

### Task 4: Orchestrator support for inline-awaited children

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py:466-573`
- Test: `tests/test_background_subagents.py` (append)

**Interfaces:**
- Consumes: `SpawnPolicy.background`, `SpawnPolicy.timeout_s` (Task 1).
- Produces:
  - `BackgroundSubagent.detached: bool`, `BackgroundSubagent.mark_running() -> None`, `async BackgroundSubagent.wait() -> None`
  - `start_background_subagent(..., detached: bool = True, gate_parallel: bool = False) -> str`
  - `get_background_subagent(thread_id: str, handle: str) -> BackgroundSubagent | None`
  - `drop_background_subagent(thread_id: str, handle: str) -> None` (pop without cancelling)
  - `count_background_subagents` now counts running **and** detached runs only

- [ ] **Step 1: Write the failing test**

Append to `tests/test_background_subagents.py`:

```python
# --------------------------------------------------------------------------- #
# Inline-awaited children (spec 2026-07-27)
# --------------------------------------------------------------------------- #
def test_wait_returns_after_completion(monkeypatch):
    monkeypatch.setattr(orch, "run_subagent", _fake_run("inline-done"))

    async def go():
        h = orch.start_background_subagent(
            "scout", "t", state={}, config={"configurable": {"thread_id": "w1"}},
            spawn_ctx=None, policy=SpawnPolicy(), detached=False,
        )
        bg = orch.get_background_subagent("w1", h)
        await bg.wait()
        status, result = bg.status, bg.result
        orch.drop_background_subagent("w1", h)
        return status, result, orch.get_background_subagent("w1", h)

    status, result, gone = asyncio.run(go())
    assert status == "completed" and result.summary == "inline-done"
    assert gone is None


def test_wait_survives_caller_timeout(monkeypatch):
    async def slow(agent_id, task, *, state, config, spawn_ctx, policy):
        await asyncio.sleep(0.5)
        return SubagentRunResult(
            run_id="r", agent_id=agent_id, status="completed", summary="late"
        )

    monkeypatch.setattr(orch, "run_subagent", slow)

    async def go():
        h = orch.start_background_subagent(
            "scout", "t", state={}, config={"configurable": {"thread_id": "w2"}},
            spawn_ctx=None, policy=SpawnPolicy(), detached=False,
        )
        bg = orch.get_background_subagent("w2", h)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(bg.wait(), 0.05)
        alive = bg.status == "running"
        await bg.wait()
        orch.close_subagent_bg("w2")
        return alive, bg.status, bg.result

    alive, status, result = asyncio.run(go())
    assert alive is True
    assert status == "completed" and result.summary == "late"


def test_inline_child_does_not_count_against_max_background(monkeypatch):
    async def slow(agent_id, task, *, state, config, spawn_ctx, policy):
        await asyncio.sleep(0.5)
        return SubagentRunResult(
            run_id="r", agent_id=agent_id, status="completed", summary="x"
        )

    monkeypatch.setattr(orch, "run_subagent", slow)

    async def go():
        orch.start_background_subagent(
            "scout", "t", state={}, config={"configurable": {"thread_id": "w3"}},
            spawn_ctx=None, policy=SpawnPolicy(), detached=False,
        )
        inline_count = orch.count_background_subagents("w3")
        orch.start_background_subagent(
            "scout", "t", state={}, config={"configurable": {"thread_id": "w3"}},
            spawn_ctx=None, policy=SpawnPolicy(), detached=True,
        )
        both = orch.count_background_subagents("w3")
        orch.close_subagent_bg("w3")
        return inline_count, both

    inline_count, both = asyncio.run(go())
    assert inline_count == 0, "an inline child must not consume the bg budget"
    assert both == 1


def test_gate_parallel_holds_queued_children_out_of_the_running_count(monkeypatch):
    async def slow(agent_id, task, *, state, config, spawn_ctx, policy):
        await asyncio.sleep(0.4)
        return SubagentRunResult(
            run_id="r", agent_id=agent_id, status="completed", summary="x"
        )

    monkeypatch.setattr(orch, "run_subagent", slow)

    async def go():
        policy = SpawnPolicy(max_parallel=2, max_background=4)
        for _ in range(5):
            orch.start_background_subagent(
                "scout", "t", state={},
                config={"configurable": {"thread_id": "w4"}},
                spawn_ctx=None, policy=policy, detached=True, gate_parallel=True,
            )
        await asyncio.sleep(0.05)  # let the first batch acquire the semaphore
        running = orch.count_background_subagents("w4")
        orch.close_subagent_bg("w4")
        return running

    running = asyncio.run(go())
    assert running == 2, "queued children must not count as running"
```

Add `import pytest` to the imports at the top of the file if it is not already there.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_background_subagents.py -k "wait_returns or wait_survives or inline_child or gate_parallel" -v`
Expected: FAIL with `AttributeError: module 'ziro.subagents.orchestrator' has no attribute 'get_background_subagent'`

- [ ] **Step 3: Extend BackgroundSubagent**

In `packages/ziro-core/src/ziro/subagents/orchestrator.py`, replace `BackgroundSubagent.__init__` and add three members:

```python
    def __init__(
        self,
        coro,
        run_id: str,
        on_done=None,
        detached: bool = True,
        initial_status: str = "running",
    ):
        self.run_id = run_id
        self.status = initial_status  # queued | running | completed | failed | cancelled
        self.result: SubagentRunResult | None = None
        # True only when the run actually detached. A child awaited inline stays
        # False so it never consumes the max_background budget.
        self.detached = detached
        self._on_done = on_done
        self._task = asyncio.ensure_future(coro)
        self._task.add_done_callback(self._finish)

    def mark_running(self) -> None:
        """Flip queued to running once the parallel semaphore admits this child."""
        if self.status == "queued":
            self.status = "running"

    async def wait(self) -> None:
        """Block until this run finishes. ``shield`` keeps the run alive when the
        CALLER is cancelled, which is the escalation path (the caller wraps this
        in ``wait_for``). A crash is swallowed here because ``_finish`` has
        already recorded status and result."""
        try:
            await asyncio.shield(self._task)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - status/result already recorded
            pass
```

- [ ] **Step 4: Add the thread semaphore and extend start_background_subagent**

In the same file, add beside `_SUB_BG` / `_SUB_SEQ`:

```python
# Per-thread fan-out semaphore for detached dispatch. Sized from max_parallel on
# first use; cleared with the thread's runs in close_subagent_bg.
_SUB_SEM: dict[str, asyncio.Semaphore] = {}


def _thread_sem(thread_id: str, size: int) -> asyncio.Semaphore:
    sem = _SUB_SEM.get(thread_id)
    if sem is None:
        sem = asyncio.Semaphore(max(1, size))
        _SUB_SEM[thread_id] = sem
    return sem
```

Replace `start_background_subagent` with:

```python
def start_background_subagent(
    agent_id: str,
    task: str,
    *,
    state: dict,
    config: "RunnableConfig",
    spawn_ctx: SpawnContext,
    policy: SpawnPolicy,
    on_done=None,
    detached: bool = True,
    gate_parallel: bool = False,
) -> str:
    """Register a ``run_subagent`` run and return its ``sub_N`` handle at once.

    Every child goes through here, detached or not. A caller that wants to block
    awaits ``get_background_subagent(thread_id, handle).wait()``. Registering
    first is what makes read, kill, and timeout escalation work for a blocking
    child, which was impossible when blocking spawns bypassed the registry.

    ``state`` is snapshotted (shallow copy) so the run never reads live parent
    state later. ``gate_parallel`` routes the run through the thread's
    ``max_parallel`` semaphore and starts it in the ``queued`` status.
    """
    thread_id = (config.get("configurable") or {}).get("thread_id") or "_default"
    n = _SUB_SEQ.get(thread_id, 0) + 1
    _SUB_SEQ[thread_id] = n
    handle = f"sub_{n}"
    snapshot = dict(state)
    holder: list[BackgroundSubagent] = []

    async def _body() -> SubagentRunResult:
        # run_subagent is looked up on the module at call time so tests that
        # monkeypatch it keep working.
        if gate_parallel:
            async with _thread_sem(thread_id, policy.max_parallel):
                holder[0].mark_running()
                return await run_subagent(
                    agent_id, task, state=snapshot, config=config,
                    spawn_ctx=spawn_ctx, policy=policy,
                )
        return await run_subagent(
            agent_id, task, state=snapshot, config=config,
            spawn_ctx=spawn_ctx, policy=policy,
        )

    bg = BackgroundSubagent(
        _body(),
        run_id=f"{thread_id}::bg::{agent_id}::{n}",
        on_done=on_done,
        detached=detached,
        initial_status="queued" if gate_parallel else "running",
    )
    holder.append(bg)
    _SUB_BG.setdefault(thread_id, {})[handle] = bg
    return handle
```

The coroutine `_body()` is constructed before `holder.append(bg)` but does not execute until the loop schedules it, so `holder[0]` is always populated by then.

- [ ] **Step 5: Add the accessors and fix the counter**

In the same file, add after `read_background_subagent`:

```python
def get_background_subagent(
    thread_id: str, handle: str
) -> "BackgroundSubagent | None":
    """The live run object for a handle, or None. Used by the inline path to
    await a run it just registered."""
    return _SUB_BG.get(thread_id, {}).get(handle)


def drop_background_subagent(thread_id: str, handle: str) -> None:
    """Forget a finished run WITHOUT cancelling it. The inline path calls this
    after it has already returned the result, so the registry holds live runs
    only. ``kill_background_subagent`` is the cancelling variant."""
    _SUB_BG.get(thread_id, {}).pop(handle, None)
```

Replace `count_background_subagents` with:

```python
def count_background_subagents(thread_id: str) -> int:
    """Running DETACHED runs for a thread, the ``max_background`` cap. Queued
    children (waiting on the fan-out semaphore) and children being awaited
    inline are both excluded."""
    return sum(
        1
        for bg in _SUB_BG.get(thread_id, {}).values()
        if bg.status == "running" and bg.detached
    )
```

- [ ] **Step 6: Clear the semaphore on teardown**

In `close_subagent_bg`, add `_SUB_SEM.pop(thread_id, None)` alongside the existing per-thread cleanup, and in `close_all_subagent_bg` add `_SUB_SEM.clear()`.

- [ ] **Step 7: Run the tests**

Run: `python -m pytest tests/test_background_subagents.py -v`
Expected: PASS

- [ ] **Step 8: Typecheck and commit**

Run: `mypy .`
Expected: no new errors.

```bash
git add packages/ziro-core/src/ziro/subagents/orchestrator.py tests/test_background_subagents.py
git commit -m "feat(subagents): register-at-birth support for inline-awaited children"
```

---

### Task 5: Collapse the subagent tools

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/tool.py:80-226`
- Modify: `docs/superpowers/specs/2026-07-27-unified-background-execution-design.md` (one correction)
- Test: `tests/test_background_subagents.py` (append)

**Interfaces:**
- Consumes: `resolve_background` (Task 1); `get_background_subagent`, `drop_background_subagent`, `start_background_subagent(detached=, gate_parallel=)` (Task 4).
- Produces: `make_subagent_tools(spawn_ctx, policy)` returns exactly `[spawn_subagent, dispatch_subagents, get_subagent_transcript, read_subagent, kill_subagent]`, with `spawn_subagent(agent_id, task, tool_call_id, state, config, background: bool = False)`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_background_subagents.py`:

```python
# --------------------------------------------------------------------------- #
# Collapsed subagent tool surface (spec 2026-07-27)
# --------------------------------------------------------------------------- #
def _sub_tools(policy):
    from ziro.subagents.tool import make_subagent_tools

    return {t.name: t for t in make_subagent_tools(None, policy)}


def _text(msg):
    """Pull the ToolMessage text out of a Command update or a plain string."""
    if isinstance(msg, str):
        return msg
    updates = getattr(msg, "update", None) or {}
    messages = updates.get("messages") or []
    return messages[0].content if messages else str(msg)


async def _call(tool, args, tid, interactive=True):
    return await tool.ainvoke(
        {"type": "tool_call", "name": tool.name, "id": "x", "args": args},
        config={"configurable": {"thread_id": tid, "interactive": interactive}},
    )


def test_subagent_tool_surface_is_five_tools():
    names = set(_sub_tools(SpawnPolicy(allowed_children=["scout"])))
    assert names == {
        "spawn_subagent", "dispatch_subagents", "get_subagent_transcript",
        "read_subagent", "kill_subagent",
    }


def test_inline_spawn_returns_result_and_deregisters(monkeypatch):
    monkeypatch.setattr(orch, "run_subagent", _fake_run("inline-result"))
    tools = _sub_tools(SpawnPolicy(allowed_children=["scout"]))

    async def go():
        out = await _call(
            tools["spawn_subagent"],
            {"agent_id": "scout", "task": "t", "state": {}},
            "s1",
        )
        return _text(out), orch.list_background_subagents("s1")

    text, leftover = asyncio.run(go())
    assert "inline-result" in text
    assert leftover == []


def test_always_detaches_regardless_of_param(monkeypatch):
    monkeypatch.setattr(orch, "run_subagent", _fake_run())
    tools = _sub_tools(
        SpawnPolicy(allowed_children=["scout"], background="always")
    )

    async def go():
        out = await _call(
            tools["spawn_subagent"],
            {"agent_id": "scout", "task": "t", "state": {}, "background": False},
            "s2",
        )
        orch.close_subagent_bg("s2")
        return _text(out)

    assert "in the background as" in asyncio.run(go())


def test_headless_never_detaches(monkeypatch):
    monkeypatch.setattr(orch, "run_subagent", _fake_run("headless-result"))
    tools = _sub_tools(
        SpawnPolicy(allowed_children=["scout"], background="always")
    )

    async def go():
        out = await _call(
            tools["spawn_subagent"],
            {"agent_id": "scout", "task": "t", "state": {}, "background": True},
            "s3", interactive=False,
        )
        return _text(out)

    assert "headless-result" in asyncio.run(go())


def test_inline_spawn_escalates_on_timeout(monkeypatch):
    async def slow(agent_id, task, *, state, config, spawn_ctx, policy):
        await asyncio.sleep(2)
        return SubagentRunResult(
            run_id="r", agent_id=agent_id, status="completed", summary="late"
        )

    monkeypatch.setattr(orch, "run_subagent", slow)
    tools = _sub_tools(
        SpawnPolicy(allowed_children=["scout"], background="auto", timeout_s=0.2)
    )

    async def go():
        out = await _call(
            tools["spawn_subagent"],
            {"agent_id": "scout", "task": "t", "state": {}},
            "s4",
        )
        text = _text(out)
        handle = text.split("'")[1]
        killed = await _call(tools["kill_subagent"], {"handle": handle}, "s4")
        return text, _text(killed)

    text, killed = asyncio.run(go())
    assert "still running" in text
    assert "Killed" in killed


def test_kill_subagent_stops_a_blocking_child(monkeypatch):
    """The motivating case: a child spawned with background=False is stoppable.
    Impossible before this change, because a blocking spawn had no handle."""
    async def slow(agent_id, task, *, state, config, spawn_ctx, policy):
        await asyncio.sleep(30)
        return SubagentRunResult(
            run_id="r", agent_id=agent_id, status="completed", summary="x"
        )

    monkeypatch.setattr(orch, "run_subagent", slow)
    tools = _sub_tools(
        SpawnPolicy(allowed_children=["scout"], background="auto", timeout_s=0.2)
    )

    async def go():
        out = await _call(
            tools["spawn_subagent"],
            {"agent_id": "scout", "task": "t", "state": {}, "background": False},
            "s5",
        )
        handle = _text(out).split("'")[1]
        assert orch.get_background_subagent("s5", handle) is not None
        killed = await _call(tools["kill_subagent"], {"handle": handle}, "s5")
        return _text(killed), orch.get_background_subagent("s5", handle)

    killed, gone = asyncio.run(go())
    assert "Killed" in killed
    assert gone is None


def test_dispatch_detaches_interactively_and_blocks_headless(monkeypatch):
    monkeypatch.setattr(orch, "run_subagent", _fake_run("fan"))
    policy = SpawnPolicy(
        allowed_children=["scout"], enable_parallel=True,
        max_parallel=2, max_background=4,
    )
    tools = _sub_tools(policy)
    tasks = [{"agent_id": "scout", "task": f"t{i}"} for i in range(3)]

    async def go():
        detached = await _call(
            tools["dispatch_subagents"], {"tasks": tasks, "state": {}}, "d1"
        )
        blocking = await _call(
            tools["dispatch_subagents"], {"tasks": tasks, "state": {}}, "d2",
            interactive=False,
        )
        orch.close_subagent_bg("d1")
        return _text(detached), _text(blocking)

    detached, blocking = asyncio.run(go())
    assert "sub_1" in detached and "sub_3" in detached
    assert detached.count("sub_") >= 3
    assert "fan" in blocking
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_background_subagents.py -k "tool_surface or inline_spawn or always_detaches or headless_never or kill_subagent_stops or dispatch_detaches" -v`
Expected: FAIL, `make_subagent_tools` still returns the six-tool surface with `_bg` names.

- [ ] **Step 3: Rewrite spawn_subagent**

In `packages/ziro-core/src/ziro/subagents/tool.py`, add to the imports:

```python
import asyncio

from ziro.core.background import resolve_background
from ziro.subagents.orchestrator import (
    drop_background_subagent,
    get_background_subagent,
)
```

Keep the existing orchestrator imports; add these names to them if the module already imports from `orchestrator` as a group.

Replace the whole `spawn_subagent` definition with:

```python
    @tool
    async def spawn_subagent(
        agent_id: str,
        task: str,
        tool_call_id: Annotated[str, InjectedToolCallId],
        state: Annotated[dict, InjectedState],
        config: Annotated[RunnableConfig, InjectedToolArg],
        background: bool = False,
    ) -> Command:
        """Delegate a self-contained subtask to a specialized child agent that runs
        in ISOLATED context and returns one concise result. The child CANNOT see
        this conversation; pass everything it needs in `task`. Use for research,
        review, or focused work you want kept out of this context.

        Set ``background=True`` for a long subtask you do not want to block this
        turn on: it returns a handle at once, and you read it with
        ``read_subagent(handle)`` or stop it with ``kill_subagent(handle)``. A
        child run in the foreground that outlives the configured timeout is not
        cancelled; it keeps running and you get its handle back instead.

        Note: this agent's subagent policy may force foreground or background
        regardless of what you pass here, and a headless run always blocks.
        """
        gate = _plugin_gate(agent_id, config)
        if gate is not None:
            return Command(update={"messages": [ToolMessage(gate, tool_call_id=tool_call_id)]})
        configurable = config.get("configurable") or {}
        thread_id = configurable.get("thread_id") or "_default"
        # Headless has no event loop after turn end, so a detached child would
        # have nothing to poll. Headless is therefore always `never`.
        interactive = bool(configurable.get("interactive"))
        detach = interactive and resolve_background(policy.background, background)

        if detach and count_background_subagents(thread_id) >= policy.max_background:
            return Command(update={"messages": [ToolMessage(
                f"[background cap reached: {policy.max_background} concurrent "
                f"subagents; wait for one to finish or kill_subagent one]",
                tool_call_id=tool_call_id,
            )]})

        handle = start_background_subagent(
            agent_id, task, state=state, config=config,
            spawn_ctx=spawn_ctx, policy=policy,
            on_done=getattr(spawn_ctx, "on_subagent_done", None),
            detached=detach,
        )
        if detach:
            return Command(update={"messages": [ToolMessage(
                f"Started subagent '{agent_id}' in the background as {handle!r} "
                f"(still running). Poll with read_subagent({handle!r}); "
                f"stop with kill_subagent({handle!r}).",
                tool_call_id=tool_call_id,
            )]})

        bg = get_background_subagent(thread_id, handle)
        assert bg is not None  # just registered
        try:
            await asyncio.wait_for(bg.wait(), policy.timeout_s)
        except asyncio.TimeoutError:
            # Headless cannot poll a handle, and `never` opted out of detaching,
            # so both cancel instead of escalating.
            if not interactive or policy.background == "never":
                kill_background_subagent(thread_id, handle)
                return Command(update={"messages": [ToolMessage(
                    f"[subagent '{agent_id}' exceeded {policy.timeout_s}s and was "
                    f"cancelled]",
                    tool_call_id=tool_call_id,
                )]})
            if count_background_subagents(thread_id) >= policy.max_background:
                kill_background_subagent(thread_id, handle)
                return Command(update={"messages": [ToolMessage(
                    f"[subagent '{agent_id}' exceeded {policy.timeout_s}s; background "
                    f"is full ({policy.max_background}/{policy.max_background}), so it "
                    f"was cancelled. Kill one with kill_subagent(<handle>) and retry.]",
                    tool_call_id=tool_call_id,
                )]})
            bg.detached = True
            return Command(update={"messages": [ToolMessage(
                f"[subagent '{agent_id}' exceeded {policy.timeout_s}s; still running "
                f"as {handle!r}. Poll with read_subagent({handle!r}); stop with "
                f"kill_subagent({handle!r}).]",
                tool_call_id=tool_call_id,
            )]})

        result = bg.result
        drop_background_subagent(thread_id, handle)
        if result is None:
            return Command(update={"messages": [ToolMessage(
                f"[subagent '{agent_id}' {bg.status} with no result]",
                tool_call_id=tool_call_id,
            )]})
        return Command(update={
            "messages": [ToolMessage(_render(result), tool_call_id=tool_call_id)],
            "subagent_runs": [result.to_ref()],  # _append_runs dedupes by run_id
        })
```

- [ ] **Step 4: Rewrite dispatch_subagents**

Replace the body of `dispatch_subagents` after the existing `enable_parallel` refusal and the plugin-gate `blocked` check with:

```python
        configurable = config.get("configurable") or {}
        interactive = bool(configurable.get("interactive"))
        if not interactive:
            # Headless: no loop survives turn end, so gather inline as before.
            results = await run_subagents(
                tasks, state=state, config=config, spawn_ctx=spawn_ctx, policy=policy
            )
            return Command(update={
                "messages": [ToolMessage(_render_many(results), tool_call_id=tool_call_id)],
                "subagent_runs": [r.to_ref() for r in results],
            })

        # Interactive: every child detaches. max_parallel still bounds how many
        # RUN at once (the thread semaphore); the rest sit queued, which is why
        # queued runs are excluded from the max_background count.
        handles = [
            start_background_subagent(
                str(t["agent_id"]), str(t["task"]), state=state, config=config,
                spawn_ctx=spawn_ctx, policy=policy,
                on_done=getattr(spawn_ctx, "on_subagent_done", None),
                detached=True, gate_parallel=True,
            )
            for t in tasks
        ]
        listing = "\n".join(
            f"  {h}: {t['agent_id']}" for h, t in zip(handles, tasks)
        )
        return Command(update={"messages": [ToolMessage(
            f"Dispatched {len(handles)} subagents in the background "
            f"({policy.max_parallel} run at a time):\n{listing}\n"
            f"Poll each with read_subagent(<handle>); stop one with "
            f"kill_subagent(<handle>).",
            tool_call_id=tool_call_id,
        )]})
```

Update the `dispatch_subagents` docstring to:

```python
        """Parallel fan-out: run several children concurrently. tasks=[{agent_id, task}].
        Gated by enable_parallel; max_parallel bounds how many run at once. Returns a
        handle per child, which you poll with read_subagent(handle). A headless run
        blocks and returns one result block per child instead. Prefer spawn_subagent
        for a single child."""
```

- [ ] **Step 5: Rename read and kill, and fix the tool list**

Rename `read_subagent_bg` to `read_subagent` and `kill_subagent_bg` to `kill_subagent`. Update their return strings so they no longer say "background subagent" where the run may have been inline:

```python
    @tool
    async def read_subagent(
        handle: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Read a running child's status; once finished, its concise result. Use
        get_subagent_transcript(run_id) for the full transcript if needed."""
        thread_id = (config.get("configurable") or {}).get("thread_id") or "_default"
        status, result = read_background_subagent(thread_id, handle)
        if status == "unknown":
            return f"[no such subagent: {handle!r}]"
        if result is not None:  # completed / failed / terminal
            return _render(result)
        return f"[subagent {handle} {status}]"

    @tool
    async def kill_subagent(
        handle: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Cancel a running child and drop its handle. Works whether it was
        started in the background or is being awaited by this turn."""
        thread_id = (config.get("configurable") or {}).get("thread_id") or "_default"
        if kill_background_subagent(thread_id, handle):
            return f"Killed subagent {handle!r}."
        return f"[no such subagent: {handle!r}]"
```

Replace the trailing tool-list block (the `tools = [...]` through `return tools` at the end of `make_subagent_tools`) with:

```python
    # Every tool registers unconditionally. Gating read/kill on a background flag
    # is what made a blocking child unstoppable.
    return [
        spawn_subagent, dispatch_subagents, get_subagent_transcript,
        read_subagent, kill_subagent,
    ]
```

The `spawn_subagent.description` child-menu append stays; delete the `spawn_subagent_bg.description` append along with the tool.

- [ ] **Step 6: Run the tests**

Run: `python -m pytest tests/test_background_subagents.py -v`
Expected: PASS

- [ ] **Step 7: Correct one claim in the spec**

The spec says the `__pending_j` synthetic-state hack in `run_subagents` deletes. It does not: headless dispatch still uses that gather path, and its per-child `max_spawns_per_thread` check reads `len(state["subagent_runs"])`, which the registry does not feed. Removing it would mean rewiring the cap check, which is out of scope.

In `docs/superpowers/specs/2026-07-27-unified-background-execution-design.md`, in the "Core invariant" section, replace the third bullet:

```markdown
- The synthetic `__pending_j` state entries that `run_subagents` fabricates to
  keep parallel spawns under `max_spawns_per_thread` survive, but only on the
  headless path. Interactive fan-out no longer calls `run_subagents` at all, so
  the hack stops being reachable in the common case.
```

And in the "dispatch_subagents" subsection under "Execution model", replace the trailing sentence about the hack deleting with:

```markdown
Headless: falls back to today's `run_subagents` gather, returning N results.
That path keeps its `__pending_j` synthetic-state entries, because its per-child
`max_spawns_per_thread` check reads parent state rather than the registry.
```

- [ ] **Step 8: Typecheck and commit**

Run: `mypy .`
Expected: no new errors.

```bash
git add packages/ziro-core/src/ziro/subagents/tool.py tests/test_background_subagents.py docs/superpowers/specs/2026-07-27-unified-background-execution-design.md
git commit -m "feat(subagents): collapse spawn_subagent_bg into spawn_subagent"
```

---

### Task 6: Agent configuration

**Files:**
- Modify: `packages/ziro-core/src/ziro/agents/{default,coder,analyst,researcher}/shell_policy.yaml`
- Modify: `packages/ziro-core/src/ziro/agents/{default,coder,analyst,researcher,architect,product_manager,writer}/subagent_policy.yaml`
- Modify: `packages/ziro-core/src/ziro/agents/{default,coder,analyst,researcher}/permissions.yaml`
- Test: `tests/test_agent_config_background.py` (new)

**Interfaces:**
- Consumes: `ShellConfig` and `SpawnPolicy` fields (Task 1); the collapsed permission strings (Tasks 3 and 5).
- Produces: no new code interfaces. Shipped agents load with the new keys.

- [ ] **Step 1: Write the failing test**

Create `tests/test_agent_config_background.py`:

```python
"""Shipped agent profiles use the collapsed background config (spec 2026-07-27)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

AGENTS = Path("packages/ziro-core/src/ziro/agents")
SHELL_AGENTS = ["default", "coder", "analyst", "researcher"]
SUBAGENT_AGENTS = [
    "default", "coder", "analyst", "researcher",
    "architect", "product_manager", "writer",
]
DEAD_TOOLS = {
    "shell:run_shell_bg", "shell:read_shell_bg", "shell:kill_shell_bg",
}


@pytest.mark.parametrize("agent", SHELL_AGENTS)
def test_shell_policy_has_background_keys(agent):
    cfg = yaml.safe_load((AGENTS / agent / "shell_policy.yaml").read_text())
    assert cfg["background"] in {"auto", "always", "never"}
    assert cfg["timeout_s"] == 120


@pytest.mark.parametrize("agent", SUBAGENT_AGENTS)
def test_subagent_policy_has_background_keys(agent):
    cfg = yaml.safe_load((AGENTS / agent / "subagent_policy.yaml").read_text())
    assert cfg["background"] in {"auto", "always", "never"}
    assert cfg["timeout_s"] == 300
    assert "enable_background" not in cfg
    assert cfg["max_parallel"] <= cfg["max_background"]


@pytest.mark.parametrize("agent", SHELL_AGENTS)
def test_permissions_have_no_dead_bg_entries(agent):
    cfg = yaml.safe_load((AGENTS / agent / "permissions.yaml").read_text())
    listed = set()
    for key in ("allow", "ask", "deny", "dangerous_default_deny"):
        listed.update(cfg.get(key) or [])
    assert not (listed & DEAD_TOOLS), f"{agent} still lists a deleted tool"


def test_default_agent_still_hitl_gates_shell():
    cfg = yaml.safe_load((AGENTS / "default" / "permissions.yaml").read_text())
    assert "shell:run_shell" in (cfg.get("ask") or [])
    allow = set(cfg.get("allow") or [])
    assert {"shell:run_shell", "shell:read_shell", "shell:kill_shell"} <= allow
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_agent_config_background.py -v`
Expected: FAIL with `KeyError: 'background'`

- [ ] **Step 3: Update the four shell_policy.yaml files**

In each of `default`, `coder`, `analyst`, `researcher`, change the limits block from:

```yaml
timeout_s: 30
max_output_bytes: 16000
```

to:

```yaml
# 120s matches Claude Code's Bash default. A command that outlives this is not
# killed under background: auto; it keeps running and you get its handle back.
timeout_s: 120
max_output_bytes: 16000

# auto | always | never. auto honors the model's `background` param; always and
# never override it, so the param carries no authority once one is set.
background: auto
max_background: 4       # concurrent DETACHED shells; inline runs do not count
```

- [ ] **Step 4: Update the seven subagent_policy.yaml files**

In each of `default`, `coder`, `analyst`, `researcher`, `architect`, `product_manager`, `writer`, replace the block:

```yaml
enable_background: true
max_background: 4
```

(and the surrounding comment lines that mention `enable_background`) with:

```yaml
# auto | always | never. auto honors the model's `background` param; always and
# never override it. Headless is always equivalent to never: no event loop
# survives turn end, so a detached child would have nothing to poll.
background: auto
timeout_s: 300          # inline wait budget; on expiry the handle comes back
max_background: 4       # concurrent DETACHED children; inline runs do not count
```

Keep each file's existing `notify_on_completion` and `auto_reinvoke` lines unchanged. Keep `max_parallel: 3`, which satisfies `max_parallel <= max_background`.

- [ ] **Step 5: Update the four permissions.yaml files**

In `coder`, `analyst`, and `researcher`, replace:

```yaml
allow: ["shell:run_shell", "shell:run_shell_bg", "shell:read_shell_bg",
        "shell:kill_shell_bg", "fs_write:*"]
```

with (drop `fs_write:*` from the `researcher` entry, which does not have it today):

```yaml
allow: ["shell:run_shell", "shell:read_shell", "shell:kill_shell", "fs_write:*"]
```

In `default/permissions.yaml`, delete the `- "shell:run_shell_bg"` line from `ask:` and replace the three background lines in `allow:` so the block reads:

```yaml
allow:
  - "rag:*"                       # local read-only tools always allowed
  - "memory:*"
  - "tasks:*"
  - "shell:run_shell"             # lifts the shell:* dangerous-default-deny (gated by ask above)
  # Reading or stopping a run the human already approved needs no second modal.
  # One gate now covers foreground and background: run_shell took over run_shell_bg.
  - "shell:read_shell"
  - "shell:kill_shell"
```

- [ ] **Step 6: Run the tests**

Run: `python -m pytest tests/test_agent_config_background.py -v`
Expected: PASS

- [ ] **Step 7: Run the whole suite**

Run: `python -m pytest tests/ -q`
Expected: PASS. Any failure here is a profile-loading test that asserted on `enable_background`; fix it to assert on `background`.

- [ ] **Step 8: Commit**

```bash
git add packages/ziro-core/src/ziro/agents tests/test_agent_config_background.py
git commit -m "feat(agents): move shipped profiles to the collapsed background config"
```

---

### Task 7: Documentation and cosmetic strings

**Files:**
- Modify: `AGENTS.md`
- Modify: `.claude/skills/configuring-ziro-agents/SKILL.md`
- Modify: `.claude/skills/configuring-ziro-agents/config-files-reference.md`
- Modify: `app/tui/app.py:618`
- Modify: `app/commands/builtins.py:833`

**Interfaces:**
- Consumes: the final tool names and config keys from Tasks 1 through 6.
- Produces: no code interfaces.

- [ ] **Step 1: Find every remaining reference**

Run:

```bash
grep -rn "run_shell_bg\|read_shell_bg\|kill_shell_bg\|spawn_subagent_bg\|read_subagent_bg\|kill_subagent_bg\|enable_background" --include=*.md --include=*.py --include=*.yaml . | grep -v "docs/superpowers/specs/2026-07-24\|docs/superpowers/plans/2026-07-24"
```

Expected: hits in `AGENTS.md`, the two skill files, `app/tui/app.py`, `app/commands/builtins.py`. The two 2026-07-24 documents are historical records and are deliberately excluded.

- [ ] **Step 2: Fix the TUI string**

In `app/tui/app.py:618`, change:

```python
            f"run_id {msg.run_id}. Read its result with read_subagent_bg or "
```

to:

```python
            f"run_id {msg.run_id}. Read its result with read_subagent or "
```

- [ ] **Step 3: Fix the command docstring**

In `app/commands/builtins.py:833`, change the sentence naming the old tools to:

```python
    (``run_shell(background=True)``) + background subagents
    (``spawn_subagent(background=True)``), so anyone
```

- [ ] **Step 4: Update AGENTS.md**

Replace the background-execution section's tool list with the collapsed surface and add the routing rule:

```markdown
Background execution is one tool per surface, not a foreground/background pair.
`run_shell(command, background=False)` and
`spawn_subagent(agent_id, task, background=False)` both register their run at
birth, then either return a handle or await it up to `timeout_s`. Read and stop
any run with `read_shell` / `kill_shell` and `read_subagent` / `kill_subagent`,
whether or not it was started in the background.

Routing is config-first. `shell_policy.background` and
`subagent_policy.background` take `auto | always | never`: `auto` honors the
model's `background` param, `always` and `never` override it. A foreground run
that outlives `timeout_s` is not killed under `auto`; it keeps running and its
handle comes back instead. Headless is always equivalent to `never`, because no
event loop survives turn end.
```

- [ ] **Step 5: Update the skill docs**

In `.claude/skills/configuring-ziro-agents/SKILL.md` and `config-files-reference.md`, replace every `enable_background: true` example with:

```yaml
background: auto        # auto | always | never
timeout_s: 300          # inline wait budget before the handle comes back
max_background: 4       # concurrent DETACHED children; inline runs do not count
```

and replace every mention of `run_shell_bg` / `spawn_subagent_bg` with the collapsed form plus its `background=True` argument. In the shell section, document `background` and the new `timeout_s: 120` default the same way.

- [ ] **Step 6: Verify nothing stale remains**

Run:

```bash
grep -rn "run_shell_bg\|read_shell_bg\|kill_shell_bg\|spawn_subagent_bg\|read_subagent_bg\|kill_subagent_bg\|enable_background" --include=*.md --include=*.py --include=*.yaml . | grep -v "docs/superpowers/specs/2026-07-24\|docs/superpowers/plans/2026-07-24"
```

Expected: no output.

- [ ] **Step 7: Full suite and typecheck**

Run: `python -m pytest tests/ -q && mypy .`
Expected: PASS, no new mypy errors.

- [ ] **Step 8: Commit**

```bash
git add AGENTS.md .claude/skills/configuring-ziro-agents app/tui/app.py app/commands/builtins.py
git commit -m "docs(background): document the collapsed tool surface and routing config"
```

---

## Verification

After Task 7, confirm the whole design landed:

- [ ] `python -m pytest tests/ -q` passes
- [ ] `mypy .` is green
- [ ] A shell agent's tool list has exactly `run_shell`, `read_shell`, `kill_shell`
- [ ] A subagent-capable agent's list has exactly `spawn_subagent`, `dispatch_subagents`, `get_subagent_transcript`, `read_subagent`, `kill_subagent`
- [ ] `kill_subagent` stops a child spawned with `background=False` (`test_kill_subagent_stops_a_blocking_child`)
- [ ] A foreground command outliving `timeout_s` returns a handle and stays alive (`test_auto_escalates_to_handle_and_leaves_process_alive`)
- [ ] `background: never` still kills on timeout (`test_never_kills_on_timeout`)
- [ ] An inline run does not consume the background budget (`test_inline_run_does_not_consume_the_background_budget`)
- [ ] `session: persistent` kills on timeout and never registers a run (`test_persistent_session_kills_on_timeout_and_never_escalates`)
- [ ] A config with `max_parallel > max_background` loads clamped (`test_spawn_policy_clamps_max_parallel_to_max_background`)
