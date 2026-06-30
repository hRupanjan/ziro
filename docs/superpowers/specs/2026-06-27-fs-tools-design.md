# Filesystem Tools: `read_file`, `grep`, `glob_files`

**Date:** 2026-06-27
**Status:** Approved design — ready for implementation plan

## Goal

Add three cross-platform, always-available file tools to the agents:
`read_file`, `grep`, `glob_files`. They give the LLM Claude-Code-style local
file inspection (read a file, search file contents by regex, find files by glob)
that works identically on Windows and POSIX.

A fourth tool (`bash`) was in the original request but is **intentionally
dropped**: the existing F10 `run_shell` tool already provides gated, sandbox-capable
shell execution. Adding a second shell path would duplicate safety machinery.

## Decisions (locked)

| Decision | Choice |
|---|---|
| Tools | `read_file`, `grep`, `glob_files` (3) |
| Tier | Core (always bound every turn) |
| Agent scope | All agents (`default`, `researcher`, `researcher_docker`) + new-agent scaffold |
| Implementation | Pure Python stdlib (`pathlib`, `re`, `os.walk`) — no new dependency, no shelling out |
| Cross-platform | All path handling via `pathlib`; no OS-specific commands |
| Path confinement | Confined to `PROJECT_ROOT` (`FsConfig.confine=True`); refuses `..` escapes |
| F06 gating | None. F06 default-deny lists only `shell:*`, so `fs:*` auto-allows |
| Error handling | Tools return error strings, never raise (matches `web_fetch` refusal pattern) |

## Architecture

New package **`app/fs/`**, mirroring `app/webfetch/`:

- **`app/fs/models.py`** — `FsConfig(BaseModel)`:
  - `enabled: bool = True` (master flag; off → tools not registered)
  - `confine: bool = True` (resolve + confine every path under `PROJECT_ROOT`)
  - `max_read_bytes: int = 256_000`
  - `max_read_lines: int = 2000` (default line cap for `read_file`)
  - `max_grep_matches: int = 200`
  - `max_glob_results: int = 200`
  - `ignore_dirs: list[str] = [".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache", "dist", "build"]`

  A missing `fs_policy.yaml` yields `FsConfig()` (feature ON), exactly like
  `WebFetchConfig` / `load_webfetch_config`.

- **`app/fs/tools.py`** — `make_fs_tools(cfg: FsConfig) -> list`:
  - A shared `_resolve(path, cfg)` helper resolves a user path against
    `PROJECT_ROOT`, calls `.resolve()`, and (when `confine`) verifies
    `resolved.relative_to(root)` — returning a refusal reason on escape.
  - `read_file(path, offset=None, limit=None)` — read a UTF-8 text file
    (`errors="replace"`). Returns `cat -n`-style numbered lines starting at
    `offset` (1-based, default 1) for up to `limit` lines (default
    `max_read_lines`). Byte-capped at `max_read_bytes`. A file that looks binary
    (NUL byte in a probe read) → a short notice instead of garbage. Missing /
    not-a-file → error string.
  - `grep(pattern, path=".", glob=None, output_mode="content", case_insensitive=False)`
    — compile `pattern` with `re` (invalid regex → error string). Walk `path`
    via `os.walk`, pruning `ignore_dirs`. Optional `glob` filters filenames
    (`fnmatch`). Skip binary files. Three output modes:
    `content` → `relpath:lineno:line` (capped at `max_grep_matches`),
    `files` → matching file paths, `count` → per-file match counts.
  - `glob_files(pattern, path=".")` — `Path(path).glob/rglob(pattern)` (use
    `rglob` semantics for `**`). Return matches as repo-relative paths sorted by
    mtime descending, capped at `max_glob_results`.

  Tool names are `read_file`, `grep`, `glob_files`; qualified names
  `fs:read_file`, `fs:grep`, `fs:glob_files`.

## Wiring (touch points)

1. **`app/fs/models.py`** + **`app/fs/tools.py`** — new files (above).
2. **`app/core/config.py`** — add `load_fs_config(path=None)` mirroring
   `load_webfetch_config` (missing file → `FsConfig()`).
3. **`app/core/agent_profiles.py`** — add `AgentProfile.load_fs_config()`
   resolving `fs_policy.yaml` with project-root fallback (mirrors
   `load_webfetch_config`).
4. **`app/tools/bootstrap.py`** — in `build_local_registry`, load the fs config
   from the profile (or `load_fs_config()`); when `enabled`, register the three
   tools under namespace `fs`.
5. **`tool_policy.yaml`** for `default`, `researcher`, `researcher_docker` — add
   `fs:read_file`, `fs:grep`, `fs:glob_files` to `core_tools`. (New agents
   scaffolded by `manage_agents add` seed from `default`, so they inherit these.)

## Data flow

```
LLM turn → core_tools (incl. fs:*) bound every turn → LLM calls e.g. fs:grep
  → make_dynamic_tool_node → grep() runs (stdlib walk + re) → ToolMessage (capped)
  → back to agent
```

No graph-topology change. `fs:*` rides the existing core-tool binding path
(`graph.py: registry.get(registry.expand(policy["core_tools"]))`). Output is
capped twice: at the source (per-tool result caps) and at ingestion
(`_cap_tool_text` in `nodes.py`).

## Subagents

Core `fs:*` is inherited by subagents through the F09 rights-intersection rule
(child rights = child policy ∩ parent core+active), exactly as `webfetch:web_fetch`
is today. No subagent-specific change required.

## Error handling

- Path escapes confinement → `"[refused: path escapes project root]"`.
- Missing file / not a file → `"[error: no such file: <path>]"`.
- Binary file in `read_file` → `"[binary file not shown: <path>]"`.
- Invalid regex in `grep` → `"[error: invalid pattern: <detail>]"`.
- All caps emit a truncation marker so the LLM knows results were bounded.

## Testing

`tests/test_fs_tools.py` (TDD — tests first), using a `tmp_path` fixture and a
patched/parameterized root:

- `read_file`: full read, `offset`/`limit` windowing, byte cap + marker, line
  numbering format, binary detection, missing file, confinement escape.
- `grep`: `content`/`files`/`count` modes, `case_insensitive`, `glob` filter,
  `ignore_dirs` pruning, invalid regex, match cap + marker, binary skip.
- `glob_files`: `*` and `**` patterns, mtime-descending order, result cap,
  relative-path output, confinement escape.
- Registration: `build_local_registry` exposes `fs:read_file` / `fs:grep` /
  `fs:glob_files` when enabled, none when `FsConfig(enabled=False)`.

## Out of scope

- `bash` / shell execution (use existing `run_shell`).
- File writing/editing (read-only tool set).
- Per-call confinement override or reading outside the repo.
