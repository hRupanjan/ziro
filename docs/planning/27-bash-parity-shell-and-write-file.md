# Bash-Parity Shell + `write_file` Tool Plan

> ## ✅ STATUS: PROPOSED — post-incident hardening of F10
>
> This plan is motivated by a concrete production failure (Langfuse session
> `test-92`, 2026-06-30). It **supersedes the "Cross-platform shell invocation"
> section of [`10-shell-execution.md`](10-shell-execution.md)** (which prescribed
> pinning `shell_executable` to `bash.exe` — that approach does **not** actually
> yield bash on Windows; see [Why `shell_executable` is not
> enough](#why-shell_executable-is-not-enough)).
>
> **Design intent:** make `run_shell` behave like the **Claude Code / Claude
> Desktop bash tool** — one predictable POSIX/bash contract on every host — and
> give the model a first-class **file-write primitive** so it never has to
> materialize files by escaping source through `python -c`. Two structural fixes
> plus two defense-in-depth backstops.

---

## Context

### The incident (why this plan exists)

Session `test-92` ran a `researcher`-style agent against the task: *"research the
4 best bio science colleges in Kolkata and prepare me a PDF in the `tmp`
directory."* The agent did the **right** things up front — it called
`search_skills` (found `pdf`), `load_skill_ref`, planned with `write_todos`, and
ran the research via `dispatch_subagents`. Then it tried to create the PDF.

The `pdf` skill correctly says to generate the document with `reportlab`. The
optimum path from there is: **write a `build_pdf.py` script to disk, then
`run_shell python build_pdf.py`.** The agent never reached step two, because the
framework gives it **no way to do step one**:

- The `fs` toolset ([`app/fs/tools.py`](../../app/fs/tools.py)) is **read-only** —
  `read_file`, `grep`, `glob_files`. There is no `write_file`/`edit_file`.
- So the only primitive that can put a file on disk is `run_shell`.

The model improvised the worst viable encoding —
`python -c "open('build_pdf.py','wb').write(b'<entire reportlab program>')"` —
nesting Python source inside a bytes literal inside a shell-quoted `-c` argument.
That triple-nested quoting is what it then fought: **166 of ~186 tool calls were
`run_shell`**, with repeated `SyntaxError: unterminated string literal` /
`invalid syntax. Perhaps you forgot a comma?` The run was **stopped manually by
the user** after ~14 minutes; it did **not** self-terminate.

A second, compounding cause is visible in the tool output: every captured stream
carried Windows `\r\n` line endings, and the model's bash-style escaping (`\'`,
`b'...'`) misbehaved — because `run_shell` was feeding its command strings to
**`cmd.exe`**, not bash. The model reasons in bash (its training prior); the tool
executed in cmd.exe. That mismatch is the deeper trap.

### Three root causes

1. **No file-write tool.** File creation is forced through the shell.
2. **`run_shell` is not bash.** It inherits the host's default shell
   (`/bin/sh` on POSIX, `cmd.exe /c` on Windows) instead of presenting one
   normalized bash contract — so the model's quoting assumptions are wrong on
   Windows and subtly wrong on non-bash POSIX shells.
3. **No loop / no-progress guard.** Nothing detects N consecutive near-identical
   failing shell calls, and the **foreground** `ainvoke` sets no `recursion_limit`
   (only the queue worker (50) and subagents (25) bound it —
   [`app/queue/worker.py:185`](../../app/queue/worker.py),
   [`app/subagents/orchestrator.py:276`](../../app/subagents/orchestrator.py)). A
   stuck loop runs until a human kills it.

### What Claude Code / Desktop do specially

Both standardize the *execution contract* instead of inheriting the host's:

- **Normalize the interpreter — "there is always a bash."** Never cmd.exe /
  PowerShell. On macOS/Linux it is native bash; on Windows it locates Git Bash (or
  WSL). The model can assume POSIX/bash quoting, heredocs, `$'...'`, single-quote
  literals — everywhere. Platform-specific code is confined to *finding* bash.
  Claude Code also keeps a **persistent shell session**, so `cd`, exported vars,
  and `source .venv/bin/activate` survive across calls.
- **Normalize the whole environment — run in Linux.** Claude Desktop / Cowork
  executes its bash inside a sandboxed Ubuntu VM regardless of host, with host
  folders bind-mounted in. Host OS becomes irrelevant. DeepAgent's `mode: sandbox`
  + `sandbox_launcher` is exactly this lever.
- **A first-class Write/Edit file tool**, so file creation never touches shell
  quoting at all — the single biggest reason the `python -c` pattern never appears
  in a Claude Code transcript.

This plan brings all three to DeepAgent.

### Design decisions (locked)

| # | Decision | Choice |
|---|----------|--------|
| 1 | Shell contract | Add `interpreter: bash \| host` to `ShellConfig`. **`bash` is the recommended default** for agents that author code: one POSIX/bash contract on every OS. `host` preserves today's behavior for back-compat. |
| 2 | How bash is invoked | **`create_subprocess_exec(bash, "-lc", command)`** — the command string is handed *verbatim* to bash, which parses it. Never `create_subprocess_shell` for the bash path (see [Why `shell_executable` is not enough](#why-shell_executable-is-not-enough)). |
| 3 | Locating bash on Windows | `_resolve_bash()`: Git Bash (`…\Git\bin\bash.exe`), else `wsl bash`, else a clear error. Confined to a locator; the interface the model sees is identical. |
| 4 | File creation | New **`write_file`** + **`edit_file`** tools in the `fs` namespace (reuse `_resolve` confinement). Mutating → **ask-gated** via F06. This is the primary fix; it removes the need for quoting-heavy shell entirely. |
| 5 | Sandbox correctness | Sandbox executor runs `… {image} bash -lc <command>` so a real shell inside the container parses pipes/redirects/heredocs (today it argv-splits and loses shell features). |
| 6 | Persistent session | **Phase 4, optional.** A long-lived bash per `thread_id` (sentinel protocol) for `cd`/venv continuity + cost. Off by default; behavior-identical fallback to one-shot exec. |
| 7 | Loop backstop | A **`pre_tool` hook** (F01) trips on N consecutive failing `run_shell` calls against the same target/error-class; plus an explicit `recursion_limit` on the foreground `ainvoke` and a caught `GraphRecursionError`. |
| 8 | Skill mechanics | **Do not modify the vendored, proprietary `pdf` skill.** Steer file-creation behavior in surfaces we own: the `write_file` tool docstring, a one-line rule in the core system prompt, and (optionally) a separate first-party `pdf-report` skill that carries a reportlab template. |

### Goals / non-goals

**Goals.** Make `run_shell` quoting behave identically on Windows + POSIX; give the
model a write/edit primitive; make the optimum path (skill → write script → run
script) the path of least resistance; ensure a runaway loop fails *cheaply and
automatically*.

**Non-goals.** Replacing the F06 permission model or HITL (unchanged); a full
interactive PTY/TTY shell; changing graph topology; rewriting the sandbox security
posture (only fixing the argv→shell bug).

---

## Part A — Bash-parity `run_shell`

### Why `shell_executable` is not enough

[`10-shell-execution.md`](10-shell-execution.md) advised setting
`shell_executable` to `bash.exe`. That does **not** work, and the current code
proves it. `make_shell_tool._spawn`
([`app/tools/shell.py`](../../app/tools/shell.py)) calls:

```python
asyncio.create_subprocess_shell(command, executable=cfg.shell_executable, ...)
```

`create_subprocess_shell` builds the child via `shell=True`. On **Windows**,
CPython hardcodes the **cmd.exe calling convention**: it runs
`{executable or COMSPEC} /c {command}`. If you set `executable=bash.exe`, bash is
launched as `bash.exe /c "command"` — bash treats `/c` as a path argument and the
whole call is malformed. There is **no** way to get correct bash semantics through
`create_subprocess_shell` on Windows. (On POSIX it runs `executable -c command`,
so `executable=/bin/bash` *does* work there — which is exactly why the contract
silently diverges per-OS today.)

**The fix is to bypass the shell launcher and exec bash directly with `-lc`.**

### `_resolve_bash()` — the only platform-specific code

```python
# app/tools/shell.py
import os, shutil
from pathlib import Path

_WIN_BASH_CANDIDATES = (
    r"C:\Program Files\Git\bin\bash.exe",
    r"C:\Program Files\Git\usr\bin\bash.exe",
    r"C:\Program Files (x86)\Git\bin\bash.exe",
)

def _resolve_bash(cfg: ShellConfig) -> list[str]:
    """Return the argv prefix that runs a command string through bash, '-lc' last.
    The command is appended as a SINGLE argv element so bash does the parsing."""
    if cfg.bash_path:                       # explicit override wins
        return [cfg.bash_path, "-lc"]
    if os.name != "nt":
        return [shutil.which("bash") or "/bin/bash", "-lc"]
    for p in _WIN_BASH_CANDIDATES:          # Git Bash
        if Path(p).exists():
            return [p, "-lc"]
    if shutil.which("bash"):                # bash already on PATH (Git/MSYS/Cygwin)
        return [shutil.which("bash"), "-lc"]
    if shutil.which("wsl"):                 # WSL fallback
        return ["wsl", "bash", "-lc"]
    raise RuntimeError(
        "interpreter=bash but no bash found. Install Git for Windows or WSL, "
        "or set shell_policy.bash_path / interpreter=host."
    )
```

### Executor changes in `_spawn`

```python
# inside make_shell_tool._spawn, replacing the use_shell host branch
if cfg.mode == "sandbox":
    ...  # see Part A.4

if cfg.interpreter == "bash":
    bash = _resolve_bash(cfg)               # e.g. ["/bin/bash","-lc"] or [git_bash,"-lc"]
    return await asyncio.create_subprocess_exec(
        *bash, command,                      # command handed verbatim → bash parses it
        cwd=decision.resolved_cwd, env=env, **kwargs,
    )

# interpreter == "host" → legacy behavior (host default shell), unchanged
if cfg.use_shell:
    return await asyncio.create_subprocess_shell(
        command, executable=cfg.shell_executable, cwd=decision.resolved_cwd,
        env=env, **kwargs,
    )
return await asyncio.create_subprocess_exec(*decision.argv, cwd=decision.resolved_cwd,
                                            env=env, **kwargs)
```

Handing `command` as one argv element to `bash -lc` means **bash** tokenizes it —
heredocs (`cat <<'PY' > build_pdf.py … PY`), single-quote literals, `$'…'`, and
escaping all behave identically on every OS. The model's bash prior is finally
correct.

### Gate adjustment

In `ShellGate.check` ([`app/tools/shell.py`](../../app/tools/shell.py)), the
`shlex.split` argv-parse branch currently fires when `not use_shell or
mode==sandbox`. For `interpreter=bash` (host), **skip argv parsing** — bash does
the tokenizing, and the denylist already matches the raw command string (which is
the correct surface to scan anyway). Net: the denylist regexes in `DEFAULT_DENY`
([`app/tools/shell_models.py`](../../app/tools/shell_models.py)) keep applying to
the literal command; no behavioral regression.

### Output + environment normalization

- Strip `\r` from captured stdout/stderr before rendering so Windows CRLF stops
  leaking into the model's context (it currently sees `\r\n` everywhere and
  mis-reasons about file contents).
- Add to `env_passthrough` defaults / inject: `PYTHONUTF8=1`,
  `PYTHONIOENCODING=utf-8`, and (POSIX) `LC_ALL=C.UTF-8` so child encoding is
  deterministic across hosts. (`_scrub_env` already controls the child env.)

### Sandbox executor fix (`mode: sandbox`)

Today the sandbox path argv-splits the command and appends it to the launcher:

```python
# current — pipes/redirects/heredocs are passed as literal argv tokens, NOT interpreted
create_subprocess_exec(*launcher, *decision.argv, ...)
```

Change it to run a real shell **inside** the container:

```python
launcher = shlex.split(cfg.sandbox_launcher.format(
    workdir=gate.root, cwd=decision.resolved_cwd, image=cfg.sandbox_image),
    posix=(os.name != "nt"))
return await asyncio.create_subprocess_exec(*launcher, "bash", "-lc", command, **kwargs)
# sandbox_launcher example:
#   "docker run --rm --network none -v {workdir}:{workdir} -w {cwd} {image}"
```

This makes `mode: sandbox` the **most** platform-agnostic option (identical Linux
userland regardless of host) *and* a real isolation boundary — the natural target
for the `researcher_docker` agent (`deepagent-pdf:latest`).

### Persistent bash session (Phase 4, optional)

A `PersistentBashSession` keyed by `thread_id` keeps one `bash -lc`-style process
alive (spawned with `bash -li`), feeding commands over stdin and reading until a
unique sentinel to recover stdout + exit code:

```
write:  {command}\nprintf '\n__DA_EOF__%s__\n' "$?"\n
read stdout until /^__DA_EOF__(\d+)__$/  → captured output + exit code
```

Gives Claude Code's "`cd` and venv persist" behavior and cuts cost (no
re-establishing state every call). Off by default (`session: oneshot|persistent`);
`oneshot` is the behavior above. Timeout still kills the whole process group.

---

## Part B — `write_file` / `edit_file` (the primary fix)

New mutating tools in `make_fs_tools` ([`app/fs/tools.py`](../../app/fs/tools.py)),
reusing the existing `_resolve` confinement helper. Registered under the **`fs`**
namespace so they ride the existing discovery + permission path; gated **ask** so
a human still approves writes (mirrors the shell posture, lighter blast radius).

```python
@tool
def write_file(path: str, content: str, overwrite: bool = True) -> str:
    """Create or replace a UTF-8 text file under the project root. Writes `content`
    verbatim — no shell, no quoting. Prefer this over `run_shell` + `python -c` /
    heredocs for creating scripts, configs, reports, or data files. Parent
    directories are created. Set overwrite=False to refuse an existing file."""
    if not cfg.allow_write:
        return "[refused: file writing disabled for this agent]"
    target, reason = _resolve(path, cfg)
    if target is None:
        return reason
    data = content.encode("utf-8")
    if len(data) > cfg.max_write_bytes:
        return f"[refused: {len(data)} bytes exceeds max_write_bytes={cfg.max_write_bytes}]"
    if target.exists() and not overwrite:
        return f"[refused: file exists (overwrite=False): {path}]"
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".da-tmp")     # atomic write
    tmp.write_bytes(data)
    tmp.replace(target)
    return f"[wrote {len(data)} bytes to {path}]"

@tool
def edit_file(path: str, old: str, new: str, count: int = 1) -> str:
    """Replace an exact substring `old` with `new` in a UTF-8 text file (default:
    first occurrence; count<=0 = all). `old` must match exactly and be unique
    unless count>1/all. Use for surgical edits instead of rewriting the file."""
    if not cfg.allow_write:
        return "[refused: file writing disabled for this agent]"
    target, reason = _resolve(path, cfg)
    if target is None:
        return reason
    if not target.is_file():
        return f"[error: no such file: {path}]"
    text = target.read_bytes().decode("utf-8", "replace")
    occurrences = text.count(old)
    if occurrences == 0:
        return f"[error: `old` not found in {path}]"
    if count == 1 and occurrences > 1:
        return f"[refused: `old` matches {occurrences}× — make it unique or pass count<=0]"
    text = text.replace(old, new) if count <= 0 else text.replace(old, new, count)
    target.write_text(text, encoding="utf-8", newline="\n")
    return f"[edited {path}: replaced {occurrences if count<=0 else count} occurrence(s)]"
```

`FsConfig` ([`app/fs/models.py`](../../app/fs/models.py)) gains:

```python
allow_write: bool = True          # master switch for write_file/edit_file
max_write_bytes: int = 512_000    # mirror of max_read_bytes, larger for generated files
```

**Permission posture.** `make_fs_tools` is registered under `fs` in
[`app/tools/bootstrap.py:46-53`](../../app/tools/bootstrap.py). Reads are
default-allow; **writes must be ask-gated.** Two options:

- *(recommended)* register the mutating tools under a distinct **`fs_write`**
  namespace so the F06 policy can `ask` on `fs_write:*` while leaving `fs:*`
  (reads) on `allow` — matches the `shell:*` default-deny precedent in
  [`app/permissions/models.py`](../../app/permissions/models.py); or
- keep them in `fs` and add `fs:write_file` / `fs:edit_file` to each agent's
  `permissions.yaml` ask-list.

The default agent's `permissions.yaml` ships `fs_write:*` as **ask** (HITL on every
write) so the new power is visible and approved, like shell.

---

## Part C — Steer file-creation behavior *without* touching the `pdf` skill

**Constraint: the `pdf` skill is vendored and proprietary
([`skills/pdf/SKILL.md`](../../skills/pdf/SKILL.md) — `license: Proprietary`) and
must not be edited.** It already shows the right *method* (`reportlab`/`pypdf`); the
gap it cannot be made to fill is the *mechanics* of getting a script onto disk.
We close that gap in three surfaces we own — no change to any `skills/pdf/` file.

1. **Tool docstring (in-band, highest signal).** `write_file`'s docstring already
   says *"Prefer this over `run_shell` + `python -c` / heredocs for creating
   scripts…"*. The model sees this every time the tool is loaded — it is the
   nudge that lands closest to the decision point, and it is skill-agnostic (helps
   every format, not just PDF).
2. **One rule in the core system prompt.** Add a single line to the always-on
   prompt in [`app/graph/nodes.py`](../../app/graph/nodes.py) (near the existing
   *"Skills first"* block), e.g.:
   > *Creating files: always use `write_file` to author scripts, configs, or
   > documents, then `run_shell` to execute them. Never embed multi-line program
   > text inside `run_shell`/`python -c` or shell heredocs.*
   This governs behavior for **all** skills and tasks, and lives in our prompt, not
   the vendored skill.
3. **(Optional) A separate first-party `pdf-report` skill we own.** If we want a
   ready reportlab template, ship it as a **new** skill under
   `skills/pdf-report/` (SKILL.md + `scripts/report_template.py`) — first-party,
   freely editable, and distinct from the proprietary `pdf` skill. The loader
   already indexes any `SKILL.md` + `scripts/*.py`
   ([`skills/loader.py`](../../skills/loader.py)), so it is discoverable via
   `search_skills` and `load_skill_ref(skill_name="pdf-report", …)` with no change
   to `pdf`. This is additive and optional; (1) + (2) alone fix the failure mode.

---

## Part D — Loop / no-progress backstops (defense in depth)

Two independent guards so the *next* unforeseen loop dies cheaply:

1. **`pre_tool` loop guard (F01 hook).** Track, per thread, the recent
   `run_shell` calls. Trip when **N (default 5) consecutive** calls (a) target the
   same file *or* (b) return the same error class (`SyntaxError`,
   `unterminated string literal`, non-zero exit on the same command stem). On trip,
   short-circuit the call with a steering `ToolMessage`: *"Stop retrying variations
   of this command … use the write_file tool …"* The persona already says "Am I
   stuck repeating myself or looping? change approach" — this **enforces** it. Hooks
   fire around every tool call today ([`app/graph/nodes.py`](../../app/graph/nodes.py)),
   so this is additive. **Implemented in `app/hooks/guards.py:shell_loop_guard`**,
   wired as a `pre_tool` hook (matcher `*run_shell`) in each shell-enabled agent's
   `hooks.yaml`. It only blocks a command *similar* to the failing streak (SequenceMatcher
   ratio ≥ 0.7, or both matching the `python -c` inline-write anti-pattern), so a
   genuinely different corrective command (e.g. `python build_pdf.py`) passes — no
   deadlock.
2. **Hard recursion bound on the foreground run.** `runner._build_config()`
   ([`app/cli/runner.py:128-144`](../../app/cli/runner.py)) sets **no**
   `recursion_limit`. Add `cfg["recursion_limit"] = profile.foreground_recursion_limit`
   (default e.g. 80), and wrap the `ainvoke` loop in
   [`app/main.py:246`](../../app/main.py) / `runner` to catch
   `langgraph.errors.GraphRecursionError`, returning the partial work + a readable
   message instead of an opaque abort. (The research was already done — surfacing
   partial progress is the win.)

---

## New / changed files

| File | Change |
|------|--------|
| [`app/tools/shell_models.py`](../../app/tools/shell_models.py) | `ShellConfig`: add `interpreter: Literal["bash","host"] = "bash"`, `bash_path: str \| None = None`, `session: Literal["oneshot","persistent"] = "oneshot"`. UTF-8 env defaults. |
| [`app/tools/shell.py`](../../app/tools/shell.py) | Add `_resolve_bash`; rework `_spawn` (bash-exec path, sandbox `bash -lc` fix); CRLF strip in output render; optional `PersistentBashSession` (Phase 4). |
| [`app/fs/models.py`](../../app/fs/models.py) | `FsConfig`: add `allow_write: bool = True`, `max_write_bytes: int = 512_000`. |
| [`app/fs/tools.py`](../../app/fs/tools.py) | Add `write_file`, `edit_file` to `make_fs_tools`. |
| [`app/tools/bootstrap.py`](../../app/tools/bootstrap.py) | Register mutating fs tools under `fs_write` (or `fs`); log like the shell registration. |
| `app/agents/*/permissions.yaml` | Ship `fs_write:*` as **ask** for write-capable agents. |
| `app/agents/*/fs_policy.yaml` / `shell_policy.yaml` | Document `interpreter`, `allow_write`. |
| [`app/cli/runner.py`](../../app/cli/runner.py), [`app/main.py`](../../app/main.py) | Foreground `recursion_limit` + `GraphRecursionError` handling. |
| `app/hooks/guards.py` *(NEW)* | Loop-guard `pre_tool` callable `shell_loop_guard`; wired via each agent's `hooks.yaml`. |
| [`app/graph/nodes.py`](../../app/graph/nodes.py) | One "creating files → `write_file`, never `python -c`" line in the core system prompt. |
| `skills/pdf-report/**` *(optional, NEW first-party skill)* | Reportlab template — **does not touch the vendored `pdf` skill**. |
| `tests/` | Bash-parity, write/edit, sandbox-shell, loop-guard, cross-platform. |

### `shell_policy.yaml` (example, bash contract)

```yaml
enabled: true
mode: host
interpreter: bash        # NEW: one POSIX/bash contract on every OS
# bash_path: null        # NEW: override; null → auto-locate (Git Bash / WSL on Windows)
session: oneshot         # NEW: persistent → cd/venv survive across calls (Phase 4)
use_shell: true          # only consulted when interpreter: host
timeout_s: 30
max_output_bytes: 16000
```

### `fs_policy.yaml` (example)

```yaml
enabled: true
confine: true
allow_write: true        # NEW: enables write_file / edit_file
max_write_bytes: 512000  # NEW
```

---

## Integration points (exact refs)

- **Executor swap:** `make_shell_tool._spawn`
  ([`app/tools/shell.py`](../../app/tools/shell.py)) — only spot that picks
  `create_subprocess_shell` vs `_exec`.
- **Gate argv branch:** `ShellGate.check` step 3
  ([`app/tools/shell.py`](../../app/tools/shell.py)) — skip `shlex.split` for
  `interpreter=bash`.
- **fs registration:** [`app/tools/bootstrap.py:46-53`](../../app/tools/bootstrap.py).
- **Permission keys:** `shell:*` default-deny precedent in
  [`app/permissions/models.py`](../../app/permissions/models.py); add `fs_write:*`
  ask in agent `permissions.yaml`.
- **Hooks:** pre/post_tool fire in
  [`app/graph/nodes.py`](../../app/graph/nodes.py); loop guard is a `pre_tool`
  callable in [`app/hooks/callables.py`](../../app/hooks/callables.py),
  wired via `hooks.yaml`.
- **Foreground recursion:** [`app/cli/runner.py:128-144`](../../app/cli/runner.py)
  (`_build_config`) + the `ainvoke` loop at
  [`app/main.py:246`](../../app/main.py) / [`app/cli/runner.py:430`](../../app/cli/runner.py).
- **Skill ref loading:** [`skills/loader.py`](../../skills/loader.py) already
  indexes `scripts/*.py`.

---

## Security model & risks

- **`write_file`/`edit_file` increase blast radius** (the agent can now create
  files directly). Mitigated by: `_resolve` confinement under `PROJECT_ROOT`
  (`confine:true` default), `max_write_bytes`, **ask-gated** F06 permission (HITL on
  every write), atomic temp-then-replace, and `allow_write` master switch (off →
  tools not registered).
- **Bash on Windows requires Git Bash/WSL.** If absent, `_resolve_bash` raises a
  clear, actionable error rather than silently falling back to cmd.exe. Agents that
  truly want host shell can set `interpreter: host`.
- **`bash -lc` sources login profiles** (`.bash_profile`, `.bashrc`). Acceptable
  for parity (Claude Code does the same) but means host dotfiles affect the
  environment; `-c` (without `-l`) is available for a hermetic variant, and the
  sandbox path is fully hermetic.
- **Persistent session is stateful** — a poisoned env var or `cd` persists within a
  thread. Bound per `thread_id`, killed on timeout/`/reset`, never shared across
  threads. Off by default.
- **Denylist surface unchanged** — `DEFAULT_DENY` still scans the literal command;
  bash tokenizing happens *after* the gate verdict.
- **No regression when off** — `interpreter` defaults can be set to `host` for a
  byte-identical legacy path; `allow_write:false` removes the new tools entirely.

---

## Acceptance criteria

1. **Bash parity.** With `interpreter: bash`, a command using single quotes,
   `$'…'`, and a quoted heredoc that writes a multi-line Python file produces the
   **same** file bytes on Windows (Git Bash/WSL) and POSIX. The `test-92`
   reproduction (`cat <<'PY' > build_pdf.py … PY`) succeeds in one call.
2. **No more cmd.exe leakage.** Captured output contains no `\r`; a child reading
   `os.linesep`/encoding sees UTF-8.
3. **`write_file` works.** Creating `tmp/build_pdf.py` with a 200-line reportlab
   program is one tool call, no shell, no escaping; parents auto-created; atomic.
4. **`edit_file` works.** Exact-match replace; refuses ambiguous single-match;
   `count<=0` replaces all.
5. **Write is gated.** `fs_write:*` (or `fs:write_file`) raises HITL; denied
   without approval; allowed after.
6. **Sandbox shell features.** In `mode: sandbox`, a piped/heredoc command runs via
   `bash -lc` inside the container (verified with a stub launcher), not argv-split.
7. **Loop guard trips.** 5 consecutive failing `run_shell` calls against the same
   file short-circuit with a steering message; the agent changes approach.
8. **Foreground bounded.** A pathological loop hits `recursion_limit` and returns a
   readable partial-result message (caught `GraphRecursionError`), not a manual
   kill.
9. **Optimum path is default.** Replaying the `test-92` task end-to-end: the agent
   uses the `pdf` skill → `write_file` build_pdf.py → `run_shell python build_pdf.py`
   → PDF in `tmp/`, with **zero** `python -c` file-write attempts.
10. **No regression.** `mypy .` clean; `interpreter: host` + `allow_write:false`
    reproduce today's behavior; shell-disabled agents unaffected.

---

## Testing

- **`_resolve_bash` (unit, mocked FS/PATH):** picks Git Bash when present; WSL
  fallback; raises with a clear message when neither exists; `bash_path` override
  wins.
- **Bash-exec quoting (integration, bash present):** single quotes, `$'\n'`, and a
  `<<'PY'` heredoc round-trip a known file byte-for-byte; parametrized for
  `os.name in {"nt","posix"}` (skip if no bash on the runner).
- **Gate:** `interpreter=bash` skips `shlex.split`; denylist still blocks
  `rm -rf` on the raw string before spawn.
- **`write_file`/`edit_file` (unit, temp root):** create/overwrite/`overwrite=False`
  refusal; parent mkdir; `max_write_bytes` refusal; confinement escape refused;
  edit exact-match / ambiguity / all-occurrences; atomicity (no partial file on
  simulated failure).
- **Permission integration (F06):** `fs_write:*` default-ask interrupts; approval
  writes; deny returns clean `ToolMessage`.
- **Sandbox shell:** stub `sandbox_launcher` (echo wrapper) asserts `bash -lc
  <command>` is the tail, not split argv.
- **Loop guard (hook unit):** 5 same-target failures trip; mixed/successful calls
  reset the counter; steering message emitted once.
- **Recursion backstop:** a forced N+1 loop raises `GraphRecursionError`, caught,
  partial state returned.
- **Output normalization:** CRLF stripped; UTF-8 env injected into child.
- **Steering:** the core system prompt carries the "creating files → `write_file`"
  rule; the vendored `skills/pdf/` tree is byte-unchanged. *(Optional)* the new
  first-party `skills/pdf-report/` SKILL.md + `report_template.py` are indexed and
  loadable via `search_skills`/`load_skill_ref`.
- **Verification gate:** `mypy .` + suite; manual smoke on **both** Windows
  (Git Bash) and a POSIX shell; a full `test-92` replay asserting criterion 9.

---

## Phased task checklist

- [x] **Phase 1 — `write_file` / `edit_file` (highest leverage, offline).**
  - [x] `FsConfig.allow_write` + `max_write_bytes`.
  - [x] `write_file`, `edit_file` in `make_fs_write_tools` (reuse `_resolve`, atomic write).
  - [x] Register under `fs_write`; ship `fs_write:*` ask in default `permissions.yaml`.
  - [x] Unit tests (15 fs tests pass, incl. test-92 nested-quote repro) + registration tests.
- [x] **Phase 2 — Bash-parity executor.**
  - [x] `ShellConfig.interpreter` / `bash_path`; UTF-8 env defaults.
  - [x] `_resolve_bash`; `_spawn` bash-exec path; gate argv skip; CRLF strip.
  - [x] Sandbox `bash -lc` fix.
  - [x] Tests updated for the new contract; POSIX heredoc round-trip verified. *(Windows Git Bash smoke pending a Windows runner.)*
- [x] **Phase 3 — Loop backstops.**
  - [x] `pre_tool` loop-guard hook (`app/hooks/guards.py`) + `hooks.yaml` wiring (default/researcher/researcher_docker).
  - [x] Foreground `recursion_limit` (`_foreground_recursion_limit`, env-overridable) + `GraphRecursionError` handling in runner + main + session config.
  - [x] Loop-guard logic verified inline (retry-blocked / different-allowed / below-threshold / reset-after-success).
- [x] **Phase 4 — File-creation steering + persistent session.**
  - [x] Added the "creating files → `write_file`" rule to the core system prompt
        ([`app/graph/nodes.py`](../../app/graph/nodes.py)). **`skills/pdf/` untouched.**
  - [x] First-party `skills/pdf-report/` skill + `scripts/report_template.py`
        (reportlab renderer, MIT/first-party license, steers to `write_file`).
        `skills/pdf/` byte-unchanged; tests assert both.
  - [x] `PersistentBashSession` behind `session: persistent` — one long-lived
        `bash -l` per `thread_id` (sentinel protocol, stdout+stderr merged, per-call
        timeout kills + drops the session), module registry `_SESSIONS` +
        `close_bash_session`/`close_all_bash_sessions`; torn down on `/thread` +
        `/clear` ([`app/commands/session.py`](../../app/commands/session.py)). Only
        honored for `interpreter=bash` + `mode=host`; every other combo falls back to
        one-shot. `ShellConfig.session` field added. Off by default (`oneshot`).
        Note: used non-interactive `bash -l` (not `-li`) — an interactive shell runs
        PS1/PROMPT_COMMAND between commands, clobbering `$?` and injecting prompt noise.
  - [ ] *(Pending a live run)* full `test-92` replay (acceptance criterion 9) — needs
        a live LLM turn, not offline-verifiable.

---

## Relationship to existing plans

- **Supersedes** the "Cross-platform shell invocation (Windows + Bash)" section of
  [`10-shell-execution.md`](10-shell-execution.md): `interpreter: bash` + exec
  replaces the `shell_executable=bash.exe` advice, which cannot work on Windows.
- **Builds on** the FS-tools design
  ([`../superpowers/specs/2026-06-27-fs-tools-design.md`](../superpowers/specs/2026-06-27-fs-tools-design.md))
  — adds the write half to the read-only toolset.
- **Reuses** F06 Permissions, F01 Hooks, F02 HITL (all shipped) — no new gating
  machinery, only new tool surfaces and one new hook.
