# Project Memory + Workspace Scratchpad — Design

**Date:** 2026-07-15
**Status:** Approved, not implemented
**Branch:** `feature/project-temp-dir`

## Problem

Two gaps, one root cause: ziro has no notion of *the project* as a place that owns state.

1. **No scratch space.** Generating a PDF or a document produces intermediates —
   a `.tex` file, a rendered chart, a chunked source — that matter while the
   document is being built and are noise afterwards. Today they can only be
   written into the workspace (`fs` tools confine to `WORKSPACE_ROOT`), so they
   land in the user's repo and stay there.
2. **No project memory.** The long-term store is keyed
   `("memory", user_id, flavour)` — it answers *who the user is*, and follows
   them across every project. Nothing answers *what this project is*. F31's
   `AGENTS.md` ingestion is read-only and repo-committed; the agent cannot
   learn a project fact and keep it.

Both are the same missing concept, and both are shaped by a constraint that
does not exist yet but will: a **local gateway** — an HTTP daemon serving the
ziro engine to many clients (TUI, IDE, web) across many workspaces
concurrently.

## Constraints

- **The gateway is the design target.** A long-lived process serving many
  workspaces, possibly many clients per workspace, possibly with no write
  access to the repo (read-only mounts, per-worktree checkouts). Any design
  that writes state into the repo, or that reads the workspace from process
  cwd, breaks there.
- **Zero behavior change for existing paths.** `resolve_workspace_data_dir()`,
  checkpoints, FAISS, `threads.json` all stay exactly where they are.
- **Torch-free.** Both new modules sit on the F26 instant-shell path.
- **Windows-first.** No `fcntl`, no symlink/junction requirements, no
  `MAX_PATH` risk.

## Decisions

Each of these was chosen against an alternative; the rejected option and the
reason are recorded because the reasons outlive the decision.

### D1 — State lives outside the repo, keyed by workspace

`~/.ziro/projects/<key>/` — not `<workspace>/.ziro/`.

*Rejected:* keeping project memory in-repo (committable, team-shareable).
It dies under a gateway: writes to a repo the daemon may not own, duplicates
per worktree, and two clients race the same file inside a checkout.

This is deliberately the **first slice** of a larger move. The
`resolve_project_dir(workspace)` seam lands now holding only memory. When the
gateway arrives, checkpoints and FAISS flip to the same seam without touching
their call sites. Nothing about this slice forecloses that.

### D2 — Two memories, not one

The store stays **user-scoped** (who the user is, cross-project). A new
**file-based project memory** answers what the project is.

*Rejected:* adding `workspace_key` to the store key. Cheaper, but the result
is invisible — rows in SQLite the user cannot read, edit, grep, or diff, and
which a gateway client would need an API to render. A directory of Markdown
files is trivially readable by any client.

### D3 — Workspace key: readable slug + short hash

`workspace_key(root)` → `<basename>-<sha256(realpath)[:8]>` →
`deepagent-test-a3f9c2e1`.

*Rejected:* a full path slug (Claude Code's `d--Lab-PythonPractice-...`) —
unbounded length, `MAX_PATH` risk on Windows, escaping. *Rejected:* a bare
hash — opaque, undebuggable by `ls`.

Derived from the **resolved real path**, so symlinks normalize. Two repos both
named `api` do not collide. Moving a repo orphans its key; `projects.json`
heals it.

### D4 — Worktrees: split, with read-time inheritance

A worktree gets its own memory layer and **reads** the main repo's as a lower
layer. Most-specific wins. Writes always land in layer 0.

*Rejected:* sharing one key via git-common-dir — loses per-branch nuance.
*Rejected:* pure split — re-teaches the same repo facts in every worktree,
which is real pain in a worktree-heavy workflow.

**`.worktreeinclude` does not solve this.** It copies gitignored files
(`.env`, `.mcp.json`) into a new worktree at create time. It cannot reach
memory: memory lives outside the repo (D1), so there is nothing in the
worktree to copy; a copy is a snapshot, and memory is written continuously, so
a copy forks with no merge-back; and it fires once, at `worktree add`, while
memory must stay live. The instinct behind it — worktrees should inherit
parent context — is correct and is what D4 implements, by **layering at read
time** rather than copying at create time.

### D5 — The index is derived, never stored

No `MEMORY.md` file. The index is built in memory by scanning `*.md`
frontmatter at build.

*Rejected:* Claude Code's stored index file. Every write appends a line to one
shared mutable file — a lost-update race between concurrent clients, requiring
a lock, and cross-platform locking on Windows is unpleasant. Deriving it
removes the only shared mutable file in the design, so there is nothing left
to lock and nothing left to race.

### D6 — Scratch reached by a `tmp://` virtual prefix

The agent writes `tmp://draft.tex`. `_resolve` maps the prefix to the session's
real scratch dir and confines within it.

*Rejected:* a second confinement root — every fs/shell call site would then
have two anchors to check, and "confined" stops meaning one thing.
*Rejected:* a symlink/junction binding temp into the workspace — needs admin
or dev-mode on Windows, puts a link in the repo, and is dead under a
read-only workspace.

The prefix keeps exactly **one anchor per call**, and makes the temp location
an implementation detail the model cannot reason about or leak.

### D7 — Scratch is thread-scoped

`<temp>/ziro/<key>/<thread>/`.

*Rejected:* per-session (Claude Code's shape). Document generation is
inherently multi-turn — "draft it" → "fix section 3" → "export" — and
per-session throws the intermediates away between sessions, which is the exact
pain this feature exists to fix. `thread_id` is already threaded through every
`RunnableConfig`, so the plumbing is free.

### D8 — The SDK stays hermetic

`create_agent` gets **no** project memory unless it opts in.

Follows the existing plugin precedent verbatim: *"SDK is hermetic —
`create_agent` surfaces zero plugins by default, so the same script behaves
identically on two machines."* Project memory is the same class of thing —
machine-local state under `~/.ziro`. A script silently absorbing whatever
facts happen to sit in `~/.ziro/projects/<key>/memory` is exactly the
non-reproducibility that default-off exists to prevent. YAML agents (the TUI
path) stay on by default — that is the feature.

## Architecture

The three existing roots (`PACKAGE_ROOT`, `WORKSPACE_ROOT`, `USER_ROOT`) are
untouched. Two new location kinds, both keyed by `workspace_key()`:

```
~/.ziro/projects/<key>/memory/*.md      durable, per-project, out of repo
<platform-temp>/ziro/<key>/<thread>/    ephemeral, per-thread scratch
~/.ziro/projects.json                   key -> {path, last_seen}
```

### New modules

| Module | Role |
|---|---|
| `ziro/core/paths.py` (+) | `workspace_key()`, `resolve_project_dir()`, `resolve_scratch_dir()`, `memory_layers()` |
| `ziro/state/projects_index.py` | `projects.json` — register / lookup / list. Mirrors `threads_index.py` |
| `ziro/memory/project_memory.py` | Layered read, single-layer write, derived index |
| `ziro/fs/scratch.py` | `tmp://` resolution, GC sweep |

### The gateway rule

Every new function takes the workspace as a **parameter**, never reads process
cwd:

```python
def resolve_project_dir(workspace: Path | None = None) -> Path: ...
def resolve_scratch_dir(thread_id: str, workspace: Path | None = None) -> Path: ...
def memory_layers(workspace: Path | None = None) -> list[Path]: ...
```

`paths.py` snapshots `WORKSPACE_ROOT` at import today — correct for one
process, fatal for a daemon serving four workspaces. The `None` default
(→ `resolve_workspace_root()`) keeps every current call site a one-liner, but
**the parameter is the contract** and the gateway passes it explicitly.

## Project memory

### File format

One fact per file, at `~/.ziro/projects/<key>/memory/<slug>.md`:

```markdown
---
name: uses-uv-not-pip
description: Dependency management runs through uv, never pip
type: convention
---
`uv sync` installs; `uv run pytest` for tests. Plain `pip install` breaks the lockfile.
```

`type` ∈ `convention | constraint | goal | reference`. No `user` type — that is
what the store is for. `name` is the identity used for shadowing; the filename
is `<name>.md`.

One fact per file is load-bearing, not cosmetic: concurrent writers land on
**different files**, so there is no contention. Two writers hitting the same
filename means the same fact, and there last-write-wins is the correct answer,
not a bug.

### Layers

`memory_layers()` returns most-specific-first, the same contract as
`resolve_config_layers()`:

```
[ <worktree-key>/memory , <main-repo-key>/memory ]   # git worktree
[ <key>/memory ]                                      # plain dir / main repo
```

The parent is found by reading the worktree's `.git` — in a worktree it is a
**file** containing `gitdir: <main>/.git/worktrees/<name>`; parse it and walk
up. No shelling out to `git` (keeps this torch-free and off the startup
path). A non-git directory, or an unparseable `.git`, yields a single layer.

Reads merge by `name:`; the child shadows the parent. **Writes always land in
layer 0**, so a branch experiment never pollutes the main repo's facts.

### Conflicts

The parent/child write conflict has no code path: writes only ever go to the
session's own layer, so a worktree session never writes the parent's dir. The
parent layer is read-only from a worktree.

Two conflicts do exist and are accepted:

- **Stale shadow.** Child overrides a parent fact; the parent later changes;
  the child's override still wins, silently stale. Bounded: shadowing is
  per-file, so only the one overridden fact goes stale, and an override is a
  deliberate write. `/memory` (below) surfaces the origin layer so it is
  debuggable.
- **Two clients, one workspace** — the one that actually bites under a
  gateway, and unrelated to worktrees. Handled by one-fact-per-file (no
  contention), `atomic_write_text` (no torn reads), and D5 (no shared index to
  race).

### Injection

In `make_agent_node`, **top-level turns only** — same gate as F31
(`not cfg.get("scoped_skills")`), so subagents skip it:

```
persona/soul -> AGENTS.md (F31) -> project memory index -> user memories -> summary
```

Only the **index** is injected: one `name — description` line per fact. Bodies
load on demand via `load_project_memory(name)`, mirroring the existing
`search_skills` → `load_skill_ref` pattern in `rag/retriever.py`. Capped by
`max_index_tokens`; counts against the compaction budget as fixed system
content.

### Writing

`save_memory` gains `scope: "user" | "project"`, default `"user"` — every
existing call site behaves identically. `"project"` writes a file to layer 0
via `atomic_write_text`; `"user"` hits the store as today. One tool, one
concept, one thing for the model to learn.

### `/memory` command

Mirrors `/scratch`. No arg lists every fact as `name — description (layer)`,
so a shadowed parent fact is visible as shadowed. `forget <name>` deletes a
fact from layer 0 (never from an inherited parent layer — a worktree cannot
delete the main repo's facts). `path` prints the real memory dir.

### Config

Folds into the existing `memory_policy.yaml` / `MemoryConfig`. No new policy
file.

| Field | Default | Meaning |
|---|---|---|
| `project_memory_enabled` | `true` (YAML agents) / `false` (SDK, D8) | Master flag |
| `max_index_tokens` | `2000` | Index injection cap |
| `inherit_from_parent` | `true` | D4 worktree layering |

## Scratchpad

### Path

`resolve_scratch_dir(thread_id, workspace)` →
`<tempfile.gettempdir()>/ziro/<key>/<thread>/`, created lazily on first write.
Subagent threads (`{parent}::sub::{id}::{n}`) sanitize `::` → `--`, so a child
gets its own scratch under the parent's tree.

### The `tmp://` seam

`ziro/fs/scratch.py` owns one function:

```python
def resolve_scratch_path(uri: str, thread_id: str, workspace: Path | None = None) -> Path
```

```
tmp://draft.tex  ->  <temp>/ziro/deepagent-test-a3f9c2e1/thread-abc/draft.tex
```

Resolve, then assert `is_relative_to(scratch_dir)` — `tmp://../../etc/passwd`
is refused by the same class of check `fs/tools.py::_resolve` already applies
to the workspace.

`_resolve` gains **one branch at the top**: a `tmp://` prefix selects the
scratch anchor, everything else selects the workspace anchor, unchanged. All
five fs tools accept it — `read_file`, `write_file`, `edit_file`, `grep`,
`glob_files`. `thread_id` reaches them via an `InjectedToolArg` config, the
mechanism `search_skills` already uses for `scoped_skills`.

### Shell

`run_shell` gets `ZIRO_SCRATCH` in `env_passthrough` — the real path, since a
shell cannot parse `tmp://`. `ShellGate.confine`, when on, accepts workspace
**or** scratch.

Sandbox mode must mount it; the launcher template gains `{scratch}`:

```
docker run --rm --network none -v {workdir}:/work -v {scratch}:/scratch -w /work {image}
```

Without the mount, `researcher_docker` cannot see the intermediates it just
wrote — the PDF case exactly.

### Lifecycle

- **GC sweep at launch** — on a background thread (never the F26 paint path);
  deletes `<temp>/ziro/**` dirs with `mtime` older than `ttl_days`. Under a
  gateway the daemon owns this instead.
- **`clear_on_resume`** — when true, **resuming an existing thread** wipes its
  scratch first, so the thread starts clean rather than inheriting yesterday's
  half-built artifacts. "Resuming" means precisely: launching with `--thread
  <id>`, or switching to an existing thread via `/thread <n|id>` or the thread
  picker. It does **not** fire on `/new`, on the launch picker's "+ New thread"
  row, or on a fresh thread — those already get a fresh dir from a fresh
  thread id.
- **`/scratch`** — new command. No arg lists the dir with sizes; `clear` wipes
  the current thread's; `path` prints the real path (for pulling a finished
  PDF out). `/new` needs nothing — a fresh thread id is a fresh dir.

### Config

Folds into `fs_policy.yaml` / `FsConfig`. No new policy file.

| Field | Default | Meaning |
|---|---|---|
| `scratch_enabled` | `true` | Master flag; off ⇒ `tmp://` refused |
| `ttl_days` | `7` | GC age threshold |
| `clear_on_resume` | `false` | Wipe scratch when resuming a thread |
| `max_scratch_bytes` | `256MB` | Per-thread cap; writes past it refused |

## Failure modes

All tolerant, matching `fileio.py`'s existing stance — this is rebuildable
metadata, never a source of truth.

| Failure | Behavior |
|---|---|
| Corrupt / unparseable memory file | Skip it, warn once, other facts still load |
| `.git` file unparseable | Single layer, no inheritance — never crash |
| `projects.json` corrupt | Rebuild by scanning `~/.ziro/projects/*` |
| Temp unwritable (locked-down host) | Scratch disabled; `tmp://` returns a clear tool error, engine runs |
| Scratch dir deleted mid-session | Recreated lazily on next write |
| Memory dir unwritable | `save_memory(scope="project")` errors to the model; user scope unaffected |
| `max_scratch_bytes` exceeded | Write refused with the current total in the error |

## Testing

- **Key** — stability across calls, collision between two same-named repos,
  symlink normalization, bounded length.
- **Layering** — a real `git worktree add` in `tmp_path` proving two-layer
  resolution; child shadows parent by `name`; writes land in layer 0 only;
  non-git dir yields one layer.
- **Concurrency** — two writers, different facts, both survive; same fact,
  last-write-wins, no torn read.
- **Index** — derived from frontmatter across layers; `max_index_tokens` cap;
  corrupt file skipped without taking the index down.
- **Scratch** — `tmp://../../` refused; subagent `::` sanitization; GC honors
  `ttl_days`; `clear_on_resume` both ways; `max_scratch_bytes` refusal.
- **Gating** — `project_memory_enabled: false` removes the injection;
  `scratch_enabled: false` refuses `tmp://`; `SpecProfile` returns
  `project_memory_enabled=False` by default (D8) and honors an explicit
  `create_agent(project_memory=...)` opt-in.
- **Gateway shape** — every new function honors an explicit `workspace=` that
  differs from cwd.

## Out of scope

- Moving checkpoints / FAISS / `threads.json` to `resolve_project_dir()`.
  The seam lands here; the migration is the gateway's slice.
- The gateway itself.
- Any change to the store's `("memory", user_id, flavour)` key.
- Cross-project memory search.
- Merging a worktree's memory back into the parent.
