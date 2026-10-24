# Plugins CC parity PR 8 (LSP client) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give Ziro an LSP client so trusted, active Claude Code plugins that declare `lspServers` / `.lsp.json` run their language servers: lazy start per file extension, errors and warnings appended to successful `write_file` / `edit_file` results, a read-only `lsp:*` tool namespace (CC's `LSP` tool), a `/lsp` command and a TUI side-pane badge, all shut down with the session.

**Architecture:** New package `ziro/lsp/`. `jsonrpc.py` is a small Content-Length framed JSON-RPC 2.0 client over a child's stdio (64 KiB header cap, 32 MiB body cap, non-protocol stdout is a disconnect). `server.py` (`LspServer`) owns one process: spawn, `initialize` / `initialized` / `workspace/didChangeConfiguration`, document sync, a diagnostics store fed by `textDocument/publishDiagnostics`, and the crash/restart state machine. `manager.py` (`LspManager`) runs every server of a session on one dedicated daemon loop thread `ziro-lsp` and exposes coroutine methods (`ensure_for`, `diagnostics_after_edit`, `query`) that any loop can await, plus sync `configure` / `status` / `shutdown`. `config.py` turns plugin `lsp_server` components into `LspServerSpec`s (path variables, binary lookup, extension ownership, D57 notes) behind the existing plugin trust gate. `tools.py` builds the seven `lsp:*` tools. `wiring.py::sync_session_lsp` is the one reconcile entry point the TUI runner, the REPL session and the plugin hot-load call. The graph seam is an awaited call in `graph/nodes.py::make_dynamic_tool_node` right after the `post_tool` hook.

**Tech Stack:** Python 3.11/3.12, asyncio subprocesses, `lsprotocol~=2025.0.0` (new hard dependency of `ziro-core`; brings `cattrs`), pydantic v2, LangChain `StructuredTool`, Textual (badge), pytest (plain `async def test_*` runs through `tests/conftest.py::pytest_pyfunc_call`), mypy, uv.

**Spec:** `docs/superpowers/specs/2026-10-02-plugins-cc-parity-design.md`: section 8b, D16, D17, D57 (section 13.4), D97 (section 13.9: the `lsp:*` tools are original scope, not an extension) and section 14 (row `lsp/`). Sections 13 and 14 override earlier wording. Fix list: `docs/superpowers/plans/2026-10-02-plugins-cc-parity.md`, PR 8 section X3 and "Cross-cutting rules for every PR".

**Preconditions:**
- Branch: `git switch feat/plugins-cc-7-validator && git pull --ff-only && git switch -c feat/plugins-cc-8-lsp`. Every commit of this plan goes on `feat/plugins-cc-8-lsp`; the PR base is `feat/plugins-cc-7-validator`. `git status --short` must print nothing before Task 1.
- Paths: `ziro/<x>` = `packages/ziro-core/src/ziro/<x>`, `ziro_cli/<x>` = `packages/ziro-cli/src/ziro_cli/<x>`. Tests live in repo-root `tests/` (a package: `tests/__init__.py` exists, so `from tests.<module> import ...` works). Locate code by the named symbol; line numbers drift across PR 1 to 7.
- Consumed names from earlier PRs must exist. Run each command; any failure is a stop (runbook stop rule "the plan contradicts the code"):
  - `uv run python -c "from typing import get_args; from ziro.plugins.models import ComponentKind, Plugin; assert 'lsp_server' in get_args(ComponentKind); assert 'import_errors' in Plugin.model_fields and 'origin' in Plugin.model_fields"` (PR 1)
  - `uv run python -c "from ziro.plugins.vars import expand_plugin_vars, plugin_data_dir; import inspect; assert 'user_config' in inspect.signature(expand_plugin_vars).parameters"` (PR 1)
  - `uv run python -c "from ziro.plugins.user_config import code_values, component_blocked"` (PR 4)
  - `uv run python -c "import inspect; from ziro.runtime.runner import TurnRunner; from ziro_cli.commands.session import ChatSession; assert 'plugins_headless' in inspect.getsource(TurnRunner._build_config) and 'plugins_headless' in inspect.getsource(ChatSession._make_config)"` (PR 2, D66 run-config key)
  - `uv run python -c "from ziro.plugins.tool_map import CC_TOOL_MAP; assert 'lsp:*' in CC_TOOL_MAP['LSP']"` (PR 2)
  - `grep -n "HookEvent.post_tool" packages/ziro-core/src/ziro/graph/nodes.py` prints at least one line inside `make_dynamic_tool_node` (PR 3 hook point).
- Record in the run log: "PR 8 start commit" (`git rev-parse HEAD`). Failure baseline: the runbook's `.nightly/baseline-failures.txt`. Impact scan before: `.nightly/scan-pr7.json` (PR 7's gate; outside pytest, `test -f .nightly/scan-pr7.json || python scripts/plugins_cc_scan.py --json > .nightly/scan-pr7.json`).

## Global Constraints

- No em-dashes in user-facing text (tool descriptions and results, notes, `/lsp` output, docstrings the model sees, error strings).
- Never write stdout or stderr from the graph background thread or the new `ziro-lsp` thread. Log with `from loguru import logger` only, never `print`, never stdlib `logging`. A spawned server NEVER inherits stdio: `stdin`, `stdout` and `stderr` are always `asyncio.subprocess.PIPE` (an inherited stderr would draw over the TUI). Server stderr is drained into a bounded tail, never echoed.
- `RunnableConfig` injects only when annotated exactly `RunnableConfig`. No new tool here takes a config; do not add `| None` to any existing annotation you touch.
- Trust gate unchanged and never widened: an LSP server is a `process_spawn` component and runs only when `ziro.core.trust.plugin_dangerous_allowed(plugin_id, plugin_dir, headless=...)` is true and the plugin is active for the thread (`ziro.plugins.discovery.effective_active_ids`). Strict security and unattended runs stay inert.
- A subagent evaluates its own permission policy; nothing here widens a child's rights. `lsp:*` tools are read-only and are never added to a profile's `core_tools`.
- Import and discovery never raise; every note goes into `Plugin.import_errors`, worded exactly as D57: `LSP server "<name>" is not used for <ext> files` and `Executable not found in $PATH: "<binary>"`.
- Keep `uv run mypy .` green; no new declared `Any`; replace a declared `Any` you touch with the concrete type.
- `ziro-core` never imports `ziro_cli`. `import ziro_cli.tui.app` stays torch-free (lsprotocol is pure Python; still import `ziro.lsp` lazily from the CLI).
- UI snapshots are Linux-only. This plan changes no snapshot: the new side-pane section renders only when an LSP server exists, and no snapshot fixture has one. If a snapshot test fails anyway, regenerate only that test by node id on Linux and inspect the diff.
- Tests are hermetic: no network, no real `~/.claude` (keep the conftest empty-registry seed; pass `claude_code_dir=` explicitly), no real language server. The only server used in pytest is the fake at `tests/fixtures/lsp/fake_lsp_server.py`, launched with `sys.executable`. Every LSP test sets `ZIRO_HOME` to a tmp dir (the `_lsp_isolated_home` autouse fixture from `tests/lsp_support.py`).
- Tests: `uv run pytest <paths> -q -p no:cacheprovider`; full suite `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider` (never `-n auto`).
- Commits: one per task, conventional message ending with the line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Tick the task's checkboxes in this plan file and include it in the commit. Push and open the PR only in Task 12.

## Decisions made where the spec is open

1. **Library (D57):** `lsprotocol~=2025.0.0` (that is `>=2025.0.0,<2025.1`, latest release, ships `py.typed`). Request params are built from `lsprotocol.types` classes and serialized with `lsprotocol.converters.get_converter().unstructure`. Results are structured through the response class `types.METHOD_TO_TYPES[method][1]` by wrapping the raw result as `{"jsonrpc": "2.0", "id": 0, "result": raw}` (verified against 2025.0.0 for definition, hover, documentSymbol, workspace/symbol, prepareCallHierarchy, incoming and outgoing calls). The `initialize` result is never structured: Ziro needs none of its fields, so a server with non-standard capabilities cannot fail startup.
2. **Threading:** each `LspManager` owns one daemon thread `ziro-lsp` running its own asyncio loop, started lazily on the first `configure()` with at least one spec (zero cost for sessions without LSP plugins). Public coroutine methods bridge with `asyncio.run_coroutine_threadsafe` plus `asyncio.wrap_future`, so the graph loop awaits them without blocking, and a caller's cancellation (a `/stop`) cancels the LSP-side task. `configure()`, `status()` and `shutdown()` are sync. MCP does not run on its own thread; D72 settles that the LSP manager does.
3. **Section 14 signatures:** `async def ensure_for(self, path: Path) -> bool` (true when the owning server is running); `async def diagnostics_after_edit(self, path: Path) -> str` (never raises; `""` when there is nothing to append); `def shutdown(self) -> None` (sync, idempotent, bounded). `make_lsp_tools(manager: LspManager) -> list[BaseTool]`. Extra public helpers (allowed by section 14): `configure`, `status`, `has_servers`, `resolve`, `prewarm`, `query`, `query_workspace`, `workspace`, plus `LspUnavailable` and `LspServerStatus`.
4. **Framing:** a message is `header CRLF CRLF body`. Header names are case-insensitive; `Content-Length` is required; other headers (`Content-Type`) are ignored. The header block is read with `StreamReader.readuntil` under a 64 KiB stream limit (`LimitOverrunError` means `message header exceeds 64 KiB`). `Content-Length` above 32 MiB is refused before reading the body (`message body exceeds 32 MiB`). A header line without `:`, a missing or non-integer length, invalid UTF-8 or JSON, a JSON value that is not an object, `jsonrpc != "2.0"`, an object with neither `method` nor `id`, or bytes that end before a full header all mean `non-protocol output on stdout`. Any of these disconnects the server and counts as a crash. Outgoing bodies over 32 MiB are refused too.
5. **Request ids and writes:** per-connection integer ids from 1 (`itertools.count(1)`); responses match by id, unknown or late ids are ignored. Each message is written with exactly one `write()` (then `drain()`), so frames never interleave and no write lock is needed. `params` is omitted when `None` (`shutdown`, `exit`).
6. **Timeouts and cancellation:** `initialize` is bounded by `startupTimeout` (default 30000 ms), `shutdown` and the wait for exit by `shutdownTimeout` (default 5000 ms), every other request by `requestTimeout` (default 60000 ms, fix list X3). On a timeout or caller cancellation the client drops the pending entry and writes `$/cancelRequest {"id": <id>}` synchronously (best effort, no await inside the cancellation path).
7. **Server-to-client traffic:** answered requests: `workspace/configuration` (for each item, the dotted `section` looked up in the config `settings`, whole `settings` when no section, `null` when missing), `workspace/workspaceFolders` (the one folder), `client/registerCapability`, `client/unregisterCapability`, `window/workDoneProgress/create`, `window/showMessageRequest` (all `null`); anything else gets error `-32601`; a handler exception gets `-32603`. Notifications other than `textDocument/publishDiagnostics` are logged at debug level and ignored.
8. **Lifecycle:** spawn, then `initialize` with `processId`, `clientInfo {name: "ziro", version}`, `rootUri`, `rootPath`, `workspaceFolders` (all from the resolved workspace folder), `initializationOptions` verbatim, and capabilities: `general.positionEncodings ["utf-16"]`, `synchronization.didSave`, `publishDiagnostics.versionSupport`, definition and implementation `linkSupport`, references, hover `contentFormat [markdown, plaintext]`, `documentSymbol.hierarchicalDocumentSymbolSupport`, callHierarchy, `workspace.configuration`, `workspace.workspaceFolders`, `workspace.symbol`, `workspace.didChangeConfiguration`. Then `initialized {}`, then `workspace/didChangeConfiguration {"settings": settings}` only when `settings` is set. `transport: "socket"` runs as stdio (CC does the same); there is no socket client.
9. **Restart policy:** a crash is a process exit, a protocol violation, a spawn `OSError`, or a failed or timed-out `initialize`. After a crash the state is `crashed` when `restartOnCrash` (default true) and `restarts < maxRestarts` (default 3), else `failed`. A `crashed` server restarts lazily on its next use (never in a loop), incrementing `restarts`; `failed` stays failed for the session. A restart clears the open-document set, so the next sync sends `didOpen` again.
10. **`workspaceFolder`:** default is the session workspace (`ziro.core.paths.resolve_workspace_root()`). The value goes through path-variable expansion; a relative result resolves against the workspace; a non-directory skips the server with the note `LSP server "<name>" workspaceFolder not found: <path>`. The folder is also the server's cwd. One server per (plugin, server name, workspace folder): the label `<plugin-seg>:<name>` is unique per plugin id and the session has one workspace.
11. **Path variables and user config (PR 1 and PR 4 helpers, D73 as amended by D83):** a server whose component PR 4's `user_config.component_blocked(plugin, comp)` reports (a required option it references has no value) is skipped like an untrusted one (PR 4 shows the note in `/plugins info`). `command`, every `args` item, every `env` value and `workspaceFolder` go through `expand_plugin_vars(text, plugin_root=<plugin dir>, plugin_id=<id>, project_dir=<workspace>, user_config=code_values(<id>), allow_sensitive=True)` (PR 4's code view, D83: every value including sensitive, `""` for a declared key with no value, as for MCP); `code_values` never raises (PR 4 contract). The env also exports `CLAUDE_PLUGIN_ROOT` and `CLAUDE_PLUGIN_DATA`, computed with the same helper from `"${CLAUDE_PLUGIN_ROOT}"` and `"${CLAUDE_PLUGIN_DATA}"` so they match the expanded args byte for byte. Values reach only the child process, never the model.
12. **Binary lookup:** `shutil.which(command, path=<PATH from the merged env>)` (handles `PATHEXT`, so `pyright-langserver.CMD` resolves on Windows); the absolute result is `argv[0]`. Not found: the note `Executable not found in $PATH: "<expanded command>"`, state `missing`, and the server owns no extension.
13. **Extension ownership:** extensions are lowercased. Among the eligible servers (active, trusted, binary found) in registry order (plugin id order, then component order) the first one owns each extension; later ones get `LSP server "<name>" is not used for <ext> files`. Notes are appended to the owning plugin's `Plugin.import_errors` in the cached registry, deduplicated, so `/plugins info` shows them.
14. **File URIs:** outgoing `Path(os.path.abspath(p)).as_uri()`; incoming `urlparse` plus `unquote` plus `urllib.request.url2pathname` (a non-localhost netloc becomes a UNC prefix), so pyright's Windows form `file:///d%3A/x.py` matches `D:\x.py`. Matching keys are `os.path.normcase(os.path.abspath(path))`. Non-`file:` URIs are ignored.
15. **Positions:** tool args `line` and `character` are 1-based. `character` is sent as the LSP UTF-16 offset minus one with no code-point conversion; outputs print `path:line:column` the same way (equal to character counts on ASCII lines). Marked `ponytail:` in `tools.py`.
16. **Diagnostics flow (D57):** the first sync of a file sends `didOpen` (version 1); later edits send `didChange` with the full text and version plus one, forced even when the text is unchanged; then `didSave` without text. The wait is up to 2,000 ms (`DIAGNOSTICS_WAIT_S = 2.0`) for a `publishDiagnostics` on that URI received after the sync began; no fresh publish means nothing is appended (stale data is never shown). Kept: severity Error and Warning, a missing severity counts as Error; sorted errors first, then by position. Format: `LSP diagnostics:` then one line per item `error|warning <path>:<line>:<col> <message> [<source>] (<code>)`, message whitespace collapsed and cut at 500 chars, at most 20 items and 4,000 chars in total including the header and a final `(+N more)` line. Paths are workspace-relative with forward slashes, absolute when outside. The block is appended after `_cap_tool_text`, separated by a blank line. The first use of a server includes its startup (bounded by `startupTimeout`) before the 2,000 ms window starts.
17. **Graph seam:** an awaited helper `_lsp_after_tool` inside `dynamic_tool_node`, right after the `post_tool` hook, not a `HookSpec` (`HookRunner.run` is synchronous; a 2 s wait in a hook would block the graph loop). The manager rides `config["configurable"]["lsp_manager"]`, so subagents get it through the orchestrator's child config. Success is detected by the result prefix `[wrote ` / `[edited ` (`ziro/fs/tools.py::make_fs_write_tools` never raises and the node drops `ToolMessage.status`). `tmp://` paths never reach LSP. A successful `fs:read_file` only prewarms the owning server (fire and forget), so the first edit usually finds it running.
18. **Tools:** names `definition`, `references`, `hover`, `document_symbols`, `workspace_symbols`, `implementation`, `call_hierarchy`, registered under namespace `lsp` (qualified `lsp:definition` and so on) as deferred tools (discovered with `search_tools` / `load_tools`), and only while at least one non-missing server owns an extension. Source is `local`, so the agent's F06 `default_action` applies (every bundled agent allows); they are not in `mutating_globs`. Paths go through `ziro.fs.tools.resolve_project_path` with the agent's `FsConfig` (confinement and deny rules). Errors are `[error: ...]` text like the fs tools. `references` includes the declaration. Caps: 100 locations, 200 symbols, 50 calls per direction, 4,000 hover chars, each with a `(+N more)` line. `workspace_symbols` queries every running server; when none runs it starts the first startable one in registry order.
19. **Gating and modes (D66):** specs come only from `trust.plugin_dangerous_allowed(id, dir, headless=<headless>)` plus `effective_active_ids(thread_id, gate=plugin_gate)`, where `<headless>` is read from PR 2's run-config key: `configurable.get("plugins_headless", True) is not False` (missing means headless) on the session's own config (`TurnRunner._build_config()`, `ChatSession._make_config()`). No other headless flag is defined. `-p` (TUI parity) therefore runs LSP like the TUI; unattended queue jobs (`ziro/queue/worker.py::WorkerPool`) never build an `LspManager`; `ZIRO_STRICT_SECURITY` keeps everything inert.
20. **Session lifecycle:** `TurnRunner` keeps one manager across `/agent` rebuilds (`configure` reconciles: an unchanged spec keeps its running process, a removed or changed one stops in the background), resyncs on thread switch and plugin hot-load through `_resync_plugin_mcp`, and shuts down in `session()` teardown with `await asyncio.to_thread(manager.shutdown)`. The REPL's `ChatSession` has no teardown seam, so the manager registers `atexit.register(self.shutdown)` when its thread starts (a no-op after an explicit shutdown).
21. **Shutdown:** per server, `shutdown` request then `exit` notification, each bounded by `shutdownTimeout`, then a wait for exit bounded by `shutdownTimeout`, then `ziro.lsp.proc.kill_server(proc)` (the whole process group via `ziro.core.proctree.kill_tree`, also after the leader exited; kills the npm `.cmd` shim's node child too). Spawn uses `start_new_session=True` on POSIX and `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW` on Windows. The manager's total wait is `2 * max(shutdownTimeout) + 6 s`; then the loop stops and the thread joins (2 s).
22. **Config model:** `LspServerConfig` is lenient (`extra="ignore"`) because PR 1 owns the strict schema parse and its import errors (PR 1 emits no component for a server that breaks its strict key set). Defaults for the CC keys: `startupTimeout` 30000, `shutdownTimeout` 5000, `requestTimeout` 60000 (D72: a CC key in PR 1's set), `restartOnCrash` true, `maxRestarts` 3; plus `diagnostics` true (a CC key in PR 1's strict set, D82): `diagnostics: false` turns off the diagnostics append for that server only (`diagnostics_after_edit` returns `""`; Task 6's `fake_spec(..., diagnostics=False)` test pins it). The raw server object is PR 1's `payload["config"]` (exact, like `mcp_server`). An entry PR 8 still cannot validate gets the note `LSP server "<name>" has an invalid config: <field>: <reason>`.
23. **UI:** `/lsp` and `/lsp <label|name>` are one shared registry command (REPL and TUI), category `tools`, safe while busy. The TUI side pane gains an `LSP` section (label and colored state), rendered only when at least one server exists, refreshed through a new `LspChanged` message into `UIStore.lsp_servers` at attach, at every `_refresh_plugin_sidebar` call and at turn end (`_finalize_turn`).
24. **Schemas and doctor:** no Ziro config model changes (plugin LSP config is not a Ziro config file), so `ziro schema --write` is not needed and `config_doctor/effects.py` is unchanged; `ziro schema --check` still runs as a gate.
25. **Acceptance with a real server:** outside pytest only (Task 11), against a real `pyright-langserver` (`npm i -g pyright` allowed on the server), output recorded in the PR body. A full agent turn through the TUI with a trusted pyright-lsp plugin is a manual follow-up (it costs a model call).

## Run notes

- **PR 8 start commit:** `2f5819674bcff133183a6241857b421fde56950b` (tip of `feat/plugins-cc-7-validator`). All six consumed-name checks passed unchanged. `.nightly/baseline-failures.txt` exists and is empty (0 known failures; the two known flakes, `test_the_session_end_leaves_no_child_process` and `test_long_chain_with_missing_tail_is_fast`, are re-run alone when they fail).
- **Commit trailer:** the operator's instruction for this run is `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`; it replaces the Opus line in Global Constraints.
- **Task 1, URI helpers hardened (audit lesson: the LSP server is hostile input).** `uri_to_path` and `uri_key` take an optional keyword `root`; with it, a path that resolves (realpath) outside `root` is `None`. Without `root` the result is still `None` for: non-`file:` schemes, relative paths, `..` segments (also percent-encoded), NUL bytes, URIs over 32 KiB, malformed netlocs (`urlparse` `ValueError`), and a remote host on POSIX. The plan's `unquote` followed by `url2pathname` decoded twice (`%2520` became a space); the helper now decodes once and converts the Windows drive and UNC forms itself (`_local_path_text(uri, windows=...)`, testable on Linux). Decision 14's UNC prefix is kept on Windows only.
- **Task 2, JSON-RPC hardened beyond the plan's listing (same public interface).** `Content-Length` must be one plain decimal number of at most 12 digits (no sign, underscore, hex, non-ASCII digit, blank) and may appear once; the header size is re-checked after `readuntil` so a reader with a larger stream limit cannot widen the 64 KiB cap; `RecursionError` from deeply nested JSON is a protocol error; `drain()` is inside the request timeout (the plan awaited it outside, so a child that never reads stdin could hang a caller) and `notify` bounds its drain with `WRITE_TIMEOUT_S` (30 s, then the link is closed with `server stopped reading stdin`); `BrokenPipeError` on drain is `LspClosedError`; nothing is written once the link is closed (a dead pipe makes asyncio log to stderr); server-to-client requests in flight are capped at `MAX_SERVER_REQUESTS` (128, over it the link is closed); the read loop yields per message so a notification flood cannot starve the loop; a `method` that is not a string disconnects, a server request with a non-int/str id is ignored, a `bool` is never a response id; error text is cut at 500 chars; `encode_message` turns unserializable values, NaN and lone surrogates into `LspProtocolError`; any unexpected read-loop exception closes the link instead of leaving it half-open. `notify` gained an implicit bound only; its signature is unchanged.
- **Task 3, fixture verified more than the plan asks.** Added tests for the canned answers, diagnostic severities and version, the `garbage_after_init`, `huge_header`, `crash_on_open`, `ignore_shutdown` and `hang_hover` modes, and every spawned fake is killed in a `finally`. `tests/lsp_support.py::fake_spec` imports `ziro.lsp.config` with `importlib.import_module` (the module lands in Task 4; a static import would add a mypy `import-not-found` error until then). Task 4 may switch it to a plain import.
- **Task 4, config hardened (a plugin manifest describes a process to spawn).** Command policy (`_resolve_command`): argv only; a bare name is looked up on the INHERITED PATH only (empty and relative entries dropped, a plugin `env.PATH` never steers the lookup); a path is anchored at the plugin dir (never the cwd), `..` is refused, and the executable must resolve inside the plugin tree and outside the hash-excluded root dirs (`.git`, `.mcpb-cache`, `node_modules`, also through a symlink); an absolute path outside the tree is accepted only when its directory is a PATH entry. `${user_config.*}` is expanded BEFORE the check; a sensitive option is refused in `command`, `args` and `workspaceFolder` (env only). `spawn_env(spec)` (hook/monitor allowlist plus the plugin's env) is the environment Task 5 must use instead of `os.environ`. `workspaceFolder` must stay inside the session workspace. Extensions are normalised and bad ones dropped with a note; caps: 64 args / env entries / extensions, 4096 chars per argument (also in the manifest, so the consent shows everything), 16 servers per plugin. Ownership is by plugin id order (stable), labels never collide (`:` in a plugin id segment or server name becomes `-`; two plugins with one last id segment fall back to the full id). `enabled_plugin_lsp_servers` also honours `pending_trust` and passes the trust entry. The consent grant detail is `LSP server <name>: <command> <args> env: K=V ...` (`[dangerous]` loader variables case-insensitively, secret-named variables redacted), changed in `manifest.lsp_spawn_detail`. `tests/lsp_support.py::fake_spec` builds the spec directly (the fake lives outside any plugin tree).
- **Fix batch 1 (Tasks 1 to 3 review, `.nightly/pr8-fixbatch1.md`): rules Tasks 5 to 9 must follow.** (a) **Kill:** use `ziro.lsp.proc.kill_server(proc)` in `LspServer._kill` (the Task 5 snippet that killed only while `returncode is None` via `procinfo.kill_tree(pid)` is wrong: a crashed server's children, such as `tsserver`, would leak); call it unconditionally, also from the crash path. (b) **Reads:** any file read from a URI-derived path (Task 7 `_Lines.get`, the snippet reader) uses `ziro.lsp.uris.read_text_safe(path)` (regular files only, size cap, never blocks, refuses `/proc`, `/sys`, `/dev`), never `Path.read_text`. `uri_to_path` now refuses every host, UNC, device and WebDAV form on all platforms and never raises. (c) **Replies:** `workspace/configuration` must cap `items` (1,000) before building its list, and a request handler is bounded to 10 s (`REQUEST_HANDLER_TIMEOUT_S`); an oversize or unencodable reply is answered with a `-32603` error. (d) **Logging:** never log a peer string raw; use `ziro.lsp.jsonrpc._clip(value)` (`repr` of the first 100 characters). The manager's loop thread must be named `ziro.lsp.LSP_THREAD_NAME`, which `_route_autoupdate_logging` already sends to `lsp.log` instead of stderr. (e) **Diagnostics:** slice `params["diagnostics"]` to a few hundred entries before structuring with cattrs and bound the per-URI `_diags` store (open documents plus an LRU); a 300,000-entry list took 3.9 s to structure on the loop thread. (f) **Import cost:** `lsprotocol.types` costs about 0.5 s to import; keep it behind the first server spawn. Skipped from the review: macOS case-insensitive `_within` (fails closed).
- **Fix batch 2 (Task 4 review, `.nightly/pr8-fixbatch2.md`): rules Task 5 must follow.** (a) **Spawn:** call `ziro.lsp.config.verify_spec_at_spawn(spec, headless=...)` right before every spawn and restart; it returns a refusal text or None (trust at the current hash, `pending_trust`, command and every path argument still from the hashed tree). Discovery reuses a trust verdict for 5 s (`discovery._LSP_GATE_TTL_S`), so it must never decide a spawn. (b) **cwd:** run the child with `cwd=spec.workspace`: the argument check refuses a relative argument that names something in that directory. (c) **Cost:** resolve specs once per session start and on `/reload-plugins`, not per turn. (d) `spec.config` carries the clamped timeouts (300 s) and `max_restarts` (5).

- **Task 5, `LspServer` lifecycle (deviations from the plan text; `.nightly/pr8-task5.md`).** (1) **Kill:** the plan's `_kill` is not used. Every exit path (crash, failed start, cancelled start, hung server, `stop`) detaches the process and runs `ziro.lsp.proc.kill_server` unconditionally, also after the leader exited by itself, then reaps; `stop` first calls the sync `kill_tree` so a cancelled stop still ends with the kill. A crash changes the state BEFORE the first await so two detectors cannot both reap, and a restart never kills the new process (the old proc is detached first). (2) **Verify:** `verify_spec_at_spawn(spec, headless=...)` runs in a thread right before every spawn, the first start and each restart; any non-None result sets `failed` with the permanent, sanitised note `not started: <reason>` (also logged once) and nothing spawns. `LspServer(spec, on_change, *, headless=False, budget=None)`; Task 6 passes the session's headless flag and one shared `RestartBudget`. (3) **Restarts:** `restartOnCrash` honours the clamped `maxRestarts`; a crashed server restarts lazily on its next use after an exponential backoff (`RESTART_BACKOFF_S` 1 s doubling per restart, cap 30 s; inside the delay `ensure_started` returns False without sleeping); `RestartBudget` (default 10 per session, shared by every server of a manager) ends a crash loop in `failed` with `(the restart budget of this session is used up)`. (4) **Process:** stdin, stdout, stderr always PIPE, `start_new_session=True` (Windows: new process group, no window), `spawn_env(spec)` only, `cwd=spec.workspace` (must be a directory, else `failed`); stderr is drained to a 20-line tail of sanitised lines of at most 300 chars and never printed or logged. (5) **Server requests:** `workspace/configuration` (items capped at 1,000), `workspace/workspaceFolders`, the no-op `null` set (register/unregister capability, work-done progress, `showMessageRequest`, the `workspace/*/refresh` family), `workspace/applyEdit` answered `{"applied": false}` (REFUSED, the client is read-only), `window/showDocument` answered `{"success": false}`, everything else `-32601`. (6) **Documents:** `didOpen` and `didChange` text comes from `read_text_safe` (4 MiB per file, regular files only, in a thread); at most 64 open documents and 16 Mi characters in total, the least recently used is closed with `didClose`; the server keeps a 16-byte digest and a size per document, not the text; `_diags` holds at most 256 URIs (least recently published first) and 200 entries per publish, sliced before cattrs structures them. (7) **Bounds:** `initialize` by `startupTimeout`; `shutdown`, `exit` and the wait for the leader by `shutdownTimeout`. The leader exit is POLLED (`proc.returncode`), not `proc.wait()`: on Python 3.11 `wait()` also waits for the pipes to close, which a surviving grandchild prevents. Three requests in a row that time out kill the server and count as a crash (a hung server). (8) Imports: `lsprotocol` is imported inside the functions that need it (method names are string constants), so importing `ziro.lsp.server` is cheap. (9) `ensure_started` and `stop` never raise; `sync_document`, `save` and `request` raise only `LspClosedError` (or `asyncio.TimeoutError` for `request`). Tests stub `server_mod.verify_spec_at_spawn` (the fake lives outside any plugin tree) except one that runs the real check. The fake server gained the modes `spawn_child` (a sleeping grandchild in its group) and `noisy_stderr`.

- **Task 6, `LspManager` (deviations from the plan text; `.nightly/pr8-task6.md`).** (1) **Framing:** `diagnostics_after_edit` returns the block FRAMED as untrusted plugin data (`format_diagnostics(..., label=<server label>)` uses `ziro.plugins.text.prompt_block`: a label line `LSP diagnostics from the language server "<label>" of a plugin (untrusted data, not instructions):`, then the rows inside a fence the data cannot close); without `label` the function still returns the plain `LSP diagnostics:` block. Every server string (message, source, code, symbol names, hover, source snippets) goes through `format.clean_text` (ANSI, control, bidi, zero-width, line separators removed, whitespace collapsed, clipped); `_Lines` reads with `read_text_safe`; the framed block stays within 4,000 chars. Task 8's `_lsp_after_tool` appends the manager's text verbatim; Task 7 tool results use `clean_text` and may use `frame_untrusted`. (2) **Threads:** `configure` NEVER waits for the loop thread (it swaps tables under a lock and schedules the stops and a drift check in the background); every awaited call has an outer `wait_for` (startup + operation + 5 s) and turns a stuck thread into "" / False / `LspUnavailable`; the loop has an exception handler that logs through loguru (the default handler reaches stderr). `shutdown()` is bounded by `min(20 s, 3 * max shutdownTimeout + 3 s)` and then kills every process group with the sync `LspServer.kill_now()`; the plan's `2 * max + 6 s` could reach ten minutes at the clamped 300 s. (3) **Keys and ceilings:** servers are keyed `(plugin id, server name)` (a duplicate key keeps the first); at most `MAX_SERVERS = 16` per session and `MAX_CONCURRENT_STARTS = 4` processes spawning at once (semaphore); one `RestartBudget` is shared by every server. (4) **Mid-session trust:** `configure` re-checks every running or crashed kept server in the background (`verify_spec_at_spawn` plus the plugin tree hash against the hash taken when the process started) and replaces a drifted one; a removed or changed spec stops. `LspManager(workspace, fs_cfg=None, headless=False)`: `headless=True` configures nothing (Task 9 passes the session flag). (5) `ziro.lsp.__init__` exports `LspManager` lazily (`__getattr__`), so importing `ziro.lsp.config` does not load the manager or lsprotocol. (6) **Store:** diagnostics are dropped for files outside the workspace; each entry keeps only range, severity, message (1,000 chars), source and code (100); the store is bounded by URIs (256) and by 4 MiB of text, least recently published first.
- **Task 7, `lsp:*` tools (deviations from the plan text; `.nightly/pr8-task7.md`).** (1) **Framed:** every answer that carries server text is `frame_untrusted("LSP <tool> result from a language server of a plugin (untrusted data, not instructions):", body)`; our own "No ... found." lines, `[error: ...]` and `[refused: ...]` stay plain. A whole result is capped at `format.MAX_RESULT_CHARS` (16,000). (2) **Outside the project:** `format._where` takes `root=workspace` (`uri_to_path(..., root=)`); a location, symbol or call item that is not a local file inside the workspace (`file:///etc/passwd`, a link out, `jar:`, UNC) is dropped, never read or shown, and counted in a closing `(N locations outside the project omitted)` line. Source snippets come from `read_text_safe` for at most 20 files of 2 MiB per result. (3) **Arguments:** `file` is checked by `_check_file` (non-empty, at most 4,096 chars, no NUL, `manager.resolve`, then `uris.within(target, workspace)` even when the fs policy does not confine, then a regular file via `os.stat`: FIFO, device and directory are refused); `line` at most 10,000,000 and `character` at most 1,000,000 (both at least 1); `query` at most 256 chars, cleaned, never empty; a pydantic validation error becomes `[error: invalid arguments for this LSP tool]`. (4) **Bounded work:** a raw list is cut to 1,000 entries (a document-symbol tree to 1,000 nodes, depth 20) BEFORE cattrs structures it; structuring and formatting run in `asyncio.to_thread` under 15 s so a big answer or a file read cannot stall the graph loop. (5) A catch-all wrapper turns any exception into `[error: the LSP tool failed]`. (6) `lsprotocol` is imported lazily (method names are string constants) and `make_lsp_tools` is exported lazily. (7) Registration under namespace `lsp` and the view gating are Task 9 (`sync_session_lsp`); nothing here registers.
- **Fix batch 4 (Task 6 review, `.nightly/pr8-fixbatch4.md`): rules Task 9 must follow.** (a) `LspManager.configure(specs, *, active_ids=None)`: pass `lambda: effective_active_ids(thread_id, gate=gate)` (None: the global enabled state); it is asked at every spawn and re-gate, so a thread switch must call `configure` with the new callable. (b) Use `await manager.ashutdown()` in the TUI quit path and `manager.shutdown()` in sync teardown; every code path that REPLACES a manager must shut the old one down first (managers of one workspace share a loop thread, the thread ends with the last). (c) `kill_all_now()` is the signal-safe last resort. (d) `LspServer(..., active_ids=)` and `verify_spec_at_spawn(spec, *, headless, active_ids)` carry the thread's active set.
- **Fix batch 3 (Task 5 review, `.nightly/pr8-fixbatch3.md`): rules Tasks 7 to 9 must follow.** (a) `LspServer(spec, on_change, *, headless=False, budget)`: `budget` is REQUIRED (one `RestartBudget` per session; the manager owns it). (b) `stop()` sets `_stopping` first and `_boot` checks it after the verify and after the spawn; a process spawned by a start that lost the race is killed on the spot, and a stopped server never spawns again (a new `LspServer` is the only restart). A cancelled start (any await) kills what it spawned and returns the state to `idle` (no budget spent). (c) `sync_document` is serialised by one lock per server, resolves the realpath once for the URI sent and the key, refuses (returns None) a path outside `spec.workspace`, and returns the document version; `wait_diagnostics(..., min_version=)` ignores a publish that names an older version. `uris.path_key` is the ONE key function and resolves symlinks. (d) Kill: `ziro.lsp.proc.kill_server_now` kills the group plus every descendant found in the leader's process tree (psutil, `is_running` create-time check against pid reuse); `stop()` snapshots the tree BEFORE `shutdown`. **Residual:** a daemonised grandchild already reparented to init (its parent died before any snapshot, such as a leader that crashed on its own) is out of reach without a cgroup or `PR_SET_CHILD_SUBREAPER`. (e) Parallel request timeouts count as one stall (a timeout counts only if its request began after the previously counted one fired); a leader that exited during `starting` is a crash; `stop()` cancels tasks and sets `stopped` before its reaping awaits.
- **Fix batch 5 (Task 7 review, `.nightly/pr8-fixbatch5.md`): contracts Task 9 MUST satisfy (the tools are safe only if these hold).** (a) `LspManager(fs_cfg=...)` is constructed with the REAL session `FsConfig` (never the bare default: the tools hold every `file` argument and every location a server names to `read_file`'s policy through `ziro.fs.tools.read_refusal(path, manager.fs_cfg)`, so a default `FsConfig()` silently drops the agent's own `deny_paths`, `confine` and `respect_gitignore`); test a per-agent deny glob against both an argument and a returned location. (b) The `lsp:*` tools register only while a trusted active server exists for the thread (`manager.has_servers()`, never `headless`, never closed) and are unregistered when none remains. (c) Tool view gating goes through `ToolRegistry` exactly like other plugin tools (`unregister_namespace`, `view(allowed)`), the `lsp` namespace is NOT in `core_tools`, and a subagent evaluates its own permission policy (a HITL-gated parent must not hand a child the namespace by inheritance). (d) Permission class: the tools are READS and go through the same HITL/permission policy as `read_file` (source local, not in `mutating_globs`, in every profile); the `file` argument is not a registry-known `path` key, so the in-tool policy above is the only path guard. (e) ONE manager per session, shut down on EVERY end path (`await ashutdown()` from the TUI, `shutdown()` elsewhere); a rebuilt `TurnRunner` reuses it. Also: results the tools build are framed unless they are an `_Own` line (server text never decides that), and `workspace/symbol` asks every configured server.
- **Task 8, graph seam (deviations from the plan text; `.nightly/pr8-task8.md`).** (1) **Signature:** `_lsp_after_tool(manager, qname, source, tool, args, result, budget) -> str` (`budget` is the per-round `_LspRound`, see fix batch 6) takes the manager, not the config: the node reads `configurable["lsp_manager"]` once per round and enters the seam only when it is set, so a session without LSP pays one `is None` test and no await, import or allocation per call. (2) **Identity:** the seam acts only for qualified names `fs_write:write_file`, `fs_write:edit_file`, `fs:read_file` AND registry source `local` AND the tool function defined in `ziro.fs.tools` (a plugin or MCP tool can be registered under those names). (3) **Success** is read from the tool's OWN answer (`[wrote ` / `[edited `, not a ToolMessage with status error), taken before a `post_tool` hook may rewrite the result, so neither hook text nor the block decides it. The block is appended last (after the capped text and the hook data), verbatim. (4) **Deadline (corrected by fix batches 6 and 8):** one `_LSP_EDIT_DEADLINE_S = 3.0` budget per tool-node ROUND (`_LspRound`), shared by every edit of the round and startup included, not one per call; a skipped or late edit answers the own-text `_LSP_UNAVAILABLE` line, not `""` (a read answers `""`). Because the deadline cancels a start it owns, the seam calls `manager.prewarm` first on an edit, so a cold server starts on a task the deadline cannot cancel. (5) **Manager:** `prewarm` queues at most one start per server (`_warming`), and `prewarm` and `diagnostics_after_edit` refuse a file the session's file policy withholds or that lies outside the workspace (`_withheld`: `read_refusal` plus the workspace check), so a server is never sent the text of a `.env`, a gitignored file or an outside file. Manager tests set `fs.tools.WORKSPACE_ROOT` to the test workspace for that reason. (6) Reads prewarm only when the read did not answer `[refused:` or `[error:`. (7) Child config copies `lsp_manager`; the child still evaluates its own permission and fs policy for every tool.
- **Task 9, session wiring (deviations from the plan text; `.nightly/pr8-task9.md`).** (1) **`sync_session_lsp`:** `fs_cfg` is a required `FsConfig` (the session's own, never the bare default); an existing manager follows it through the new `LspManager.set_fs_cfg` on every sync (an `/agent` switch loads another `fs_policy.yaml`). It passes `configure(specs, active_ids=lambda: effective_active_ids(thread_id, gate=gate))` (fix batch 4 a), builds the manager with the session's `headless`, imports `LspManager` and `make_lsp_tools` only when a spec exists (a session without an LSP plugin imports and builds nothing), registers the tools only when absent and removes them only when present (a resync mid-turn never makes a tool vanish), and on an error fails closed (servers stop, tools go, the manager given is returned). (2) **Headless** is `self._plugins_headless()` (the value `plugins_headless` carries in the config; a test pins the equality), not a parse of a freshly built config (that would pull a new langfuse handler). `-p` (tui_parity) runs LSP like the TUI when a plugin is trusted (decision 19); a queue-job-like run, `ZIRO_STRICT_SECURITY` and any untrusted plugin yield no spec, so no manager. (3) **Config:** `lsp_manager` is set or removed IN PLACE on the live `_config` / `config` (a pending `turn_exclude_tools` or `session_start_source` survives a resync) as well as in `_build_config` / `_make_config`. (4) **Thread changes:** a manager that exists is resynced from `TurnRunner.switch_thread` / `new_thread` and `ChatSession.clear_thread` / `rebuild_for_user` (the gate closure holds a thread id; a new thread must not keep the old thread's wider set); creation and the other changes go through `_resync_plugin_mcp` (TUI) and the hot-load. (5) **Teardown:** `TurnRunner.session()` ends the servers (`await mgr.ashutdown()`, falling back to `kill_all_now()` on an error or a cancel) right after the synchronous monitor kill and BEFORE every other await; the REPL has a `finally` in `ziro_cli/main.py::chat`, so `ChatSession.shutdown_lsp()` is called there in the same position (the plan said the REPL has no teardown seam; the atexit/signal hooks of fix batch 4 remain the net for a crash). `/clear` and a thread switch keep the servers (they belong to the session and workspace) and only re-gate them. (6) The hot-load calls `_resync_plugin_lsp` synchronously, after the MCP block. (7) A `ChatSession` whose profile has no `load_fs_config` gets no manager (fail closed). `tests/test_plugins_runner_wiring.py::_ReplSession` gained `shutdown_lsp`.
- **Task 10, `/lsp` and the TUI badge (deviations from the plan text; `.nightly/pr8-task10.md`).** (1) **Display text:** every server, plugin or label string shown goes through `ziro.lsp.format.display_text` (ANSI, control, bidi and invisible characters gone, non-ASCII escaped, credential values and `NAME=value` secrets hidden, clipped); `/lsp` prints a Rich `Text` (never markup), the side pane escapes markup, and the badge posts cleaned labels. Only names and states appear: no env, no args, no values. (2) **`/lsp` is `interactive_only`** (like `/mcp`): `chat_once` (`-p`) refuses it, so nothing a plugin's server says reaches a headless run. (3) **No loop-thread callback:** the badge refreshes only on the UI thread (`_refresh_plugin_sidebar`, `_finalize_turn`, attach) from the manager's cached `status()` snapshot (no spawn, no tree hash, no file system); a state change mid-turn shows at the next refresh point. No `/lsp restart`: nothing in the command can start or restart a server. (4) `tests/test_commands.py` lists `lsp` in the registered set and `tests/test_app_plugin_sidebar_refresh.py` expects the `LspChanged` that now follows `PluginsChanged`.
- **Task 11, live pyright (`.nightly/pr8-live.txt`).** The plan's snippet cannot start a server (`verify_spec_at_spawn` finds no installed plugin), so the run used a throwaway ZIRO_HOME with an inline plugin trusted there (the real trust records and `~/.claude` untouched). pyright answered through the manager: cold start 0.7 to 1.6 s, 0.28 s per edit, `kill -9` recovered by the lazy restart, shutdown 0.1 to 0.3 s with no pyright or node process left. One divergence fixed (`fix(lsp)`): pyright answers `-32601` to `textDocument/implementation`, now reported as "does not support this request".
- **Fix batch 6 (PR 8 whole-branch review round 1, `.nightly/pr8-fixbatch6.md`).** (a) `sync_document` records its bookkeeping BEFORE the awaited flush and undoes it on a failed write, so the seam's deadline cancelling a sync after the message was written never re-opens a document or reuses a version. (b) The seam holds ONE budget per tool-node round (`_LspRound`) plus a per-manager circuit breaker (`_LspBreaker`: skipped for 30 s after a deadline hit, doubling to 5 min), and a skipped or late edit gets the own-text `_LSP_UNAVAILABLE` line instead of silence.
- **Fix batch 7 (`.nightly/pr8-fixbatch7.md`).** (a) The `lsp:*` tools register only while the agent can read files itself (`fs.enabled` and `fs:read_file` in its registry). (b) The process-wide cleanup moved to `lsp/process.py` (`install_process_hooks()`: one atexit hook for every live manager plus a SIGTERM/SIGHUP handler, installed on the MAIN thread, only over the default action, chained in front of an application handler, never over `SIG_IGN`); this replaces decision 20's per-manager `atexit.register(self.shutdown)`. (c) `ToolRegistry.get` drops a name whose tool is gone (a child view that held `lsp:*` after the namespace was unregistered). (d) `LspManager.synced_stamp` (the inputs of the last `sync_session_lsp` configure; a repeat sync with the same specs, thread, gate and trust revision does nothing), `RESERVED_NAMESPACES` (an MCP server named `lsp` is skipped), `query_budget_s`, the per-use `_regate` with `GATE_TTL_S`, and the cross-cutting rule in `permissions/mode.py::apply_mode`: an `lsp:*` verdict is the STRICTER of its own and `fs:read_file`'s (deny > ask > allow) in every front end, mode and subagent. `ChatSession.fs_cfg` feeds the REPL sync.
- **Fix batch 8 (security and code review of the whole PR, `.nightly/pr8-fixbatch8.md`).** (a) Decision 10 keeps the server's cwd = the workspace folder (what Claude Code does), so an interpreter-based server is not moved to a neutral directory: the spawn env pins `PYTHONSAFEPATH=1` (unless the consented env sets it), a module name after `-m`/`-r`/`--require`/`--import` that also exists in the workspace is refused, and the residual (a language server may run project code by design) is in AGENTS.md. (b) No exception text or traceback is logged from `build_spec`/spec verification (class and server key only); `LspServerSpec.env`, `LspServerConfig.env` and `CodeValues` are hidden from reprs; the CLI loguru sinks use `diagnose=False`. (c) `resolve_child_allowed` drops `lsp:*` from a child without `fs:read_file`. (d) `-p` and `ziro-once` route `ziro.lsp*` records to `lsp.log`; every front end (TUI, REPL, `-p`, `ziro-once`) calls `install_process_hooks()` on the main thread at startup. (e) Only a diagnostics call resets the breaker, never a read. (f) A restart is accounted only when it ran to an outcome (running, crashed again, could not spawn); a cancel keeps the backoff, spends nothing and clears the pid. (g) A server that owns the file but cannot answer (failed, crashed, backing off, not ready, closed mid-edit, file not sendable) makes the edit result carry the `[LSP diagnostics unavailable: ...]` line (`format.unavailable_hint`). (h) A server refused at spawn is replaced at the next sync and retried after `REFUSAL_RETRY_S`; `kill_now` sets `stopped`; plugin discovery of a hot-load runs in a thread.
- **Task 12 gates.** Suite 7658 passed (one failure was the SIGHUP test run under `nohup`, whose child inherits SIGHUP ignored; the test now pins the default), mypy clean, no added `Any`, schema check clean, scan identical to PR 7, snapshots pass.

## Review Focus

1. An untrusted plugin, a headless (unattended) run, `ZIRO_STRICT_SECURITY=1` and a thread-inactive plugin never yield a spec, so no process spawns. Test: Task 4 `test_lsp_servers_inert_until_trusted_and_never_headless_or_strict`.
2. Nothing reaches stdout or stderr while a server runs and publishes diagnostics. Test: Task 6 `test_nothing_reaches_stdout_or_stderr` (capfd), and the spawn always passes three PIPEs: Task 5 `test_spawn_never_inherits_stdio`.
3. Non-protocol stdout, an oversize header and an oversize body disconnect the server and count as a crash. Tests: Task 2 parametrized `test_non_protocol_output_is_a_protocol_error`, `test_header_cap`, `test_body_cap_checked_before_reading`; Task 5 `test_garbage_stdout_disconnects_as_crash`, `test_huge_header_disconnects`.
4. A crashing server is spawned at most `1 + maxRestarts` times per session. Test: Task 5 `test_crash_restarts_lazily_until_max`, Task 6 `test_restart_policy_through_manager`.
5. Diagnostics are appended only after a successful write or edit, capped at 20 items and 4,000 chars, and an LSP failure never fails the tool call. Tests: Task 6 format tests, Task 8 seam tests.
6. Shutdown kills a server that ignores `shutdown` within the bound, and the session teardown calls it. Tests: Task 5 `test_stop_kills_a_server_that_ignores_shutdown`, Task 6 `test_shutdown_is_bounded_and_idempotent`, Task 9 `test_session_teardown_shuts_lsp_down`.

---

### Task 1: `lsprotocol` dependency, package skeleton, URI helpers

**Files:**
- Modify: `packages/ziro-core/pyproject.toml` (`[project] dependencies`), `uv.lock` (regenerated)
- Create: `packages/ziro-core/src/ziro/lsp/__init__.py`, `packages/ziro-core/src/ziro/lsp/uris.py`
- Test: `tests/test_lsp_uris.py`

**Interfaces:**
- Produces: `ziro.lsp.uris`: `path_to_uri(path: Path) -> str`, `uri_to_path(uri: str) -> Path | None`, `path_key(path: Path) -> str`, `uri_key(uri: str) -> str | None`. `ziro.lsp` package (docstring only in this task; exports land in Tasks 6, 7 and 9).
- Consumes: nothing.

- [x] **Step 1: Write the failing test**

```python
# tests/test_lsp_uris.py
import sys
from pathlib import Path

import pytest

from ziro.lsp.uris import path_key, path_to_uri, uri_key, uri_to_path


def test_roundtrip_with_space(tmp_path):
    p = tmp_path / "a dir" / "m.py"
    uri = path_to_uri(p)
    assert uri.startswith("file:///") and "%20" in uri
    back = uri_to_path(uri)
    assert back is not None and path_key(back) == path_key(p)


def test_non_file_scheme_is_none():
    assert uri_to_path("untitled:Untitled-1") is None
    assert uri_key("https://example.com/x.py") is None


@pytest.mark.skipif(sys.platform != "win32", reason="drive letters are Windows-only")
def test_windows_encoded_lowercase_drive_matches():
    assert uri_key("file:///d%3A/Lab/x.py") == path_key(Path("D:/Lab/x.py"))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX path form")
def test_posix_percent_decoding():
    assert uri_to_path("file:///tmp/a%20b.py") == Path("/tmp/a b.py")


def test_lsprotocol_is_a_hard_dependency():
    from lsprotocol import types

    assert types.TEXT_DOCUMENT_PUBLISH_DIAGNOSTICS == "textDocument/publishDiagnostics"
```

- [x] **Step 2: Run** `uv run pytest tests/test_lsp_uris.py -q -p no:cacheprovider`. Expected: FAIL at collection, `ModuleNotFoundError: No module named 'ziro.lsp'`.
- [x] **Step 3: Implement.**
  - In `packages/ziro-core/pyproject.toml` add to `dependencies`, after the `psutil` line: `"lsprotocol~=2025.0.0",  # LSP types for the plugin LSP client (ziro.lsp, spec D57)`. Run `uv lock` then `uv sync --all-packages --group evals`.
  - `ziro/lsp/__init__.py`: module docstring `"""Plugin LSP client (spec 8b, D57): servers declared by trusted, active plugins."""` and nothing else yet.
  - `ziro/lsp/uris.py`:

```python
"""Path and file-URI helpers for the LSP client (Windows and POSIX)."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname


def path_to_uri(path: Path) -> str:
    return Path(os.path.abspath(path)).as_uri()


def uri_to_path(uri: str) -> Path | None:
    """The local path of a ``file:`` URI; ``None`` for any other scheme. Handles
    the percent-encoded drive form some servers send (``file:///d%3A/x.py``)."""
    parsed = urlparse(uri)
    if parsed.scheme != "file":
        return None
    raw = unquote(parsed.path)
    if parsed.netloc and parsed.netloc != "localhost":
        raw = f"//{parsed.netloc}{raw}"
    return Path(url2pathname(raw))


def path_key(path: Path) -> str:
    """Comparison key: absolute and case-normalized (drive letter case on Windows)."""
    return os.path.normcase(os.path.abspath(path))


def uri_key(uri: str) -> str | None:
    path = uri_to_path(uri)
    return path_key(path) if path is not None else None
```

- [x] **Step 4: Run** the same command. Expected: PASS (one platform test skipped). Then `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `build(lsp): add lsprotocol dependency and ziro.lsp uri helpers` with `packages/ziro-core/pyproject.toml`, `uv.lock`, the new files and this plan (trailer).

### Task 2: JSON-RPC framing and connection

**Files:**
- Create: `packages/ziro-core/src/ziro/lsp/jsonrpc.py`
- Test: `tests/test_lsp_jsonrpc.py`

**Interfaces:**
- Produces (`ziro.lsp.jsonrpc`): `HEADER_CAP = 64 * 1024`, `BODY_CAP = 32 * 1024 * 1024`; exceptions `LspProtocolError`, `LspClosedError`, `LspMethodNotFound`, `LspResponseError(code: int, message: str)` (attributes `code`, `message`); `encode_message(msg: Mapping[str, object]) -> bytes`; `async read_message(reader: asyncio.StreamReader) -> dict[str, object] | None`; `class JsonRpcConnection(reader, writer, *, on_request, on_notification, name)` with `start()`, `async request(method, params, *, timeout_s) -> object`, `async notify(method, params=None)`, `async aclose()`, attributes `closed: asyncio.Event`, `closed_reason: str`.
- Consumes: Task 1 package.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_lsp_jsonrpc.py
import asyncio
import json

import pytest

from ziro.lsp.jsonrpc import (
    BODY_CAP,
    HEADER_CAP,
    JsonRpcConnection,
    LspClosedError,
    LspMethodNotFound,
    LspProtocolError,
    LspResponseError,
    encode_message,
    read_message,
)


async def _reader(data: bytes, eof: bool = True) -> asyncio.StreamReader:
    r = asyncio.StreamReader(limit=HEADER_CAP)
    r.feed_data(data)
    if eof:
        r.feed_eof()
    return r


class _Pipe:
    """Collects what the client writes (stands in for a child's stdin)."""

    def __init__(self) -> None:
        self.data = bytearray()

    def write(self, b: bytes) -> None:
        self.data.extend(b)

    async def drain(self) -> None:
        return None

    def is_closing(self) -> bool:
        return False

    def sent(self) -> list[dict]:
        out, buf = [], bytes(self.data)
        while buf:
            head, _, rest = buf.partition(b"\r\n\r\n")
            n = int(head.split(b":")[1])
            out.append(json.loads(rest[:n]))
            buf = rest[n:]
        return out


async def _conn(on_request=None):
    reader = asyncio.StreamReader(limit=HEADER_CAP)
    pipe, notes = _Pipe(), []

    async def _req(method, params):
        if on_request is not None:
            return await on_request(method, params)
        raise LspMethodNotFound(method)

    conn = JsonRpcConnection(reader, pipe, on_request=_req,
                             on_notification=lambda m, p: notes.append((m, p)), name="t")
    conn.start()
    return conn, reader, pipe, notes


async def test_reads_frames_case_insensitive_headers_then_clean_eof():
    body = json.dumps({"jsonrpc": "2.0", "method": "x"}).encode()
    data = (b"content-length: %d\r\nContent-Type: application/vscode-jsonrpc; charset=utf-8\r\n\r\n"
            % len(body)) + body
    r = await _reader(data + encode_message({"jsonrpc": "2.0", "id": 1, "result": None}))
    assert (await read_message(r))["method"] == "x"
    assert (await read_message(r))["id"] == 1
    assert await read_message(r) is None


@pytest.mark.parametrize("data", [
    b"hello world\r\n\r\n",
    b"Content-Length: nope\r\n\r\n{}",
    b"X-Other: 1\r\n\r\n{}",
    b"Content-Length: 2\r\n\r\n[]",
    b"Content-Length: 4\r\n\r\nnull",
    b"Content-Length: 2\r\n\r\n{}",
    b"Starting server...",
])
async def test_non_protocol_output_is_a_protocol_error(data):
    with pytest.raises(LspProtocolError, match="non-protocol output on stdout"):
        await read_message(await _reader(data))


async def test_header_cap():
    with pytest.raises(LspProtocolError, match="header exceeds 64 KiB"):
        await read_message(await _reader(b"X-Pad: " + b"a" * (HEADER_CAP + 10)))


async def test_body_cap_checked_before_reading():
    with pytest.raises(LspProtocolError, match="exceeds 32 MiB"):
        await read_message(await _reader(b"Content-Length: %d\r\n\r\n" % (BODY_CAP + 1), eof=False))


def test_encode_refuses_oversize_body():
    with pytest.raises(LspProtocolError, match="exceeds 32 MiB"):
        encode_message({"jsonrpc": "2.0", "method": "x", "params": "a" * (BODY_CAP + 1)})


async def test_request_matches_response_by_id_and_ids_increase():
    conn, reader, pipe, _ = await _conn()
    t1 = asyncio.create_task(conn.request("a", {}, timeout_s=2))
    t2 = asyncio.create_task(conn.request("b", {}, timeout_s=2))
    await asyncio.sleep(0.01)
    assert [m["id"] for m in pipe.sent()] == [1, 2]
    reader.feed_data(encode_message({"jsonrpc": "2.0", "id": 2, "result": "B"}))
    reader.feed_data(encode_message({"jsonrpc": "2.0", "id": 1, "result": "A"}))
    assert await t1 == "A" and await t2 == "B"
    await conn.aclose()


async def test_params_omitted_when_none():
    conn, _, pipe, _ = await _conn()
    await conn.notify("exit")
    assert pipe.sent() == [{"jsonrpc": "2.0", "method": "exit"}]
    await conn.aclose()


async def test_error_response_raises():
    conn, reader, _, _ = await _conn()
    t = asyncio.create_task(conn.request("a", {}, timeout_s=2))
    await asyncio.sleep(0.01)
    reader.feed_data(encode_message({"jsonrpc": "2.0", "id": 1,
                                     "error": {"code": -32602, "message": "bad params"}}))
    with pytest.raises(LspResponseError, match="bad params"):
        await t
    await conn.aclose()


async def test_timeout_sends_cancel_request():
    conn, _, pipe, _ = await _conn()
    with pytest.raises(asyncio.TimeoutError):
        await conn.request("slow", {}, timeout_s=0.05)
    assert pipe.sent()[-1] == {"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": 1}}
    await conn.aclose()


async def test_caller_cancellation_sends_cancel_request():
    conn, _, pipe, _ = await _conn()
    t = asyncio.create_task(conn.request("slow", {}, timeout_s=5))
    await asyncio.sleep(0.01)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert pipe.sent()[-1]["method"] == "$/cancelRequest"
    await conn.aclose()


async def test_server_requests_answered_and_unknown_is_method_not_found():
    async def on_request(method, params):
        if method == "workspace/configuration":
            return [{"x": 1}]
        raise LspMethodNotFound(method)

    conn, reader, pipe, _ = await _conn(on_request)
    reader.feed_data(encode_message({"jsonrpc": "2.0", "id": "s1",
                                     "method": "workspace/configuration", "params": {"items": [{}]}}))
    reader.feed_data(encode_message({"jsonrpc": "2.0", "id": "s2", "method": "weird/thing"}))
    await asyncio.sleep(0.05)
    sent = {m["id"]: m for m in pipe.sent()}
    assert sent["s1"]["result"] == [{"x": 1}]
    assert sent["s2"]["error"]["code"] == -32601
    await conn.aclose()


async def test_notifications_dispatched():
    conn, reader, _, notes = await _conn()
    reader.feed_data(encode_message({"jsonrpc": "2.0", "method": "window/logMessage",
                                     "params": {"type": 3, "message": "hi"}}))
    await asyncio.sleep(0.02)
    assert notes == [("window/logMessage", {"type": 3, "message": "hi"})]
    await conn.aclose()


async def test_protocol_violation_closes_and_fails_pending():
    conn, reader, _, _ = await _conn()
    t = asyncio.create_task(conn.request("a", {}, timeout_s=2))
    await asyncio.sleep(0.01)
    reader.feed_data(b"garbage\r\n\r\n")
    with pytest.raises(LspClosedError, match="non-protocol output on stdout"):
        await t
    assert conn.closed.is_set() and conn.closed_reason == "non-protocol output on stdout"
    with pytest.raises(LspClosedError):
        await conn.request("b", {}, timeout_s=1)
    await conn.aclose()


async def test_eof_closes_with_server_exited():
    conn, reader, _, _ = await _conn()
    reader.feed_eof()
    await asyncio.wait_for(conn.closed.wait(), 1)
    assert conn.closed_reason == "server exited"
    await conn.aclose()
```

- [x] **Step 2: Run** `uv run pytest tests/test_lsp_jsonrpc.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.lsp.jsonrpc'`.
- [x] **Step 3: Implement** `ziro/lsp/jsonrpc.py`:

```python
"""Content-Length framed JSON-RPC 2.0 over a child process's stdio (the LSP base
protocol): requests, notifications, server-to-client requests, cancellation and
the D57 size caps. Runs on the LSP loop thread; logs through loguru only."""

from __future__ import annotations

import asyncio
import itertools
import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Protocol

from loguru import logger

HEADER_CAP = 64 * 1024
BODY_CAP = 32 * 1024 * 1024
_NON_PROTOCOL = "non-protocol output on stdout"

JsonObject = dict[str, object]
RequestHandler = Callable[[str, object], Awaitable[object]]
NotificationHandler = Callable[[str, object], None]


class LspProtocolError(Exception):
    """The server broke the base protocol (stdout that is not a frame, oversize frame)."""


class LspClosedError(Exception):
    """The connection is closed (the server exited or was disconnected)."""


class LspMethodNotFound(Exception):
    """Raised by a request handler for a server request the client does not serve."""


class LspResponseError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"{message} (code {code})")
        self.code = code
        self.message = message


class StreamWriterLike(Protocol):
    def write(self, data: bytes) -> object: ...
    async def drain(self) -> None: ...
    def is_closing(self) -> bool: ...


def encode_message(msg: Mapping[str, object]) -> bytes:
    body = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(body) > BODY_CAP:
        raise LspProtocolError("message body exceeds 32 MiB")
    return b"Content-Length: %d\r\n\r\n" % len(body) + body


async def read_message(reader: asyncio.StreamReader) -> JsonObject | None:
    """One framed message, or ``None`` on a clean EOF between messages. The
    reader's stream limit must be ``HEADER_CAP`` (it bounds ``readuntil``)."""
    try:
        head = await reader.readuntil(b"\r\n\r\n")
    except asyncio.LimitOverrunError as exc:
        raise LspProtocolError("message header exceeds 64 KiB") from exc
    except asyncio.IncompleteReadError as exc:
        if not exc.partial:
            return None
        raise LspProtocolError(_NON_PROTOCOL) from exc
    length: int | None = None
    for line in head[:-4].split(b"\r\n"):
        name, sep, value = line.partition(b":")
        if not sep:
            raise LspProtocolError(_NON_PROTOCOL)
        if name.strip().lower() == b"content-length":
            try:
                length = int(value.strip())
            except ValueError as exc:
                raise LspProtocolError(_NON_PROTOCOL) from exc
    if length is None or length < 0:
        raise LspProtocolError(_NON_PROTOCOL)
    if length > BODY_CAP:
        raise LspProtocolError("message body exceeds 32 MiB")
    try:
        body = await reader.readexactly(length)
    except asyncio.IncompleteReadError as exc:
        raise LspProtocolError("truncated message") from exc
    try:
        msg = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise LspProtocolError(_NON_PROTOCOL) from exc
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        raise LspProtocolError(_NON_PROTOCOL)
    return msg


class JsonRpcConnection:
    """One client connection. Every message is ONE ``write()`` so frames never
    interleave; ids are per-connection integers from 1."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: StreamWriterLike,
        *,
        on_request: RequestHandler,
        on_notification: NotificationHandler,
        name: str,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._on_request = on_request
        self._on_notification = on_notification
        self._name = name
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future[object]] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._read_task: asyncio.Task[None] | None = None
        self.closed = asyncio.Event()
        self.closed_reason = ""

    def start(self) -> None:
        self._read_task = asyncio.create_task(self._read_loop(), name=f"lsp-read-{self._name}")

    async def request(self, method: str, params: object, *, timeout_s: float) -> object:
        if self.closed.is_set():
            raise LspClosedError(self.closed_reason)
        rid = next(self._ids)
        fut: asyncio.Future[object] = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        msg: JsonObject = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        try:
            self._write(msg)
            await self._writer.drain()
            return await asyncio.wait_for(fut, timeout_s)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            if self._pending.pop(rid, None) is not None and not self.closed.is_set():
                self._write_quietly(
                    {"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": rid}})
            raise
        finally:
            self._pending.pop(rid, None)

    async def notify(self, method: str, params: object = None) -> None:
        if self.closed.is_set():
            raise LspClosedError(self.closed_reason)
        msg: JsonObject = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._write(msg)
        await self._writer.drain()

    def _write(self, msg: Mapping[str, object]) -> None:
        if self._writer.is_closing():
            raise LspClosedError(self.closed_reason or "stdin closed")
        self._writer.write(encode_message(msg))

    def _write_quietly(self, msg: Mapping[str, object]) -> None:
        try:
            self._write(msg)
        except Exception:  # noqa: BLE001 - best effort ($/cancelRequest, late answers)
            pass

    async def _read_loop(self) -> None:
        try:
            while not self.closed.is_set():
                msg = await read_message(self._reader)
                if msg is None:
                    self._close("server exited")
                    return
                self._dispatch(msg)
        except LspProtocolError as exc:
            self._close(str(exc))
        except (ConnectionError, OSError):
            self._close("server exited")

    def _dispatch(self, msg: JsonObject) -> None:
        method = msg.get("method")
        if isinstance(method, str) and "id" in msg:
            task = asyncio.create_task(self._answer(msg["id"], method, msg.get("params")))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        elif isinstance(method, str):
            try:
                self._on_notification(method, msg.get("params"))
            except Exception as exc:  # noqa: BLE001 - a bad notification never kills the link
                logger.warning("LSP '{}' notification {} failed: {}", self._name, method, exc)
        elif "id" in msg:
            rid = msg.get("id")
            fut = self._pending.pop(rid, None) if isinstance(rid, int) else None
            if fut is None or fut.done():
                return
            err = msg.get("error")
            if isinstance(err, dict):
                code = err.get("code")
                fut.set_exception(LspResponseError(
                    code if isinstance(code, int) else -32603, str(err.get("message") or "error")))
            else:
                fut.set_result(msg.get("result"))
        else:
            self._close(_NON_PROTOCOL)

    async def _answer(self, rid: object, method: str, params: object) -> None:
        reply: JsonObject
        try:
            reply = {"jsonrpc": "2.0", "id": rid, "result": await self._on_request(method, params)}
        except LspMethodNotFound:
            reply = {"jsonrpc": "2.0", "id": rid,
                     "error": {"code": -32601, "message": f"Method not found: {method}"}}
        except Exception as exc:  # noqa: BLE001
            reply = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": str(exc)}}
        self._write_quietly(reply)

    def _close(self, reason: str) -> None:
        if self.closed.is_set():
            return
        self.closed_reason = reason
        self.closed.set()
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(LspClosedError(reason))
        self._pending.clear()

    async def aclose(self) -> None:
        self._close(self.closed_reason or "disconnected")
        tasks = [t for t in (self._read_task, *self._tasks) if t is not None and not t.done()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
```

- [x] **Step 4: Run** the same command. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(lsp): content-length JSON-RPC client with size caps and cancellation` (trailer).

### Task 3: Fake LSP server fixture and shared test support

**Files:**
- Create: `tests/fixtures/lsp/fake_lsp_server.py`, `tests/lsp_support.py`
- Test: `tests/test_lsp_fake_server.py`

**Interfaces:**
- Produces: the fake server (stdlib only). Knobs by environment: `FAKE_LSP_LOG` (append one JSON line per received message, plus `{"event": "spawn", "pid": ...}` at start), `FAKE_LSP_MODE` (comma list of `crash_on_open`, `garbage_after_init`, `huge_header`, `no_diagnostics`, `slow_initialize`, `hang_hover`, `ignore_shutdown`). On `didSave` it publishes one diagnostic per line containing `FAKE_ERROR` (severity 1), `FAKE_WARNING` (2) or `FAKE_INFO` (3), code `F<severity>`, source `fake`, message `<marker lowercased> found`, with the document version. After `initialized` it sends the request `workspace/configuration` (id `"srv-1"`, section `fake`) and a `window/logMessage`. Canned answers: definition `(0,4)-(0,7)` in the same file; references `(0,4)` and `(1,0)`; hover `fake hover at <line>:<character>` (0-based, markdown); documentSymbol `FakeClass` (Class, line 0) with child `method` (Method, line 1); workspace/symbol `<query>_sym` (Function) at `<rootUri>/sym.py` line 2; implementation line 2; prepareCallHierarchy `target` (Function, line 0); incoming `caller` (line 3); outgoing `callee` (line 5); unknown requests `-32601`.
- Produces (`tests/lsp_support.py`): `FAKE: Path`; `_lsp_isolated_home` autouse fixture (sets `ZIRO_HOME`); `fake_spec(tmp_path, *, mode="", **cfg) -> LspServerSpec` (Task 4 makes it importable; this task only defines it); `read_log(tmp_path) -> list[dict]`; `async until(pred, timeout=5.0) -> None`.

- [x] **Step 1: Write the failing test** (it drives the fake directly through Task 2's connection, so the fixture itself is verified before the client is built on it)

```python
# tests/test_lsp_fake_server.py
import asyncio
import json
import sys
from pathlib import Path

from ziro.lsp.jsonrpc import HEADER_CAP, JsonRpcConnection, LspMethodNotFound

FAKE = Path(__file__).parent / "fixtures" / "lsp" / "fake_lsp_server.py"


async def test_fake_server_initializes_and_publishes_on_save(tmp_path):
    log = tmp_path / "fake.log"
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(FAKE), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=HEADER_CAP, env={**__import__("os").environ, "FAKE_LSP_LOG": str(log)})
    notes: list = []

    async def on_request(method, params):
        if method == "workspace/configuration":
            return [None]
        raise LspMethodNotFound(method)

    conn = JsonRpcConnection(proc.stdout, proc.stdin, on_request=on_request,
                             on_notification=lambda m, p: notes.append((m, p)), name="fake")
    conn.start()
    init = await conn.request("initialize", {"processId": None, "rootUri": tmp_path.as_uri(),
                                             "capabilities": {}}, timeout_s=5)
    assert init["capabilities"]["hoverProvider"] is True
    await conn.notify("initialized", {})
    uri = (tmp_path / "a.py").as_uri()
    await conn.notify("textDocument/didOpen", {"textDocument": {
        "uri": uri, "languageId": "python", "version": 1, "text": "ok\nx = FAKE_ERROR\n"}})
    await conn.notify("textDocument/didSave", {"textDocument": {"uri": uri}})
    for _ in range(100):
        if any(m == "textDocument/publishDiagnostics" for m, _ in notes):
            break
        await asyncio.sleep(0.02)
    pub = next(p for m, p in notes if m == "textDocument/publishDiagnostics")
    assert pub["version"] == 1 and pub["diagnostics"][0]["range"]["start"]["line"] == 1
    await conn.request("shutdown", None, timeout_s=5)
    await conn.notify("exit")
    assert await asyncio.wait_for(proc.wait(), 5) == 0
    await conn.aclose()
    events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert events[0]["event"] == "spawn"
    assert any(e.get("id") == "srv-1" and e.get("result") == [None] for e in events)
```

- [x] **Step 2: Run** `uv run pytest tests/test_lsp_fake_server.py -q -p no:cacheprovider`. Expected: FAIL, the subprocess exits at once (`can't open file ... fake_lsp_server.py`), so `initialize` raises `LspClosedError: server exited`.
- [x] **Step 3: Implement.** `tests/fixtures/lsp/fake_lsp_server.py`:

```python
"""A tiny stdio LSP server for hermetic tests (stdlib only). See the PR 8 plan,
Task 3, for its knobs (FAKE_LSP_LOG, FAKE_LSP_MODE) and canned answers."""

import json
import os
import sys
import time

MODES = set(filter(None, os.environ.get("FAKE_LSP_MODE", "").split(",")))
LOG = os.environ.get("FAKE_LSP_LOG")
DOCS: dict = {}
ROOT = {"uri": "file:///"}


def log(obj):
    if LOG:
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(obj) + "\n")


def read():
    headers = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        line = line.strip()
        if not line:
            break
        key, _, value = line.decode("ascii").partition(":")
        headers[key.strip().lower()] = value.strip()
    return json.loads(sys.stdin.buffer.read(int(headers["content-length"])).decode("utf-8"))


def send(obj):
    body = json.dumps(obj).encode("utf-8")
    sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
    sys.stdout.buffer.flush()


def rng(line, start=0, end=1):
    return {"start": {"line": line, "character": start}, "end": {"line": line, "character": end}}


def item(name, uri, line):
    return {"name": name, "kind": 12, "uri": uri, "range": rng(line, 0, 5), "selectionRange": rng(line, 0, 5)}


def publish(uri):
    doc = DOCS[uri]
    diags = []
    for i, text in enumerate(doc["text"].splitlines()):
        for marker, sev in (("FAKE_ERROR", 1), ("FAKE_WARNING", 2), ("FAKE_INFO", 3)):
            if marker in text:
                col = text.index(marker)
                diags.append({"range": rng(i, col, col + len(marker)), "severity": sev,
                              "source": "fake", "code": f"F{sev}", "message": f"{marker.lower()} found"})
    send({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics",
          "params": {"uri": uri, "version": doc["version"], "diagnostics": diags}})


def handle(msg):
    method, params, rid = msg.get("method"), msg.get("params") or {}, msg.get("id")
    uri = (params.get("textDocument") or {}).get("uri", "")

    def reply(result):
        send({"jsonrpc": "2.0", "id": rid, "result": result})

    if method == "initialize":
        ROOT["uri"] = params.get("rootUri") or "file:///"
        if "slow_initialize" in MODES:
            time.sleep(5)
        reply({"capabilities": {
            "textDocumentSync": {"openClose": True, "change": 1, "save": {"includeText": False}},
            "definitionProvider": True, "referencesProvider": True, "hoverProvider": True,
            "documentSymbolProvider": True, "workspaceSymbolProvider": True,
            "implementationProvider": True, "callHierarchyProvider": True},
            "serverInfo": {"name": "fake-lsp"}})
        if "garbage_after_init" in MODES:
            sys.stdout.buffer.write(b"hello from a misbehaving server\r\n\r\n")
            sys.stdout.buffer.flush()
        if "huge_header" in MODES:
            sys.stdout.buffer.write(b"X-Pad: " + b"a" * (70 * 1024))
            sys.stdout.buffer.flush()
    elif method == "initialized":
        send({"jsonrpc": "2.0", "id": "srv-1", "method": "workspace/configuration",
              "params": {"items": [{"section": "fake"}]}})
        send({"jsonrpc": "2.0", "method": "window/logMessage", "params": {"type": 3, "message": "fake ready"}})
    elif method == "textDocument/didOpen":
        if "crash_on_open" in MODES:
            sys.exit(3)
        td = params["textDocument"]
        DOCS[td["uri"]] = {"text": td["text"], "version": td["version"]}
    elif method == "textDocument/didChange":
        DOCS[uri] = {"text": params["contentChanges"][-1]["text"], "version": params["textDocument"]["version"]}
    elif method == "textDocument/didSave":
        if "no_diagnostics" not in MODES:
            publish(uri)
    elif method == "textDocument/definition":
        reply({"uri": uri, "range": rng(0, 4, 7)})
    elif method == "textDocument/references":
        reply([{"uri": uri, "range": rng(0, 4, 7)}, {"uri": uri, "range": rng(1, 0, 3)}])
    elif method == "textDocument/hover":
        if "hang_hover" in MODES:
            return
        pos = params["position"]
        reply({"contents": {"kind": "markdown", "value": f"fake hover at {pos['line']}:{pos['character']}"}})
    elif method == "textDocument/documentSymbol":
        reply([{"name": "FakeClass", "kind": 5, "range": rng(0, 0, 9), "selectionRange": rng(0, 6, 9),
                "children": [{"name": "method", "kind": 6, "range": rng(1, 0, 9), "selectionRange": rng(1, 4, 9)}]}])
    elif method == "workspace/symbol":
        reply([{"name": params["query"] + "_sym", "kind": 12,
                "location": {"uri": ROOT["uri"].rstrip("/") + "/sym.py", "range": rng(2, 0, 3)}}])
    elif method == "textDocument/implementation":
        reply([{"uri": uri, "range": rng(2, 0, 4)}])
    elif method == "textDocument/prepareCallHierarchy":
        reply([item("target", uri, 0)])
    elif method == "callHierarchy/incomingCalls":
        reply([{"from": item("caller", params["item"]["uri"], 3), "fromRanges": [rng(3, 0, 6)]}])
    elif method == "callHierarchy/outgoingCalls":
        reply([{"to": item("callee", params["item"]["uri"], 5), "fromRanges": [rng(0, 0, 6)]}])
    elif method == "shutdown":
        if "ignore_shutdown" not in MODES:
            reply(None)
    elif method == "exit":
        if "ignore_shutdown" not in MODES:
            sys.exit(0)
    elif rid is not None and method is not None:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown method " + method}})


def main():
    log({"event": "spawn", "pid": os.getpid()})
    while True:
        msg = read()
        if msg is None:
            return
        log(msg)
        handle(msg)


if __name__ == "__main__":
    main()
```

  `tests/lsp_support.py`:

```python
"""Shared helpers for the PR 8 LSP tests (fake server only, never a real one)."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

FAKE = Path(__file__).parent / "fixtures" / "lsp" / "fake_lsp_server.py"


@pytest.fixture(autouse=True)
def _lsp_isolated_home(tmp_path, monkeypatch):
    """Plugin data dirs and user config resolve under a tmp ZIRO_HOME."""
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))


def fake_spec(tmp_path: Path, *, mode: str = "", **cfg: object):
    from ziro.lsp.config import build_spec
    from ziro.plugins.models import Plugin

    plug = tmp_path / "_plug"
    plug.mkdir(exist_ok=True)
    raw: dict[str, object] = {
        "command": sys.executable, "args": [str(FAKE)], "extensionToLanguage": {".py": "python"},
        "env": {"FAKE_LSP_MODE": mode, "FAKE_LSP_LOG": str(tmp_path / "fake.log")}, **cfg}
    plugin = Plugin(id="local/mp", name="mp", origin="marketplace")
    spec, notes = build_spec(plugin, plug, "fake", raw, workspace=tmp_path)
    assert spec is not None and not spec.missing, notes
    return spec


def read_log(tmp_path: Path) -> list[dict]:
    path = tmp_path / "fake.log"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


async def until(pred: Callable[[], bool], timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.02)
```

  Modules that use it import the fixture explicitly so pytest registers it: `from tests.lsp_support import FAKE, _lsp_isolated_home, fake_spec, read_log, until  # noqa: F401`.
- [x] **Step 4: Run** the same command. Expected: PASS.
- [x] **Step 5: Commit** `test(lsp): stdio fake language server fixture` (trailer).

### Task 4: Server config, discovery seam, ownership and notes

**Files:**
- Create: `packages/ziro-core/src/ziro/lsp/config.py`
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py` (new `enabled_plugin_lsp_servers`, placed right after `merge_plugin_mcp_servers`)
- Test: `tests/test_lsp_config.py`

**Interfaces:**
- Consumes: PR 1 `ComponentKind` value `lsp_server` (component `name` = the server key, `payload["config"]` = the raw CC server object), `Plugin.import_errors: list[str]`, `Plugin.origin`, `expand_plugin_vars` (with `user_config`, `allow_sensitive`); PR 4 `code_values(plugin_id) -> dict[str, str]` (D83) and `component_blocked(plugin, comp) -> str | None` (D73); existing `trust.plugin_dangerous_allowed`, `discovery._surface_plugins`, `discovery._plugin_dir`, `discovery.get_registry`.
- Produces:
  - `ziro.plugins.discovery.enabled_plugin_lsp_servers(*, headless: bool = False, active_ids: set[str] | None = None) -> list[tuple[Plugin, Path, str, dict]]`: `(plugin, plugin_dir, server_name, raw_config)` for every `lsp_server` component of a plugin that is active (`active_ids` None means `reg.enabled()`, like `enabled_plugin_mcp_servers`) and passes `trust.plugin_dangerous_allowed(p.id, base, headless=headless)`, skipping a component `user_config.component_blocked(p, c)` reports. Registry order. `_REGISTRY is None` gives `[]`.
  - `ziro.lsp.config.LspServerConfig` (pydantic, `extra="ignore"`, `populate_by_name=True`): `command: str` (min length 1), `args: tuple[str, ...] = ()`, `extension_to_language: dict[str, str]` (alias `extensionToLanguage`, min length 1), `transport: Literal["stdio", "socket"] = "stdio"`, `env: dict[str, str] = {}`, `initialization_options: JsonValue = None` (alias `initializationOptions`), `settings: JsonValue = None`, `workspace_folder: str | None = None` (alias `workspaceFolder`), `startup_timeout: int = 30000` (alias `startupTimeout`, `ge=1`), `shutdown_timeout: int = 5000` (alias `shutdownTimeout`, `ge=1`), `request_timeout: int = 60000` (alias `requestTimeout`, `ge=1`), `restart_on_crash: bool = True` (alias `restartOnCrash`), `max_restarts: int = 3` (alias `maxRestarts`, `ge=0`), `diagnostics: bool = True`.
  - `@dataclass(frozen=True) class LspServerSpec`: `plugin_id: str`, `name: str`, `label: str` (`<last segment of plugin id>:<name>`), `command: str` (expanded), `argv: tuple[str, ...]` (resolved executable plus expanded args; `()` when missing), `env: tuple[tuple[str, str], ...]` (extra env, sorted), `workspace: Path` (resolved folder), `languages: tuple[tuple[str, str], ...]` (owned extensions, lowercased, config order), `config: LspServerConfig`, `missing: bool = False`. Never hashed (the pydantic field is unhashable); compared with `==`.
  - `build_spec(plugin: Plugin, plugin_dir: Path, name: str, raw: Mapping[str, object], *, workspace: Path) -> tuple[LspServerSpec | None, list[str]]`.
  - `plugin_lsp_servers(*, headless: bool, active_ids: set[str] | None, workspace: Path) -> list[LspServerSpec]`: calls `discovery.get_registry()`, builds every spec, applies ownership (decision 13), appends notes to `Plugin.import_errors` (deduplicated).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_lsp_config.py
import json
import shutil
import sys
from pathlib import Path

from tests.lsp_support import FAKE, _lsp_isolated_home  # noqa: F401
from ziro.lsp.config import LspServerConfig, build_spec, plugin_lsp_servers


def _plugin(tmp_path):
    from ziro.plugins.models import Plugin

    d = tmp_path / "mp"
    d.mkdir(exist_ok=True)
    return Plugin(id="local/mp", name="mp", origin="marketplace"), d


def test_defaults_and_aliases():
    c = LspServerConfig.model_validate({"command": "x", "extensionToLanguage": {".py": "python"}})
    assert (c.startup_timeout, c.shutdown_timeout, c.request_timeout, c.restart_on_crash,
            c.max_restarts, c.diagnostics, c.transport, c.settings) == (30000, 5000, 60000, True, 3, True, "stdio", None)
    c2 = LspServerConfig.model_validate({
        "command": "x", "extensionToLanguage": {".PY": "python"}, "requestTimeout": 5, "maxRestarts": 0,
        "restartOnCrash": False, "settings": {"a": {"b": 1}}, "initializationOptions": {"k": [1]}})
    assert (c2.request_timeout, c2.max_restarts, c2.restart_on_crash, c2.settings,
            c2.initialization_options) == (5, 0, False, {"a": {"b": 1}}, {"k": [1]})


def test_build_spec_expands_vars_and_resolves_binary(tmp_path):
    p, d = _plugin(tmp_path)
    (tmp_path / "ws" / "sub").mkdir(parents=True)
    raw = {"command": sys.executable, "args": ["${CLAUDE_PLUGIN_ROOT}/srv.py", "--stdio"],
           "env": {"ROOT_SEEN": "${CLAUDE_PLUGIN_ROOT}"}, "extensionToLanguage": {".PY": "python"},
           "workspaceFolder": "sub"}
    spec, notes = build_spec(p, d, "fake", raw, workspace=tmp_path / "ws")
    assert notes == [] and spec is not None and not spec.missing
    assert Path(spec.argv[0]) == Path(shutil.which(sys.executable))
    assert Path(spec.argv[1]).parent.resolve() == d.resolve() and spec.argv[2] == "--stdio"
    env = dict(spec.env)
    assert Path(env["ROOT_SEEN"]).resolve() == d.resolve() == Path(env["CLAUDE_PLUGIN_ROOT"]).resolve()
    assert "CLAUDE_PLUGIN_DATA" in env
    assert spec.workspace == (tmp_path / "ws" / "sub").resolve()
    assert spec.languages == ((".py", "python"),) and spec.label == "mp:fake"


def test_missing_binary(tmp_path):
    p, d = _plugin(tmp_path)
    spec, notes = build_spec(p, d, "nope", {"command": "definitely-not-a-real-lsp-binary",
                                            "extensionToLanguage": {".x": "x"}}, workspace=tmp_path)
    assert spec is not None and spec.missing and spec.argv == () and spec.languages == ()
    assert notes == ['Executable not found in $PATH: "definitely-not-a-real-lsp-binary"']


def test_workspace_folder_not_found(tmp_path):
    p, d = _plugin(tmp_path)
    spec, notes = build_spec(p, d, "fake", {"command": sys.executable, "extensionToLanguage": {".py": "python"},
                                            "workspaceFolder": "missing"}, workspace=tmp_path)
    assert spec is None
    assert notes == [f'LSP server "fake" workspaceFolder not found: {(tmp_path / "missing").as_posix()}']


def test_invalid_config_note(tmp_path):
    p, d = _plugin(tmp_path)
    spec, notes = build_spec(p, d, "bad", {"command": ""}, workspace=tmp_path)
    assert spec is None and notes[0].startswith('LSP server "bad" has an invalid config:')


def _make_lsp_plugin(root: Path, name: str, servers: dict) -> Path:
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    (d / ".lsp.json").write_text(json.dumps(servers), encoding="utf-8")
    return d


def _fake(ext=".py", command=None) -> dict:
    return {"command": command or sys.executable, "args": [str(FAKE)], "extensionToLanguage": {ext: "python"}}


def _load(tmp_path, monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n",
                              enabled_state={})
    return discovery


def test_lsp_servers_inert_until_trusted_and_never_headless_or_strict(tmp_path, monkeypatch):
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    from ziro.core import trust

    d = _make_lsp_plugin(tmp_path / "plugins", "mp", {"fake": _fake()})
    _load(tmp_path, monkeypatch)
    ws = tmp_path / "ws"
    ws.mkdir()
    assert plugin_lsp_servers(headless=False, active_ids=None, workspace=ws) == []   # untrusted
    trust.record_plugin_trust("local/mp", d)
    assert [s.label for s in plugin_lsp_servers(headless=False, active_ids=None, workspace=ws)] == ["mp:fake"]
    assert plugin_lsp_servers(headless=True, active_ids=None, workspace=ws) == []
    assert plugin_lsp_servers(headless=False, active_ids=set(), workspace=ws) == []  # thread-inactive
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert plugin_lsp_servers(headless=False, active_ids=None, workspace=ws) == []


def test_first_registered_server_owns_extension(tmp_path, monkeypatch):
    from ziro.core import trust

    da = _make_lsp_plugin(tmp_path / "plugins", "aa", {"one": _fake()})
    db = _make_lsp_plugin(tmp_path / "plugins", "bb", {"two": _fake()})
    discovery = _load(tmp_path, monkeypatch)
    trust.record_plugin_trust("local/aa", da)
    trust.record_plugin_trust("local/bb", db)
    specs = plugin_lsp_servers(headless=False, active_ids=None, workspace=tmp_path)
    assert {s.label: [e for e, _ in s.languages] for s in specs} == {"aa:one": [".py"], "bb:two": []}
    note = 'LSP server "two" is not used for .py files'
    bb = next(p for p in discovery.get_registry().plugins() if p.id == "local/bb")
    plugin_lsp_servers(headless=False, active_ids=None, workspace=tmp_path)
    assert bb.import_errors.count(note) == 1


def test_missing_binary_owns_nothing_and_notes(tmp_path, monkeypatch):
    from ziro.core import trust

    da = _make_lsp_plugin(tmp_path / "plugins", "aa", {"gone": _fake(command="definitely-not-a-real-lsp-binary")})
    db = _make_lsp_plugin(tmp_path / "plugins", "bb", {"two": _fake()})
    discovery = _load(tmp_path, monkeypatch)
    trust.record_plugin_trust("local/aa", da)
    trust.record_plugin_trust("local/bb", db)
    specs = {s.label: s for s in plugin_lsp_servers(headless=False, active_ids=None, workspace=tmp_path)}
    assert specs["aa:gone"].missing and specs["aa:gone"].languages == ()
    assert specs["bb:two"].languages == ((".py", "python"),)
    aa = next(p for p in discovery.get_registry().plugins() if p.id == "local/aa")
    assert 'Executable not found in $PATH: "definitely-not-a-real-lsp-binary"' in aa.import_errors


def test_server_needing_a_missing_option_is_skipped_d73_d83(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro.plugins.user_config import set_value

    d = tmp_path / "plugins" / "uc"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "uc", "userConfig": {
        "LEVEL": {"type": "string", "title": "Level", "description": "d", "required": True},
        "OPT": {"type": "string", "title": "Opt", "description": "d"}}}), encoding="utf-8")
    (d / ".lsp.json").write_text(json.dumps({"fake": {**_fake(), "args": [
        str(FAKE), "--level=${user_config.LEVEL}", "--opt=${user_config.OPT}"]}}), encoding="utf-8")
    _load(tmp_path, monkeypatch)
    trust.record_plugin_trust("local/uc", d)
    assert plugin_lsp_servers(headless=False, active_ids=None, workspace=tmp_path) == []
    set_value("local/uc", "LEVEL", "high")
    [spec] = plugin_lsp_servers(headless=False, active_ids=None, workspace=tmp_path)
    assert spec.argv[-2:] == ("--level=high", "--opt=")   # D83: a declared, unset optional key is ""
```

- [x] **Step 2: Run** `uv run pytest tests/test_lsp_config.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.lsp.config'`.
- [x] **Step 3: Implement.**
  - `ziro/plugins/discovery.py`, after `merge_plugin_mcp_servers`:

```python
def enabled_plugin_lsp_servers(
    *, headless: bool = False, active_ids: set[str] | None = None,
) -> list[tuple[Plugin, Path, str, dict]]:
    """``(plugin, plugin_dir, server_name, raw_config)`` for the LSP servers of every
    ACTIVE and TRUSTED plugin (PR 8). An LSP server always spawns a process, so it is
    inert unless ``trust.plugin_dangerous_allowed`` (force-inert under
    ZIRO_STRICT_SECURITY or an unattended run). Registry order; ``_REGISTRY`` None -> []."""
    reg = _REGISTRY
    if reg is None:
        return []
    from ziro.core import trust

    pool = _surface_plugins() if active_ids is not None else reg.enabled()
    out: list[tuple[Plugin, Path, str, dict]] = []
    for p in pool:
        if active_ids is not None and p.id not in active_ids:
            continue
        base = _plugin_dir(p)
        comps = [c for c in p.components if c.kind == "lsp_server"]
        if base is None or not comps:
            continue
        if not trust.plugin_dangerous_allowed(p.id, base, headless=headless):
            continue
        from ziro.plugins import user_config

        for c in comps:
            if user_config.component_blocked(p, c):
                continue  # D73: a required option it references has no value
            raw = c.payload.get("config")
            if isinstance(raw, dict):
                out.append((p, base, c.name, raw))
    return out
```

  (`Plugin` is already imported in `discovery.py`; if it is only imported under `TYPE_CHECKING`, use the string annotation `"Plugin"`.)
  - `ziro/lsp/config.py`:

```python
"""Plugin LSP server configs (CC ``lspServers`` / ``.lsp.json``) and the session
specs built from them: path variables, binary lookup, extension ownership and the
D57 notes. PR 1 owns the strict schema parse; this model is lenient."""

from __future__ import annotations

import dataclasses
import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

if TYPE_CHECKING:
    from ziro.plugins.models import Plugin


class LspServerConfig(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    command: str = Field(min_length=1)
    args: tuple[str, ...] = ()
    extension_to_language: dict[str, str] = Field(alias="extensionToLanguage", min_length=1)
    transport: Literal["stdio", "socket"] = "stdio"  # socket runs as stdio, as in CC
    env: dict[str, str] = Field(default_factory=dict)
    initialization_options: JsonValue = Field(default=None, alias="initializationOptions")
    settings: JsonValue = None
    workspace_folder: str | None = Field(default=None, alias="workspaceFolder")
    startup_timeout: int = Field(default=30_000, alias="startupTimeout", ge=1)
    shutdown_timeout: int = Field(default=5_000, alias="shutdownTimeout", ge=1)
    request_timeout: int = Field(default=60_000, alias="requestTimeout", ge=1)
    restart_on_crash: bool = Field(default=True, alias="restartOnCrash")
    max_restarts: int = Field(default=3, alias="maxRestarts", ge=0)
    diagnostics: bool = True


@dataclass(frozen=True)
class LspServerSpec:
    plugin_id: str
    name: str
    label: str
    command: str
    argv: tuple[str, ...]
    env: tuple[tuple[str, str], ...]
    workspace: Path
    languages: tuple[tuple[str, str], ...]
    config: LspServerConfig
    missing: bool = False


def _note(plugin: "Plugin", text: str) -> None:
    if text not in plugin.import_errors:
        plugin.import_errors.append(text)


def build_spec(
    plugin: "Plugin", plugin_dir: Path, name: str, raw: Mapping[str, object], *, workspace: Path,
) -> tuple[LspServerSpec | None, list[str]]:
    from ziro.plugins.vars import expand_plugin_vars

    try:
        cfg = LspServerConfig.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = ".".join(str(part) for part in first.get("loc", ())) or "config"
        return None, [f'LSP server "{name}" has an invalid config: {loc}: {first.get("msg", "invalid")}']
    from ziro.plugins.user_config import code_values

    user_config = code_values(plugin.id)  # D83: never raises; unset optional keys become ""

    def x(text: str) -> str:
        return expand_plugin_vars(text, plugin_root=plugin_dir, plugin_id=plugin.id,
                                  project_dir=workspace, user_config=user_config, allow_sensitive=True)

    env = {k: x(v) for k, v in cfg.env.items()}
    env["CLAUDE_PLUGIN_ROOT"] = x("${CLAUDE_PLUGIN_ROOT}")
    env["CLAUDE_PLUGIN_DATA"] = x("${CLAUDE_PLUGIN_DATA}")
    folder = workspace
    if cfg.workspace_folder:
        wf = Path(x(cfg.workspace_folder))
        folder = wf if wf.is_absolute() else workspace / wf
        if not folder.is_dir():
            return None, [f'LSP server "{name}" workspaceFolder not found: {folder.as_posix()}']
    command = x(cfg.command)
    exe = shutil.which(command, path=env.get("PATH", os.environ.get("PATH")))
    spec = LspServerSpec(
        plugin_id=plugin.id, name=name, label=f"{plugin.id.rsplit('/', 1)[-1]}:{name}",
        command=command, argv=(exe, *(x(a) for a in cfg.args)) if exe else (),
        env=tuple(sorted(env.items())), workspace=folder.resolve(),
        languages=tuple((ext.lower(), lang) for ext, lang in cfg.extension_to_language.items()) if exe else (),
        config=cfg, missing=exe is None,
    )
    return spec, ([] if exe else [f'Executable not found in $PATH: "{command}"'])


def plugin_lsp_servers(
    *, headless: bool, active_ids: set[str] | None, workspace: Path,
) -> list[LspServerSpec]:
    """Specs for the trusted, active plugins' LSP servers, with D57 extension
    ownership applied (first registered wins) and notes on the plugins."""
    from ziro.plugins import discovery

    discovery.get_registry()
    owned: set[str] = set()
    out: list[LspServerSpec] = []
    for plugin, base, name, raw in discovery.enabled_plugin_lsp_servers(
            headless=headless, active_ids=active_ids):
        spec, notes = build_spec(plugin, base, name, raw, workspace=workspace)
        for text in notes:
            _note(plugin, text)
        if spec is None:
            continue
        kept: list[tuple[str, str]] = []
        for ext, lang in spec.languages:
            if ext in owned:
                _note(plugin, f'LSP server "{name}" is not used for {ext} files')
            else:
                owned.add(ext)
                kept.append((ext, lang))
        out.append(dataclasses.replace(spec, languages=tuple(kept)))
    return out
```

- [x] **Step 4: Run** `uv run pytest tests/test_lsp_config.py tests/test_plugins_discovery.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(lsp): plugin LSP server specs behind the trust gate, extension ownership notes` (trailer).

### Task 5: `LspServer` lifecycle

**Files:**
- Create: `packages/ziro-core/src/ziro/lsp/server.py`
- Test: `tests/test_lsp_server.py`

**Interfaces:**
- Consumes: Tasks 1, 2, 4; `ziro.lsp.proc.kill_server(proc)`.
- Produces (`ziro.lsp.server`): `ServerState = Literal["idle", "starting", "running", "crashed", "failed", "missing", "stopped"]`; `initialize_params(spec: LspServerSpec) -> object`; `class LspServer(spec, on_change=<no-op>)` with attributes `spec`, `state`, `restarts`, `last_error`, `pid`, `stderr_tail: deque[str]` (20 lines), property `publish_seq: int`, and coroutines `ensure_started() -> bool`, `sync_document(path: Path, *, force_change: bool) -> int | None` (document version, `None` when the file is unreadable), `save(path)`, `wait_diagnostics(key: str, after_seq: int, timeout_s: float) -> tuple[types.Diagnostic, ...] | None`, `request(method: str, params: object) -> object` (bounded by `requestTimeout`; raises `LspClosedError` when not running), `stop()`. A `missing` server starts with `last_error = 'Executable not found in $PATH: "<command>"'`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_lsp_server.py
import asyncio
import contextlib
import time

import psutil

from tests.lsp_support import _lsp_isolated_home, fake_spec, read_log, until  # noqa: F401
from ziro.lsp.jsonrpc import HEADER_CAP, LspClosedError
from ziro.lsp.server import LspServer
from ziro.lsp.uris import path_key, path_to_uri


def _spawns(tmp_path) -> int:
    return sum(1 for m in read_log(tmp_path) if m.get("event") == "spawn")


async def test_start_initializes_and_sends_settings(tmp_path):
    srv = LspServer(fake_spec(tmp_path, settings={"fake": {"level": 2}}, initializationOptions={"opt": True}))
    assert await srv.ensure_started() and srv.state == "running" and srv.pid
    await asyncio.sleep(0.3)  # the server's workspace/configuration round trip
    log = read_log(tmp_path)
    init = next(m for m in log if m.get("method") == "initialize")
    assert init["params"]["initializationOptions"] == {"opt": True}
    assert init["params"]["rootUri"] == path_to_uri(tmp_path)
    assert init["params"]["capabilities"]["general"]["positionEncodings"] == ["utf-16"]
    assert any(m.get("method") == "initialized" for m in log)
    change = next(m for m in log if m.get("method") == "workspace/didChangeConfiguration")
    assert change["params"] == {"settings": {"fake": {"level": 2}}}
    assert next(m for m in log if m.get("id") == "srv-1")["result"] == [{"level": 2}]
    await srv.stop()
    assert srv.state == "stopped" and srv.pid is None


async def test_no_settings_means_no_did_change_configuration(tmp_path):
    srv = LspServer(fake_spec(tmp_path))
    assert await srv.ensure_started()
    await asyncio.sleep(0.2)
    assert not any(m.get("method") == "workspace/didChangeConfiguration" for m in read_log(tmp_path))
    await srv.stop()


async def test_sync_save_and_fresh_diagnostics(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("ok\nx = FAKE_ERROR\n", encoding="utf-8")
    srv = LspServer(fake_spec(tmp_path))
    assert await srv.ensure_started()
    after = srv.publish_seq
    assert await srv.sync_document(f, force_change=True) == 1
    await srv.save(f)
    diags = await srv.wait_diagnostics(path_key(f), after, 2.0)
    assert [(int(d.severity), d.range.start.line, d.message) for d in diags] == [(1, 1, "fake_error found")]
    f.write_text("clean\n", encoding="utf-8")
    after = srv.publish_seq
    assert await srv.sync_document(f, force_change=True) == 2
    await srv.save(f)
    assert await srv.wait_diagnostics(path_key(f), after, 2.0) == ()
    did = [m["method"] for m in read_log(tmp_path) if str(m.get("method", "")).startswith("textDocument/did")]
    assert did == ["textDocument/didOpen", "textDocument/didSave", "textDocument/didChange", "textDocument/didSave"]
    await srv.stop()


async def test_wait_times_out_without_publish(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("FAKE_ERROR\n", encoding="utf-8")
    srv = LspServer(fake_spec(tmp_path, mode="no_diagnostics"))
    assert await srv.ensure_started()
    after = srv.publish_seq
    await srv.sync_document(f, force_change=True)
    await srv.save(f)
    t0 = time.monotonic()
    assert await srv.wait_diagnostics(path_key(f), after, 0.3) is None
    assert time.monotonic() - t0 < 1.5
    await srv.stop()


async def test_startup_timeout_is_a_crash(tmp_path):
    srv = LspServer(fake_spec(tmp_path, mode="slow_initialize", startupTimeout=300, maxRestarts=0))
    assert not await srv.ensure_started()
    assert srv.state == "failed" and "300 ms" in srv.last_error and srv.pid is None


async def test_crash_restarts_lazily_until_max(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("x\n", encoding="utf-8")
    srv = LspServer(fake_spec(tmp_path, mode="crash_on_open", maxRestarts=1))
    assert await srv.ensure_started()
    with contextlib.suppress(LspClosedError):
        await srv.sync_document(f, force_change=True)
    await until(lambda: srv.state != "running")
    assert srv.state == "crashed" and srv.restarts == 0
    assert await srv.ensure_started() and srv.restarts == 1
    with contextlib.suppress(LspClosedError):
        await srv.sync_document(f, force_change=True)
    await until(lambda: srv.state != "running")
    assert srv.state == "failed"
    assert not await srv.ensure_started()
    assert _spawns(tmp_path) == 2


async def test_restart_on_crash_false_fails_at_first_crash(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("x\n", encoding="utf-8")
    srv = LspServer(fake_spec(tmp_path, mode="crash_on_open", restartOnCrash=False))
    assert await srv.ensure_started()
    with contextlib.suppress(LspClosedError):
        await srv.sync_document(f, force_change=True)
    await until(lambda: srv.state != "running")
    assert srv.state == "failed" and srv.restarts == 0


async def test_garbage_stdout_disconnects_as_crash(tmp_path):
    srv = LspServer(fake_spec(tmp_path, mode="garbage_after_init", maxRestarts=0))
    await srv.ensure_started()  # may win or lose the race with the garbage
    await until(lambda: srv.state in ("crashed", "failed"))
    assert srv.last_error == "non-protocol output on stdout" and srv.pid is None


async def test_huge_header_disconnects(tmp_path):
    srv = LspServer(fake_spec(tmp_path, mode="huge_header", maxRestarts=0))
    await srv.ensure_started()
    await until(lambda: srv.state in ("crashed", "failed"))
    assert srv.last_error == "message header exceeds 64 KiB"


async def test_stop_kills_a_server_that_ignores_shutdown(tmp_path):
    srv = LspServer(fake_spec(tmp_path, mode="ignore_shutdown", shutdownTimeout=200))
    assert await srv.ensure_started()
    pid = srv.pid
    t0 = time.monotonic()
    await srv.stop()
    assert time.monotonic() - t0 < 3.0
    assert not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE


async def test_spawn_never_inherits_stdio(tmp_path, monkeypatch):
    seen: dict = {}
    real = asyncio.create_subprocess_exec

    async def spy(*argv, **kw):
        seen.update(kw)
        return await real(*argv, **kw)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    srv = LspServer(fake_spec(tmp_path))
    assert await srv.ensure_started()
    await srv.stop()
    pipe = asyncio.subprocess.PIPE
    assert (seen["stdin"], seen["stdout"], seen["stderr"]) == (pipe, pipe, pipe)
    assert seen["limit"] == HEADER_CAP and seen["cwd"] == str(tmp_path.resolve())
```

- [x] **Step 2: Run** `uv run pytest tests/test_lsp_server.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.lsp.server'`.
- [x] **Step 3: Implement** `ziro/lsp/server.py`:

```python
"""One plugin LSP server: process, connection, document sync, diagnostics store
and the crash/restart state machine (spec 8b, D57). Lives on the LspManager loop
thread; logs through loguru only, never stdout or stderr."""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from collections import deque
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from loguru import logger
from lsprotocol import types
from lsprotocol.converters import get_converter

from ziro.lsp.config import LspServerSpec, spawn_env
from ziro.lsp.jsonrpc import (
    HEADER_CAP,
    JsonRpcConnection,
    LspClosedError,
    LspMethodNotFound,
    LspProtocolError,
    LspResponseError,
)
from ziro.lsp.uris import path_key, path_to_uri, uri_key
from ziro.lsp.proc import kill_server

ServerState = Literal["idle", "starting", "running", "crashed", "failed", "missing", "stopped"]
_CONVERTER = get_converter()
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000
_NULL_REQUESTS = frozenset({
    types.CLIENT_REGISTER_CAPABILITY, types.CLIENT_UNREGISTER_CAPABILITY,
    types.WINDOW_WORK_DONE_PROGRESS_CREATE, types.WINDOW_SHOW_MESSAGE_REQUEST,
})


@dataclass
class _Doc:
    version: int
    text: str


def _client_version() -> str:
    try:
        from ziro._version import __version__

        return __version__
    except ImportError:
        return "0"


def initialize_params(spec: LspServerSpec) -> object:
    ws = path_to_uri(spec.workspace)
    params = types.InitializeParams(
        process_id=os.getpid(),
        client_info=types.ClientInfo(name="ziro", version=_client_version()),
        root_uri=ws,
        root_path=str(spec.workspace),
        workspace_folders=[types.WorkspaceFolder(uri=ws, name=spec.workspace.name or str(spec.workspace))],
        initialization_options=spec.config.initialization_options,
        capabilities=types.ClientCapabilities(
            general=types.GeneralClientCapabilities(position_encodings=[types.PositionEncodingKind.Utf16]),
            text_document=types.TextDocumentClientCapabilities(
                synchronization=types.TextDocumentSyncClientCapabilities(did_save=True),
                publish_diagnostics=types.PublishDiagnosticsClientCapabilities(version_support=True),
                definition=types.DefinitionClientCapabilities(link_support=True),
                references=types.ReferenceClientCapabilities(),
                hover=types.HoverClientCapabilities(
                    content_format=[types.MarkupKind.Markdown, types.MarkupKind.PlainText]),
                document_symbol=types.DocumentSymbolClientCapabilities(
                    hierarchical_document_symbol_support=True),
                implementation=types.ImplementationClientCapabilities(link_support=True),
                call_hierarchy=types.CallHierarchyClientCapabilities(),
            ),
            workspace=types.WorkspaceClientCapabilities(
                configuration=True, workspace_folders=True,
                symbol=types.WorkspaceSymbolClientCapabilities(),
                did_change_configuration=types.DidChangeConfigurationClientCapabilities(),
            ),
        ),
    )
    return _CONVERTER.unstructure(params)


def _section(settings: object, section: object) -> object:
    if not isinstance(section, str) or not section:
        return settings
    node = settings
    for part in section.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


async def _spawn(argv: tuple[str, ...], cwd: Path, env: dict[str, str]) -> asyncio.subprocess.Process:
    pipe = asyncio.subprocess.PIPE  # never inherit stdio: an inherited stderr draws over the TUI
    if sys.platform == "win32":
        return await asyncio.create_subprocess_exec(
            *argv, stdin=pipe, stdout=pipe, stderr=pipe, cwd=str(cwd), env=env, limit=HEADER_CAP,
            creationflags=_CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW)
    return await asyncio.create_subprocess_exec(
        *argv, stdin=pipe, stdout=pipe, stderr=pipe, cwd=str(cwd), env=env, limit=HEADER_CAP,
        start_new_session=True)


class LspServer:
    def __init__(self, spec: LspServerSpec, on_change: Callable[[], None] = lambda: None) -> None:
        self.spec = spec
        self.state: ServerState = "missing" if spec.missing else "idle"
        self.restarts = 0
        self.last_error = f'Executable not found in $PATH: "{spec.command}"' if spec.missing else ""
        self.pid: int | None = None
        self.stderr_tail: deque[str] = deque(maxlen=20)
        self._on_change = on_change
        self._proc: asyncio.subprocess.Process | None = None
        self._conn: JsonRpcConnection | None = None
        self._docs: dict[str, _Doc] = {}
        self._diags: dict[str, tuple[int, tuple[types.Diagnostic, ...]]] = {}
        self._seq = 0
        self._waiters: dict[str, list[asyncio.Future[None]]] = {}
        self._start_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[None]] = set()
        self._stopping = False

    @property
    def publish_seq(self) -> int:
        return self._seq

    async def ensure_started(self) -> bool:
        async with self._start_lock:
            if self.state == "running":
                return True
            if self.state == "crashed":
                self.restarts += 1
            elif self.state != "idle":
                return False
            return await self._start()

    async def _start(self) -> bool:
        cfg = self.spec.config
        self._set("starting")
        self._docs.clear()
        self._diags.clear()
        try:
            proc = await _spawn(self.spec.argv, self.spec.workspace, spawn_env(self.spec))
        except OSError as exc:
            self._crash(f"could not start: {exc}")
            return False
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        self._proc, self.pid = proc, proc.pid
        conn = JsonRpcConnection(proc.stdout, proc.stdin, on_request=self._on_request,
                                 on_notification=self._on_notification, name=self.spec.label)
        self._conn = conn
        conn.start()
        self._spawn_task(self._drain_stderr(proc.stderr))
        self._spawn_task(self._watch(conn))
        try:
            await conn.request(types.INITIALIZE, initialize_params(self.spec),
                               timeout_s=cfg.startup_timeout / 1000)
            await conn.notify(types.INITIALIZED, {})
            if cfg.settings is not None:
                await conn.notify(types.WORKSPACE_DID_CHANGE_CONFIGURATION, {"settings": cfg.settings})
        except asyncio.TimeoutError:
            reason = f"no initialize answer within {cfg.startup_timeout} ms"
        except (LspClosedError, LspResponseError, LspProtocolError, OSError) as exc:
            reason = str(exc) or type(exc).__name__
        else:
            if not conn.closed.is_set():  # no await between this check and "running"
                self._set("running")
                return True
            reason = conn.closed_reason or "server exited"
        await self._kill()
        self._crash(reason)
        return False

    def _spawn_task(self, coro: Coroutine[object, object, None]) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _drain_stderr(self, stream: asyncio.StreamReader) -> None:
        while chunk := await stream.read(4096):
            for line in chunk.decode("utf-8", "replace").splitlines():
                self.stderr_tail.append(line[:300])

    async def _watch(self, conn: JsonRpcConnection) -> None:
        await conn.closed.wait()
        if self._stopping or self._conn is not conn or self.state != "running":
            return  # a stop, a superseded connection, or _start handles it
        await self._kill()
        self._crash(conn.closed_reason or "server exited")

    def _crash(self, reason: str) -> None:
        cfg = self.spec.config
        self.last_error = reason
        self.pid = None
        restartable = cfg.restart_on_crash and self.restarts < cfg.max_restarts
        self._set("crashed" if restartable else "failed")
        self._wake(None)
        logger.warning("LSP server '{}' stopped: {}", self.spec.label, reason)

    def _set(self, state: ServerState) -> None:
        self.state = state
        self._on_change()

    async def _kill(self) -> None:
        proc, conn = self._proc, self._conn
        self._proc = None
        if conn is not None:
            await conn.aclose()
        if proc is not None:
            await kill_server(proc)  # whole process group, also after the leader exited; reaps; idempotent

    def _wake(self, key: str | None) -> None:
        for k in list(self._waiters) if key is None else [key]:
            for fut in self._waiters.pop(k, []):
                if not fut.done():
                    fut.set_result(None)

    def _on_notification(self, method: str, params: object) -> None:
        if method != types.TEXT_DOCUMENT_PUBLISH_DIAGNOSTICS:
            logger.debug("LSP '{}' {}", self.spec.label, method)
            return
        try:
            pub = _CONVERTER.structure(params, types.PublishDiagnosticsParams)
        except Exception as exc:  # noqa: BLE001
            logger.debug("LSP '{}' malformed diagnostics: {}", self.spec.label, exc)
            return
        key = uri_key(pub.uri)
        if key is None:
            return
        self._seq += 1
        self._diags[key] = (self._seq, tuple(pub.diagnostics))
        self._wake(key)

    async def _on_request(self, method: str, params: object) -> object:
        if method == types.WORKSPACE_CONFIGURATION:
            items = params.get("items") if isinstance(params, dict) else None
            return [_section(self.spec.config.settings, it.get("section") if isinstance(it, dict) else None)
                    for it in (items if isinstance(items, list) else [])]
        if method == types.WORKSPACE_WORKSPACE_FOLDERS:
            return [{"uri": path_to_uri(self.spec.workspace), "name": self.spec.workspace.name}]
        if method in _NULL_REQUESTS:
            return None
        raise LspMethodNotFound(method)

    def _live(self) -> JsonRpcConnection:
        if self.state != "running" or self._conn is None or self._conn.closed.is_set():
            raise LspClosedError(self.last_error or self.state)
        return self._conn

    async def sync_document(self, path: Path, *, force_change: bool) -> int | None:
        conn = self._live()
        try:
            text = path.read_bytes().decode("utf-8", "replace")
        except OSError:
            return None
        key, uri = path_key(path), path_to_uri(path)
        doc = self._docs.get(key)
        if doc is None:
            lang = dict(self.spec.languages).get(path.suffix.lower(), "plaintext")
            await conn.notify(types.TEXT_DOCUMENT_DID_OPEN, _CONVERTER.unstructure(types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(uri=uri, language_id=lang, version=1, text=text))))
            self._docs[key] = _Doc(1, text)
        elif force_change or doc.text != text:
            doc.version += 1
            doc.text = text
            await conn.notify(types.TEXT_DOCUMENT_DID_CHANGE, {
                "textDocument": {"uri": uri, "version": doc.version}, "contentChanges": [{"text": text}]})
        return self._docs[key].version

    async def save(self, path: Path) -> None:
        await self._live().notify(types.TEXT_DOCUMENT_DID_SAVE, {"textDocument": {"uri": path_to_uri(path)}})

    async def wait_diagnostics(
        self, key: str, after_seq: int, timeout_s: float,
    ) -> tuple[types.Diagnostic, ...] | None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while True:
            entry = self._diags.get(key)
            if entry is not None and entry[0] > after_seq:
                return entry[1]
            remaining = deadline - loop.time()
            if self.state != "running" or remaining <= 0:
                return None
            fut: asyncio.Future[None] = loop.create_future()
            self._waiters.setdefault(key, []).append(fut)
            try:
                await asyncio.wait_for(fut, remaining)
            except asyncio.TimeoutError:
                return None

    async def request(self, method: str, params: object) -> object:
        return await self._live().request(method, params, timeout_s=self.spec.config.request_timeout / 1000)

    async def stop(self) -> None:
        self._stopping = True
        conn, proc = self._conn, self._proc
        wait_s = self.spec.config.shutdown_timeout / 1000
        if conn is not None and proc is not None and self.state == "running" and not conn.closed.is_set():
            with contextlib.suppress(Exception):
                await conn.request(types.SHUTDOWN, None, timeout_s=wait_s)
            with contextlib.suppress(Exception):
                await conn.notify(types.EXIT)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(proc.wait(), wait_s)
        await self._kill()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self.pid = None
        self._wake(None)
        if self.state != "missing":
            self._set("stopped")
```

  If mypy rejects `initialization_options=spec.config.initialization_options` (pydantic `JsonValue` versus lsprotocol `LSPAny`), wrap the argument in `cast("types.LSPAny", ...)`; no other change.
- [x] **Step 4: Run** the same command. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(lsp): server lifecycle, document sync, diagnostics store and restart policy` (trailer).

### Task 6: `LspManager` loop thread, diagnostics block, shutdown

**Files:**
- Create: `packages/ziro-core/src/ziro/lsp/manager.py`, `packages/ziro-core/src/ziro/lsp/format.py`
- Modify: `packages/ziro-core/src/ziro/lsp/__init__.py` (export `LspManager`)
- Test: `tests/test_lsp_manager.py`, `tests/test_lsp_format.py`

**Interfaces:**
- Consumes: Tasks 1, 2, 4, 5; `ziro.fs.models.FsConfig`; `ziro.fs.tools.resolve_project_path`; `ziro.fs.scratch.is_scratch_uri`.
- Produces:
  - `ziro.lsp.format`: constants `MAX_DIAGNOSTICS = 20`, `MAX_DIAGNOSTICS_CHARS = 4000`, `MAX_LOCATIONS = 100`, `MAX_SYMBOLS = 200`, `MAX_CALLS = 50`, `MAX_HOVER_CHARS = 4000`; `display_path(path, workspace) -> str`; `format_diagnostics(diags, *, path, workspace) -> str`; `capped(rows, cap) -> str`; `format_locations(result, workspace, empty) -> str`; `format_hover(result) -> str`; `format_document_symbols(result) -> str`; `workspace_symbol_rows(result, workspace) -> list[str]`; `format_call_hierarchy(item, incoming, outgoing, workspace) -> str`.
  - `ziro.lsp.manager`: `DIAGNOSTICS_WAIT_S = 2.0`; `class LspUnavailable(Exception)`; `@dataclass(frozen=True) class LspServerStatus(label, plugin_id, name, state, restarts, max_restarts, extensions: tuple[str, ...], command, pid: int | None, last_error, stderr_tail: tuple[str, ...])`; `class LspManager(*, workspace: Path, fs_cfg: FsConfig | None = None)` with `workspace` (property), `configure(specs)`, `status() -> tuple[LspServerStatus, ...]`, `has_servers() -> bool`, `resolve(path: str) -> tuple[Path | None, str]`, `async ensure_for(path) -> bool`, `prewarm(path) -> None`, `async diagnostics_after_edit(path) -> str`, `async query(path, method, params) -> object` (raises `LspUnavailable`), `async query_workspace(method, params) -> list[tuple[str, object]]` (each item `(server name, raw result or LspUnavailable)`), `shutdown()`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_lsp_format.py
from lsprotocol import types as t

from ziro.lsp.format import format_diagnostics

E, W, I, H = (t.DiagnosticSeverity.Error, t.DiagnosticSeverity.Warning,
              t.DiagnosticSeverity.Information, t.DiagnosticSeverity.Hint)


def _d(line, sev, msg="m", source="src", code=None):
    rng = t.Range(start=t.Position(line=line, character=0), end=t.Position(line=line, character=1))
    return t.Diagnostic(range=rng, message=msg, severity=sev, source=source, code=code)


def test_errors_first_infos_dropped_and_missing_severity_is_error(tmp_path):
    out = format_diagnostics([_d(5, W), _d(9, None), _d(1, I), _d(3, H), _d(2, E)],
                             path=tmp_path / "pkg" / "m.py", workspace=tmp_path)
    assert out.splitlines() == ["LSP diagnostics:", "error pkg/m.py:3:1 m [src]",
                                "error pkg/m.py:10:1 m [src]", "warning pkg/m.py:6:1 m [src]"]


def test_at_most_20_items(tmp_path):
    lines = format_diagnostics([_d(i, E) for i in range(30)], path=tmp_path / "m.py",
                               workspace=tmp_path).splitlines()
    assert len(lines) == 22 and lines[-1] == "(+10 more)"


def test_at_most_4000_chars(tmp_path):
    out = format_diagnostics([_d(i, E, msg="x" * 450) for i in range(15)], path=tmp_path / "m.py",
                             workspace=tmp_path)
    assert len(out) <= 4000 and out.endswith("more)")


def test_empty_when_only_info_or_hint(tmp_path):
    assert format_diagnostics([_d(0, I), _d(1, H)], path=tmp_path / "m.py", workspace=tmp_path) == ""


def test_message_flattened_and_code_shown(tmp_path):
    out = format_diagnostics([_d(0, E, msg="a\n   b", code="E1")], path=tmp_path / "m.py", workspace=tmp_path)
    assert out.splitlines()[1] == "error m.py:1:1 a b [src] (E1)"


def test_path_outside_workspace_is_absolute(tmp_path):
    other = tmp_path.parent / "elsewhere.py"
    out = format_diagnostics([_d(0, E)], path=other, workspace=tmp_path)
    assert other.resolve().as_posix() in out
```

```python
# tests/test_lsp_manager.py
import asyncio
import sys
import time

import psutil

from tests.lsp_support import _lsp_isolated_home, fake_spec, read_log, until  # noqa: F401
from ziro.lsp.manager import LspManager


def _manager(tmp_path, *specs) -> LspManager:
    m = LspManager(workspace=tmp_path)
    m.configure(list(specs))
    return m


async def test_diagnostics_after_edit_end_to_end_on_lsp_thread(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("x = FAKE_ERROR\ny = FAKE_WARNING\nz = FAKE_INFO\n", encoding="utf-8")
    m = _manager(tmp_path, fake_spec(tmp_path))
    try:
        out = await m.diagnostics_after_edit(f)
        assert out.splitlines() == ["LSP diagnostics:", "error a.py:1:5 fake_error found [fake] (F1)",
                                    "warning a.py:2:5 fake_warning found [fake] (F2)"]
        assert m._thread is not None and m._thread.name == "ziro-lsp"
        assert [s.state for s in m.status()] == ["running"]
    finally:
        m.shutdown()
    assert [s.state for s in m.status()] == ["stopped"]


def test_callable_from_two_loops(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("FAKE_ERROR\n", encoding="utf-8")
    m = _manager(tmp_path, fake_spec(tmp_path))
    try:
        assert "fake_error" in asyncio.run(m.diagnostics_after_edit(f))
        assert "fake_error" in asyncio.run(m.diagnostics_after_edit(f))
    finally:
        m.shutdown()


async def test_unowned_extension_and_disabled_diagnostics_return_empty(tmp_path):
    (tmp_path / "a.txt").write_text("FAKE_ERROR", encoding="utf-8")
    (tmp_path / "b.py").write_text("FAKE_ERROR", encoding="utf-8")
    m = _manager(tmp_path, fake_spec(tmp_path, diagnostics=False))
    try:
        assert await m.diagnostics_after_edit(tmp_path / "a.txt") == ""
        assert await m.diagnostics_after_edit(tmp_path / "b.py") == ""
    finally:
        m.shutdown()


async def test_no_publish_within_window_appends_nothing(tmp_path, monkeypatch):
    import ziro.lsp.manager as mgr_mod

    assert mgr_mod.DIAGNOSTICS_WAIT_S == 2.0
    monkeypatch.setattr(mgr_mod, "DIAGNOSTICS_WAIT_S", 0.3)
    f = tmp_path / "a.py"
    f.write_text("FAKE_ERROR\n", encoding="utf-8")
    m = _manager(tmp_path, fake_spec(tmp_path, mode="no_diagnostics"))
    try:
        await m.ensure_for(f)
        t0 = time.monotonic()
        assert await m.diagnostics_after_edit(f) == ""
        assert time.monotonic() - t0 < 2.0
    finally:
        m.shutdown()


def test_no_servers_starts_no_thread(tmp_path):
    m = LspManager(workspace=tmp_path)
    m.configure([])
    assert m._thread is None and not m.has_servers() and m.status() == ()
    assert asyncio.run(m.diagnostics_after_edit(tmp_path / "a.py")) == ""
    m.shutdown()


async def test_configure_reconciles(tmp_path):
    spec = fake_spec(tmp_path)
    m = _manager(tmp_path, spec)
    try:
        assert await m.ensure_for(tmp_path / "x.py")
        pid = m.status()[0].pid
        m.configure([spec])  # identical spec keeps the running process
        assert m.status()[0].pid == pid and m.status()[0].state == "running"
        m.configure([])
        assert m.status() == () and not m.has_servers()
        await until(lambda: not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE)
    finally:
        m.shutdown()


async def test_restart_policy_through_manager(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("x\n", encoding="utf-8")
    m = _manager(tmp_path, fake_spec(tmp_path, mode="crash_on_open", maxRestarts=1))
    try:
        for _ in range(3):
            assert await m.diagnostics_after_edit(f) == ""
            await until(lambda: m.status()[0].state in ("crashed", "failed"))
        st = m.status()[0]
        assert (st.state, st.restarts) == ("failed", 1)
        assert sum(1 for e in read_log(tmp_path) if e.get("event") == "spawn") == 2
    finally:
        m.shutdown()


async def test_shutdown_is_bounded_and_idempotent(tmp_path):
    m = _manager(tmp_path, fake_spec(tmp_path, mode="ignore_shutdown", shutdownTimeout=200))
    assert await m.ensure_for(tmp_path / "a.py")
    pid = m.status()[0].pid
    t0 = time.monotonic()
    m.shutdown()
    m.shutdown()
    assert time.monotonic() - t0 < 4.0
    assert not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    assert m._thread is not None and not m._thread.is_alive()
    assert await m.diagnostics_after_edit(tmp_path / "a.py") == ""
    assert not await m.ensure_for(tmp_path / "a.py")


async def test_nothing_reaches_stdout_or_stderr(tmp_path, capfd):
    from loguru import logger

    logger.remove()
    sink: list = []
    hid = logger.add(sink.append, level="DEBUG")
    try:
        f = tmp_path / "a.py"
        f.write_text("FAKE_ERROR\n", encoding="utf-8")
        m = _manager(tmp_path, fake_spec(tmp_path))
        out = await m.diagnostics_after_edit(f)
        m.shutdown()
    finally:
        logger.remove(hid)
        logger.add(sys.stderr)
    assert "LSP diagnostics:" in out
    captured = capfd.readouterr()
    assert captured.out == "" and captured.err == ""
```

- [x] **Step 2: Run** `uv run pytest tests/test_lsp_format.py tests/test_lsp_manager.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.lsp.format'` (and `ziro.lsp.manager`).
- [x] **Step 3: Implement.**
  - `ziro/lsp/format.py`:

```python
"""Compact text for LSP results (D57): the diagnostics block and tool outputs."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from lsprotocol import types

from ziro.lsp.uris import uri_to_path

MAX_DIAGNOSTICS = 20
MAX_DIAGNOSTICS_CHARS = 4000
MAX_LOCATIONS = 100
MAX_SYMBOLS = 200
MAX_CALLS = 50
MAX_HOVER_CHARS = 4000
_HEADER = "LSP diagnostics:"
_TRAILER_ROOM = 16  # keeps "(+NN more)" inside MAX_DIAGNOSTICS_CHARS


def display_path(path: Path, workspace: Path) -> str:
    try:
        return path.resolve().relative_to(workspace.resolve()).as_posix()
    except (ValueError, OSError):
        return path.resolve().as_posix()


def _severity(d: types.Diagnostic) -> int:
    return int(d.severity) if d.severity is not None else int(types.DiagnosticSeverity.Error)


def _diag_line(d: types.Diagnostic, rel: str) -> str:
    sev = "warning" if _severity(d) == types.DiagnosticSeverity.Warning else "error"
    out = f"{sev} {rel}:{d.range.start.line + 1}:{d.range.start.character + 1} {' '.join(d.message.split())[:500]}"
    if d.source:
        out += f" [{d.source}]"
    if d.code is not None and str(d.code) != "":
        out += f" ({d.code})"
    return out


def format_diagnostics(diags: Sequence[types.Diagnostic], *, path: Path, workspace: Path) -> str:
    keep = sorted((d for d in diags if _severity(d) <= types.DiagnosticSeverity.Warning),
                  key=lambda d: (_severity(d), d.range.start.line, d.range.start.character))
    if not keep:
        return ""
    rel = display_path(path, workspace)
    lines, size = [_HEADER], len(_HEADER)
    for d in keep[:MAX_DIAGNOSTICS]:
        line = _diag_line(d, rel)
        if size + 1 + len(line) > MAX_DIAGNOSTICS_CHARS - _TRAILER_ROOM:
            break
        lines.append(line)
        size += 1 + len(line)
    hidden = len(keep) - (len(lines) - 1)
    if hidden:
        lines.append(f"(+{hidden} more)")
    return "\n".join(lines)


def capped(rows: list[str], cap: int) -> str:
    if len(rows) > cap:
        rows = rows[:cap] + [f"(+{len(rows) - cap} more)"]
    return "\n".join(rows)


class _Lines:
    """Source-line lookup for result rows: one read per file per result."""

    def __init__(self) -> None:
        self._cache: dict[Path, list[str] | None] = {}

    def get(self, path: Path, line: int) -> str:
        if path not in self._cache:
            try:
                self._cache[path] = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                self._cache[path] = None
        rows = self._cache[path]
        return rows[line].strip()[:160] if rows is not None and 0 <= line < len(rows) else ""


def _where(uri: str, pos: types.Position | None, workspace: Path) -> tuple[str, Path | None]:
    path = uri_to_path(uri)
    shown = display_path(path, workspace) if path is not None else uri
    return (shown if pos is None else f"{shown}:{pos.line + 1}:{pos.character + 1}"), path


def _kind(kind: object) -> str:
    try:
        return types.SymbolKind(kind).name
    except ValueError:
        return "Symbol"


def format_locations(result: object, workspace: Path, empty: str) -> str:
    items = result if isinstance(result, (list, tuple)) else ([] if result is None else [result])
    rows: list[str] = []
    lines = _Lines()
    for it in items:
        if isinstance(it, types.Location):
            uri, rng = it.uri, it.range
        elif isinstance(it, types.LocationLink):
            uri, rng = it.target_uri, it.target_selection_range
        else:
            continue
        where, path = _where(uri, rng.start, workspace)
        src = lines.get(path, rng.start.line) if path is not None else ""
        rows.append(f"{where}  {src}" if src else where)
    return capped(rows, MAX_LOCATIONS) or empty


def _hover_text(contents: object) -> str:
    if isinstance(contents, types.MarkupContent):
        return contents.value
    if isinstance(contents, str):
        return contents
    if isinstance(contents, types.MarkedStringWithLanguage):
        return f"```{contents.language}\n{contents.value}\n```"
    if isinstance(contents, (list, tuple)):
        return "\n\n".join(_hover_text(c) for c in contents)
    return ""


def format_hover(result: object) -> str:
    text = _hover_text(result.contents).strip() if isinstance(result, types.Hover) else ""
    return text[:MAX_HOVER_CHARS] or "No hover information."


def format_document_symbols(result: object) -> str:
    rows: list[str] = []

    def walk(sym: types.DocumentSymbol, depth: int) -> None:
        rows.append(f"{'  ' * depth}{_kind(sym.kind)} {sym.name}  L{sym.range.start.line + 1}")
        for child in sym.children or ():
            walk(child, depth + 1)

    for it in result if isinstance(result, (list, tuple)) else ():
        if isinstance(it, types.DocumentSymbol):
            walk(it, 0)
        elif isinstance(it, types.SymbolInformation):
            rows.append(f"{_kind(it.kind)} {it.name}  L{it.location.range.start.line + 1}")
    return capped(rows, MAX_SYMBOLS) or "No symbols found."


def workspace_symbol_rows(result: object, workspace: Path) -> list[str]:
    rows: list[str] = []
    for it in result if isinstance(result, (list, tuple)) else ():
        if not isinstance(it, (types.SymbolInformation, types.WorkspaceSymbol)):
            continue
        loc = it.location
        pos = loc.range.start if isinstance(loc, types.Location) else None
        where, _ = _where(loc.uri, pos, workspace)
        rows.append(f"{_kind(it.kind)} {it.name}  {where}")
    return rows


def _call_row(arrow: str, item: types.CallHierarchyItem, workspace: Path) -> str:
    where, _ = _where(item.uri, item.selection_range.start, workspace)
    return f"  {arrow} {_kind(item.kind)} {item.name}  {where}"


def format_call_hierarchy(
    item: types.CallHierarchyItem, incoming: object, outgoing: object, workspace: Path,
) -> str:
    where, _ = _where(item.uri, item.selection_range.start, workspace)
    ins = [_call_row("<-", c.from_, workspace) for c in (incoming if isinstance(incoming, (list, tuple)) else ())
           if isinstance(c, types.CallHierarchyIncomingCall)]
    outs = [_call_row("->", c.to, workspace) for c in (outgoing if isinstance(outgoing, (list, tuple)) else ())
            if isinstance(c, types.CallHierarchyOutgoingCall)]
    return "\n".join([f"Call hierarchy for {_kind(item.kind)} {item.name} ({where})",
                      "Incoming:", capped(ins, MAX_CALLS) or "  (none)",
                      "Outgoing:", capped(outs, MAX_CALLS) or "  (none)"])
```

  - `ziro/lsp/manager.py`:

```python
"""LspManager: a session's plugin LSP servers on one dedicated loop thread
(spec 8b, D57; section 14 names ensure_for, diagnostics_after_edit, shutdown).
Coroutine methods are awaitable from any loop; configure/status/shutdown are sync."""

from __future__ import annotations

import asyncio
import atexit
import concurrent.futures
import contextlib
import threading
from collections.abc import Coroutine, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

from loguru import logger

from ziro.fs.models import FsConfig
from ziro.lsp.config import LspServerSpec
from ziro.lsp.format import format_diagnostics
from ziro.lsp.jsonrpc import LspClosedError, LspResponseError
from ziro.lsp.server import LspServer
from ziro.lsp.uris import path_key

T = TypeVar("T")
DIAGNOSTICS_WAIT_S = 2.0
_CONFIGURE_TIMEOUT_S = 10.0


class LspUnavailable(Exception):
    """No server can answer; ``str(exc)`` is the tool's error text (no brackets)."""


@dataclass(frozen=True)
class LspServerStatus:
    label: str
    plugin_id: str
    name: str
    state: str
    restarts: int
    max_restarts: int
    extensions: tuple[str, ...]
    command: str
    pid: int | None
    last_error: str
    stderr_tail: tuple[str, ...]


def _run_loop(loop: asyncio.AbstractEventLoop) -> None:
    asyncio.set_event_loop(loop)
    loop.run_forever()


class LspManager:
    def __init__(self, *, workspace: Path, fs_cfg: FsConfig | None = None) -> None:
        self._workspace = workspace
        self._fs_cfg = fs_cfg or FsConfig()
        self._servers: dict[str, LspServer] = {}  # label -> server, spec order (LSP loop only)
        self._owner: dict[str, str] = {}  # ".py" -> label; replaced wholesale, read cross-thread
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._status: tuple[LspServerStatus, ...] = ()
        self._tasks: set[asyncio.Task[None]] = set()
        self._closed = False

    @property
    def workspace(self) -> Path:
        return self._workspace

    # ---- loop thread plumbing ----
    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is None:
                loop = asyncio.new_event_loop()
                thread = threading.Thread(target=_run_loop, args=(loop,), name="ziro-lsp", daemon=True)
                self._loop, self._thread = loop, thread
                thread.start()
                atexit.register(self.shutdown)  # the REPL has no teardown seam
            return self._loop

    def _submit(self, coro: Coroutine[object, object, T]) -> concurrent.futures.Future[T]:
        return asyncio.run_coroutine_threadsafe(coro, self._ensure_loop())

    async def _call(self, coro: Coroutine[object, object, T]) -> T:
        return await asyncio.wrap_future(self._submit(coro))

    # ---- configuration and status ----
    def configure(self, specs: Sequence[LspServerSpec]) -> None:
        """Replace the server set. An unchanged spec keeps its running server; a
        removed or changed one stops in the background. Never call it from the
        ``ziro-lsp`` thread."""
        if self._closed:
            return
        if not specs and self._loop is None:
            self._owner = {}
            self._publish()
            return
        self._submit(self._configure(list(specs))).result(timeout=_CONFIGURE_TIMEOUT_S)

    async def _configure(self, specs: list[LspServerSpec]) -> None:
        new = {s.label: s for s in specs}
        for label, srv in list(self._servers.items()):
            if new.get(label) != srv.spec:
                del self._servers[label]
                task = asyncio.get_running_loop().create_task(srv.stop())
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
        self._servers = {label: self._servers.get(label) or LspServer(spec, on_change=self._publish)
                         for label, spec in new.items()}
        self._owner = {ext: s.label for s in specs if not s.missing for ext, _lang in s.languages}
        self._publish()

    def _publish(self) -> None:
        snap = tuple(LspServerStatus(
            label=s.spec.label, plugin_id=s.spec.plugin_id, name=s.spec.name, state=s.state,
            restarts=s.restarts, max_restarts=s.spec.config.max_restarts,
            extensions=tuple(e for e, _ in s.spec.languages), command=s.spec.command, pid=s.pid,
            last_error=s.last_error, stderr_tail=tuple(s.stderr_tail),
        ) for s in list(self._servers.values()))
        with self._lock:
            self._status = snap

    def status(self) -> tuple[LspServerStatus, ...]:
        with self._lock:
            return self._status

    def has_servers(self) -> bool:
        return bool(self._owner) and not self._closed

    def resolve(self, path: str) -> tuple[Path | None, str]:
        from ziro.fs.scratch import is_scratch_uri
        from ziro.fs.tools import resolve_project_path

        if is_scratch_uri(path):
            return None, "[refused: tmp:// files have no LSP server]"
        return resolve_project_path(path, self._fs_cfg)

    def _server_for(self, path: Path) -> LspServer | None:
        label = self._owner.get(path.suffix.lower())
        return self._servers.get(label) if label else None

    # ---- section 14 API ----
    async def ensure_for(self, path: Path) -> bool:
        if not self.has_servers():
            return False
        return await self._call(self._ensure(path))

    async def _ensure(self, path: Path) -> bool:
        srv = self._server_for(path)
        ok = srv is not None and await srv.ensure_started()
        self._publish()
        return ok

    def prewarm(self, path: Path) -> None:
        """Fire-and-forget start of the server that owns ``path`` (after a read)."""
        if self.has_servers() and path.suffix.lower() in self._owner:
            self._submit(self._ensure(path))

    async def diagnostics_after_edit(self, path: Path) -> str:
        if not self.has_servers():
            return ""
        try:
            return await self._call(self._diagnostics(path))
        except Exception as exc:  # noqa: BLE001 - an LSP failure never fails the edit
            logger.warning("LSP diagnostics for {} skipped: {}", path, exc)
            return ""

    async def _diagnostics(self, path: Path) -> str:
        srv = self._server_for(path)
        if srv is None or not srv.spec.config.diagnostics or not await srv.ensure_started():
            self._publish()
            return ""
        after = srv.publish_seq
        if await srv.sync_document(path, force_change=True) is None:
            return ""
        await srv.save(path)
        diags = await srv.wait_diagnostics(path_key(path), after, DIAGNOSTICS_WAIT_S)
        self._publish()
        return format_diagnostics(diags or (), path=path, workspace=self._workspace)

    # ---- tool queries ----
    async def query(self, path: Path, method: str, params: Mapping[str, object]) -> object:
        if self._closed:
            raise LspUnavailable("LSP servers are shut down")
        return await self._call(self._query(path, method, dict(params)))

    async def _query(self, path: Path, method: str, params: dict[str, object]) -> object:
        srv = self._server_for(path)
        if srv is None:
            raise LspUnavailable(f"no LSP server handles {path.suffix or path.name} files")
        if not await srv.ensure_started():
            self._publish()
            raise LspUnavailable(f'LSP server "{srv.spec.name}" could not start: {srv.last_error or srv.state}')
        self._publish()
        try:
            await srv.sync_document(path, force_change=False)
            return await srv.request(method, params)
        except asyncio.TimeoutError as exc:
            raise LspUnavailable(f'LSP server "{srv.spec.name}" did not answer {method} '
                                 f"within {srv.spec.config.request_timeout} ms") from exc
        except LspResponseError as exc:
            raise LspUnavailable(f'LSP server "{srv.spec.name}" returned an error: {exc.message}') from exc
        except LspClosedError as exc:
            raise LspUnavailable(f'LSP server "{srv.spec.name}" stopped: {exc}') from exc

    async def query_workspace(self, method: str, params: Mapping[str, object]) -> list[tuple[str, object]]:
        if self._closed:
            raise LspUnavailable("LSP servers are shut down")
        return await self._call(self._query_workspace(method, dict(params)))

    async def _query_workspace(self, method: str, params: dict[str, object]) -> list[tuple[str, object]]:
        servers = [s for s in self._servers.values() if s.state == "running"]
        if not servers:
            for s in self._servers.values():
                if s.spec.languages and await s.ensure_started():
                    servers = [s]
                    break
        self._publish()
        if not servers:
            raise LspUnavailable("no LSP server could start")
        out: list[tuple[str, object]] = []
        for s in servers:
            try:
                out.append((s.spec.name, await s.request(method, params)))
            except (asyncio.TimeoutError, LspResponseError, LspClosedError) as exc:
                out.append((s.spec.name, LspUnavailable(f'LSP server "{s.spec.name}" failed: {exc or "timeout"}')))
        return out

    # ---- teardown ----
    def shutdown(self) -> None:
        """Stop every server (shutdown, exit, kill), then the loop thread. Sync,
        idempotent, bounded by 2 * max(shutdownTimeout) + 6 s."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            loop, thread = self._loop, self._thread
        self._owner = {}
        if loop is None:
            return
        budget = max((2 * s.spec.config.shutdown_timeout for s in list(self._servers.values())), default=0) / 1000 + 6
        try:
            asyncio.run_coroutine_threadsafe(self._stop_all(), loop).result(timeout=budget)
        except Exception as exc:  # noqa: BLE001 - teardown is best effort
            logger.warning("LSP shutdown incomplete: {}", exc)
        loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(timeout=2)
        if not loop.is_running():
            loop.close()
        with contextlib.suppress(Exception):
            atexit.unregister(self.shutdown)

    async def _stop_all(self) -> None:
        await asyncio.gather(*(s.stop() for s in self._servers.values()), *self._tasks,
                             return_exceptions=True)
        self._publish()
```

  - `ziro/lsp/__init__.py`: add `from ziro.lsp.manager import LspManager` and `__all__ = ["LspManager"]`.
- [x] **Step 4: Run** `uv run pytest tests/test_lsp_format.py tests/test_lsp_manager.py tests/test_lsp_server.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(lsp): LspManager on a dedicated loop thread with capped diagnostics` (trailer).

### Task 7: The read-only `lsp:*` tools

**Files:**
- Create: `packages/ziro-core/src/ziro/lsp/tools.py`
- Modify: `packages/ziro-core/src/ziro/lsp/__init__.py` (export `make_lsp_tools`)
- Test: `tests/test_lsp_tools.py`

**Interfaces:**
- Consumes: Task 6 (`LspManager.query`, `query_workspace`, `resolve`, `workspace`, `LspUnavailable`, formatters); PR 2 `CC_TOOL_MAP["LSP"]` contains `"lsp:*"`.
- Produces: `ziro.lsp.tools.make_lsp_tools(manager: LspManager) -> list[BaseTool]` (seven async `StructuredTool`s named `definition`, `references`, `hover`, `document_symbols`, `workspace_symbols`, `implementation`, `call_hierarchy`); `structure_result(method: str, raw: object) -> object`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_lsp_tools.py
import asyncio

import pytest

from tests.lsp_support import _lsp_isolated_home, fake_spec, read_log  # noqa: F401
from ziro.lsp import LspManager
from ziro.lsp.tools import make_lsp_tools


def _tools(tmp_path, monkeypatch, **cfg):
    import ziro.fs.tools as fst

    monkeypatch.setattr(fst, "WORKSPACE_ROOT", tmp_path)
    (tmp_path / "m.py").write_text("def target():\n    return 1\n", encoding="utf-8")
    m = LspManager(workspace=tmp_path)
    m.configure([fake_spec(tmp_path, **cfg)])
    return m, {t.name: t for t in make_lsp_tools(m)}


@pytest.fixture
def lsp(tmp_path, monkeypatch):
    m, tools = _tools(tmp_path, monkeypatch)
    yield tools
    m.shutdown()


def _call(tool, **args) -> str:
    return asyncio.run(tool.ainvoke(args))


def test_tool_names(lsp):
    assert sorted(lsp) == ["call_hierarchy", "definition", "document_symbols", "hover",
                           "implementation", "references", "workspace_symbols"]


def test_definition(lsp):
    assert _call(lsp["definition"], file="m.py", line=1, character=5) == "m.py:1:5  def target():"


def test_references(lsp):
    assert _call(lsp["references"], file="m.py", line=1, character=5).splitlines() == [
        "m.py:1:5  def target():", "m.py:2:1  return 1"]


def test_hover_sends_zero_based_position(lsp):
    assert _call(lsp["hover"], file="m.py", line=2, character=3) == "fake hover at 1:2"


def test_document_symbols(lsp):
    assert _call(lsp["document_symbols"], file="m.py") == "Class FakeClass  L1\n  Method method  L2"


def test_workspace_symbols(lsp):
    assert _call(lsp["workspace_symbols"], query="tar") == "Function tar_sym  sym.py:3:1"


def test_implementation(lsp):
    assert _call(lsp["implementation"], file="m.py", line=1, character=5) == "m.py:3:1"


def test_call_hierarchy(lsp):
    assert _call(lsp["call_hierarchy"], file="m.py", line=1, character=5) == (
        "Call hierarchy for Function target (m.py:1:1)\nIncoming:\n  <- Function caller  m.py:4:1"
        "\nOutgoing:\n  -> Function callee  m.py:6:1")


def test_error_results(lsp, tmp_path):
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    assert _call(lsp["hover"], file="notes.txt", line=1, character=1) == "[error: no LSP server handles .txt files]"
    assert _call(lsp["hover"], file="m.py", line=0, character=1) == "[error: line and character are 1-based]"
    assert _call(lsp["hover"], file="../outside.py", line=1, character=1).startswith("[refused: path escapes project root")


def test_request_timeout_sends_cancel(tmp_path, monkeypatch):
    m, tools = _tools(tmp_path, monkeypatch, mode="hang_hover", requestTimeout=300)
    try:
        assert _call(tools["hover"], file="m.py", line=1, character=1) == (
            '[error: LSP server "fake" did not answer textDocument/hover within 300 ms]')
        assert any(e.get("method") == "$/cancelRequest" for e in read_log(tmp_path))
    finally:
        m.shutdown()


def test_server_that_cannot_start(tmp_path, monkeypatch):
    m, tools = _tools(tmp_path, monkeypatch, mode="slow_initialize", startupTimeout=200, maxRestarts=0)
    try:
        assert _call(tools["definition"], file="m.py", line=1, character=1) == (
            '[error: LSP server "fake" could not start: no initialize answer within 200 ms]')
    finally:
        m.shutdown()


def test_cc_tool_map_points_at_lsp_namespace():
    from ziro.plugins.tool_map import CC_TOOL_MAP

    assert "lsp:*" in CC_TOOL_MAP["LSP"]
```

- [x] **Step 2: Run** `uv run pytest tests/test_lsp_tools.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.lsp.tools'`.
- [x] **Step 3: Implement** `ziro/lsp/tools.py`:

```python
"""The read-only ``lsp`` tool namespace (CC's LSP tool, spec D57). Positions are
1-based; results are compact text; failures are ``[error: ...]`` text."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from langchain_core.tools import BaseTool, StructuredTool
from lsprotocol import types
from lsprotocol.converters import get_converter
from pydantic import BaseModel, Field

from ziro.lsp import format as fmt
from ziro.lsp.manager import LspManager, LspUnavailable
from ziro.lsp.uris import path_to_uri

_CONVERTER = get_converter()
_INCOMING = types.CALL_HIERARCHY_INCOMING_CALLS
_OUTGOING = types.CALL_HIERARCHY_OUTGOING_CALLS


def structure_result(method: str, raw: object) -> object:
    response_cls = types.METHOD_TO_TYPES[method][1]
    if response_cls is None:
        return raw
    return _CONVERTER.structure({"jsonrpc": "2.0", "id": 0, "result": raw}, response_cls).result


class _Position(BaseModel):
    file: str = Field(description="File path, relative to the project root or absolute.")
    line: int = Field(description="1-based line number, as read_file shows it.")
    character: int = Field(description="1-based column (UTF-16 units; the character count on ASCII lines).")


class _File(BaseModel):
    file: str = Field(description="File path, relative to the project root or absolute.")


class _Query(BaseModel):
    query: str = Field(description="Symbol name or fragment to search for across the project.")


def make_lsp_tools(manager: LspManager) -> list[BaseTool]:
    ws = manager.workspace

    def _position(target: Path, line: int, character: int) -> dict[str, object]:
        # ponytail: character is passed as the UTF-16 offset with no code-point
        # conversion; exact on ASCII lines, off by a few on astral characters.
        return {"textDocument": {"uri": path_to_uri(target)},
                "position": {"line": line - 1, "character": character - 1}}

    async def _ask(target: Path, method: str, params: dict[str, object],
                   render: Callable[[object], str]) -> str:
        try:
            raw = await manager.query(target, method, params)
        except LspUnavailable as exc:
            return f"[error: {exc}]"
        try:
            result = structure_result(method, raw)
        except Exception:  # noqa: BLE001
            return f"[error: the LSP server sent a malformed {method} result]"
        return render(result)

    async def _at(method: str, file: str, line: int, character: int,
                  render: Callable[[object], str], extra: dict[str, object] | None = None) -> str:
        if line < 1 or character < 1:
            return "[error: line and character are 1-based]"
        target, reason = manager.resolve(file)
        if target is None:
            return reason
        return await _ask(target, method, {**_position(target, line, character), **(extra or {})}, render)

    async def definition(file: str, line: int, character: int) -> str:
        return await _at(types.TEXT_DOCUMENT_DEFINITION, file, line, character,
                         lambda r: fmt.format_locations(r, ws, "No definition found."))

    async def references(file: str, line: int, character: int) -> str:
        return await _at(types.TEXT_DOCUMENT_REFERENCES, file, line, character,
                         lambda r: fmt.format_locations(r, ws, "No references found."),
                         {"context": {"includeDeclaration": True}})

    async def hover(file: str, line: int, character: int) -> str:
        return await _at(types.TEXT_DOCUMENT_HOVER, file, line, character, fmt.format_hover)

    async def implementation(file: str, line: int, character: int) -> str:
        return await _at(types.TEXT_DOCUMENT_IMPLEMENTATION, file, line, character,
                         lambda r: fmt.format_locations(r, ws, "No implementation found."))

    async def document_symbols(file: str) -> str:
        target, reason = manager.resolve(file)
        if target is None:
            return reason
        return await _ask(target, types.TEXT_DOCUMENT_DOCUMENT_SYMBOL,
                          {"textDocument": {"uri": path_to_uri(target)}}, fmt.format_document_symbols)

    async def workspace_symbols(query: str) -> str:
        try:
            answers = await manager.query_workspace(types.WORKSPACE_SYMBOL, {"query": query})
        except LspUnavailable as exc:
            return f"[error: {exc}]"
        rows: list[str] = []
        for name, raw in answers:
            if isinstance(raw, LspUnavailable):
                rows.append(f"[error: {raw}]")
                continue
            try:
                rows += fmt.workspace_symbol_rows(structure_result(types.WORKSPACE_SYMBOL, raw), ws)
            except Exception:  # noqa: BLE001
                rows.append(f'[error: LSP server "{name}" sent a malformed workspace/symbol result]')
        return fmt.capped(rows, fmt.MAX_LOCATIONS) or "No symbols found."

    async def call_hierarchy(file: str, line: int, character: int) -> str:
        if line < 1 or character < 1:
            return "[error: line and character are 1-based]"
        target, reason = manager.resolve(file)
        if target is None:
            return reason
        try:
            prepared = structure_result(types.TEXT_DOCUMENT_PREPARE_CALL_HIERARCHY, await manager.query(
                target, types.TEXT_DOCUMENT_PREPARE_CALL_HIERARCHY, _position(target, line, character)))
            if not isinstance(prepared, (list, tuple)) or not prepared:
                return "No call hierarchy item at that position."
            item = prepared[0]
            if not isinstance(item, types.CallHierarchyItem):
                return "No call hierarchy item at that position."
            arg = {"item": _CONVERTER.unstructure(item)}
            incoming = structure_result(_INCOMING, await manager.query(target, _INCOMING, arg))
            outgoing = structure_result(_OUTGOING, await manager.query(target, _OUTGOING, arg))
        except LspUnavailable as exc:
            return f"[error: {exc}]"
        except Exception:  # noqa: BLE001
            return "[error: the LSP server sent a malformed call hierarchy result]"
        return fmt.format_call_hierarchy(item, incoming, outgoing, ws)

    def _tool(fn: Callable[..., object], schema: type[BaseModel], description: str) -> BaseTool:
        return StructuredTool.from_function(coroutine=fn, name=fn.__name__, args_schema=schema,
                                            description=description)

    pos = "line and character are 1-based."
    return [
        _tool(definition, _Position, f"Find where the symbol at a position is defined, using the project's language server (LSP). Read-only. {pos} Returns path:line:column rows with the source line."),
        _tool(references, _Position, f"List every reference to the symbol at a position, including its declaration (LSP). Read-only. {pos}"),
        _tool(hover, _Position, f"Show type information and documentation for the symbol at a position (LSP). Read-only. {pos}"),
        _tool(implementation, _Position, f"Find the implementations of the interface or abstract symbol at a position (LSP). Read-only. {pos}"),
        _tool(document_symbols, _File, "List the classes, functions and other symbols defined in a file, as an indented outline with line numbers (LSP). Read-only."),
        _tool(workspace_symbols, _Query, "Search symbols by name across the whole project (LSP). Read-only."),
        _tool(call_hierarchy, _Position, f"Show the callers (incoming) and callees (outgoing) of the function at a position (LSP). Read-only. {pos}"),
    ]
```

  (`StructuredTool.from_function(coroutine=..., func=None)` builds an async-only tool; `dynamic_tool_node` calls `ainvoke`.) In `ziro/lsp/__init__.py` add `from ziro.lsp.tools import make_lsp_tools` and extend `__all__`.
- [x] **Step 4: Run** the same command. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(lsp): read-only lsp tool namespace (definition, references, hover, symbols, calls)` (trailer).

### Task 8: Graph seam (diagnostics after edits, prewarm on reads, child config)

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py` (new module-level `_LSP_EDIT_TOOLS`, `_LSP_EDIT_OK`, `_lsp_after_tool`; edit inside `make_dynamic_tool_node.dynamic_tool_node`), `packages/ziro-core/src/ziro/subagents/orchestrator.py` (`run_subagent`, the `child_config` literal)
- Test: `tests/test_lsp_node_seam.py`

**Interfaces:**
- Consumes: Task 6 (`LspManager.resolve`, `prewarm`, `diagnostics_after_edit`); configurable key `lsp_manager` (set in Task 9); PR 3's `post_tool` block in `dynamic_tool_node` (PR 3 Task 11: capped tool text, then `pre_context` / `post_context`).
- Produces: `async def _lsp_after_tool(config: RunnableConfig, qname: str, args: Mapping[str, object], text: str) -> str` in `ziro/graph/nodes.py`; child `configurable["lsp_manager"]` copied from the parent when present.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_lsp_node_seam.py
import asyncio
from pathlib import Path

from langchain_core.messages import AIMessage


class _StubLsp:
    def __init__(self, block="LSP diagnostics:\nerror a.py:1:1 boom", fail=False):
        self.block, self.fail = block, fail
        self.edited: list[Path] = []
        self.warmed: list[Path] = []

    def resolve(self, path: str):
        from ziro.fs.models import FsConfig
        from ziro.fs.tools import resolve_project_path

        if path.startswith("tmp://"):
            return None, "[refused: tmp:// files have no LSP server]"
        return resolve_project_path(path, FsConfig())

    def prewarm(self, path: Path) -> None:
        self.warmed.append(path)

    async def diagnostics_after_edit(self, path: Path) -> str:
        self.edited.append(path)
        if self.fail:
            raise RuntimeError("boom")
        return self.block


def _node(tmp_path, monkeypatch):
    import ziro.fs.tools as fst
    from ziro.fs.models import FsConfig
    from ziro.fs.tools import make_fs_tools, make_fs_write_tools
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.tools.registry import ToolRegistry

    monkeypatch.setattr(fst, "WORKSPACE_ROOT", tmp_path)
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    reg, cfg = ToolRegistry(), FsConfig()
    reads, writes = make_fs_tools(cfg), make_fs_write_tools(cfg)
    for t in reads:
        reg.register(t, "fs")
    for t in writes:
        reg.register(t, "fs_write")
    return make_dynamic_tool_node(reads + writes, [], reg)


def _call(node, name, args, lsp):
    ai = AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": "c1"}])
    cfg = {"configurable": {"user_id": "u", "thread_id": "t"}}
    if lsp is not None:
        cfg["configurable"]["lsp_manager"] = lsp
    out = asyncio.run(node({"messages": [ai], "active_tools": []}, cfg))
    return out["messages"][0].content


def test_successful_write_gets_diagnostics_appended(tmp_path, monkeypatch):
    node, lsp = _node(tmp_path, monkeypatch), _StubLsp()
    text = _call(node, "write_file", {"path": "a.py", "content": "x\n"}, lsp)
    assert text == "[wrote 2 bytes to a.py]\n\nLSP diagnostics:\nerror a.py:1:1 boom"
    assert lsp.edited == [(tmp_path / "a.py").resolve()]


def test_successful_edit_gets_diagnostics_appended(tmp_path, monkeypatch):
    node, lsp = _node(tmp_path, monkeypatch), _StubLsp()
    (tmp_path / "a.py").write_text("x\n", encoding="utf-8")
    text = _call(node, "edit_file", {"path": "a.py", "old": "x", "new": "y"}, lsp)
    assert text.startswith("[edited a.py") and text.endswith("error a.py:1:1 boom")


def test_failed_edit_gets_nothing(tmp_path, monkeypatch):
    node, lsp = _node(tmp_path, monkeypatch), _StubLsp()
    assert _call(node, "edit_file", {"path": "nope.py", "old": "x", "new": "y"}, lsp) == "[error: no such file: nope.py]"
    assert lsp.edited == []


def test_scratch_write_skips_lsp(tmp_path, monkeypatch):
    node, lsp = _node(tmp_path, monkeypatch), _StubLsp()
    assert "LSP diagnostics" not in _call(node, "write_file", {"path": "tmp://s.py", "content": "x"}, lsp)
    assert lsp.edited == []


def test_empty_block_and_no_manager_leave_result_unchanged(tmp_path, monkeypatch):
    node = _node(tmp_path, monkeypatch)
    assert _call(node, "write_file", {"path": "a.py", "content": "x\n"}, _StubLsp(block="")) == "[wrote 2 bytes to a.py]"
    assert _call(node, "write_file", {"path": "b.py", "content": "x\n"}, None) == "[wrote 2 bytes to b.py]"


def test_lsp_failure_never_fails_the_tool(tmp_path, monkeypatch):
    node = _node(tmp_path, monkeypatch)
    assert _call(node, "write_file", {"path": "a.py", "content": "x\n"}, _StubLsp(fail=True)) == "[wrote 2 bytes to a.py]"


def test_read_file_only_prewarms(tmp_path, monkeypatch):
    node, lsp = _node(tmp_path, monkeypatch), _StubLsp()
    (tmp_path / "a.py").write_text("x\n", encoding="utf-8")
    assert "LSP" not in _call(node, "read_file", {"path": "a.py"}, lsp)
    assert lsp.warmed == [(tmp_path / "a.py").resolve()] and lsp.edited == []


async def test_child_config_carries_lsp_manager(monkeypatch):
    from tests.test_subagents import _config, _FakeChildGraph, _policy, _spawn_ctx
    from ziro.subagents import orchestrator

    fake = _FakeChildGraph()
    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: fake)
    sentinel = object()
    config = _config(thread_id="parent")
    config["configurable"]["lsp_manager"] = sentinel
    await orchestrator.run_subagent("researcher", "task", state={"subagent_runs": []}, config=config,
                                    spawn_ctx=_spawn_ctx(), policy=_policy())
    assert fake.calls[0][1]["configurable"]["lsp_manager"] is sentinel
    fake2 = _FakeChildGraph()
    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: fake2)
    await orchestrator.run_subagent("researcher", "task", state={"subagent_runs": []},
                                    config=_config(thread_id="parent"), spawn_ctx=_spawn_ctx(), policy=_policy())
    assert "lsp_manager" not in fake2.calls[0][1]["configurable"]
```

- [x] **Step 2: Run** `uv run pytest tests/test_lsp_node_seam.py -q -p no:cacheprovider`. Expected: FAIL; `test_successful_write_gets_diagnostics_appended` gets `'[wrote 2 bytes to a.py]'` (no block), and the child test raises `KeyError: 'lsp_manager'`.
- [x] **Step 3: Implement.**
  - `ziro/graph/nodes.py`, module level (next to `_cap_tool_text`):

```python
# PR 8 (spec D57): the fs_write tools never raise; success is their result prefix
# (ziro/fs/tools.py::make_fs_write_tools), and the node drops ToolMessage.status.
_LSP_EDIT_TOOLS = frozenset({"fs_write:write_file", "fs_write:edit_file"})
_LSP_EDIT_OK = ("[wrote ", "[edited ")


async def _lsp_after_tool(
    config: RunnableConfig, qname: str, args: Mapping[str, object], text: str,
) -> str:
    """After a successful write or edit, the owning LSP server's errors and warnings
    for that file (an ``LSP diagnostics:`` block); after a successful read, warm
    that file's server. ``""`` when there is no LSP manager, no owning server or
    nothing to report. Never raises: an LSP failure must not fail the tool call."""
    manager = cast("LspManager | None", (config.get("configurable") or {}).get("lsp_manager"))
    path = args.get("path")
    if manager is None or not isinstance(path, str):
        return ""
    try:
        if qname == "fs:read_file" and not text.startswith("["):
            target, _ = manager.resolve(path)
            if target is not None:
                manager.prewarm(target)
        elif qname in _LSP_EDIT_TOOLS and text.startswith(_LSP_EDIT_OK):
            target, _ = manager.resolve(path)
            if target is not None:
                return await manager.diagnostics_after_edit(target)
    except Exception as exc:  # noqa: BLE001
        logger.warning("LSP after {} skipped: {}", qname, exc)
    return ""
```

    Add `from typing import cast` and `from collections.abc import Mapping` if absent, and under `if TYPE_CHECKING:` `from ziro.lsp.manager import LspManager` (add the `TYPE_CHECKING` block if the module has none). The stub in the tests satisfies the same three methods; `cast` keeps mypy concrete without a Protocol.
  - In `dynamic_tool_node`, the success branch after PR 3's `post_tool` hook builds the message text as `_cap_tool_text(_tool_content_text(raw), max_tool_message_tokens)` and then appends PR 3's `"\n\n" + pre_context` and `"\n\n" + post_context` when non-empty (PR 3 Task 11; `raw` already carries any `updatedToolOutput`). Keep the capped tool text in a variable, run the success check on that variable (hook contexts never decide success), and append the LSP block last:

```python
                capped = _cap_tool_text(_tool_content_text(raw), max_tool_message_tokens)
                lsp_block = await _lsp_after_tool(config, qname, args, capped)
                text = capped  # PR 3's pre_context / post_context appends follow here, unchanged
                ...
                if lsp_block:
                    text = f"{text}\n\n{lsp_block}"
                out_messages.append(ToolMessage(text, tool_call_id=call_id))
```

    Keep every other keyword PR 3 added to that `ToolMessage(...)` call. `qname` and `args` are the variables already resolved earlier in the loop (`args` is the post-`pre_tool` value).
  - `ziro/subagents/orchestrator.py::run_subagent`, in the `child_config["configurable"]` literal, after the `workspace` line: `**({"lsp_manager": cfg["lsp_manager"]} if cfg.get("lsp_manager") is not None else {}),`.
- [x] **Step 4: Run** `uv run pytest tests/test_lsp_node_seam.py tests/test_hooks.py tests/test_nodes.py tests/test_subagents.py tests/test_git_guard.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(lsp): append LSP diagnostics to successful write and edit results` (trailer).

### Task 9: Session wiring (TurnRunner, ChatSession, plugin hot-load)

**Files:**
- Create: `packages/ziro-core/src/ziro/lsp/wiring.py`
- Modify: `packages/ziro-core/src/ziro/lsp/__init__.py` (export `sync_session_lsp`), `packages/ziro-core/src/ziro/runtime/runner.py` (`TurnRunner.__init__`, `_build_config`, `_rebuild`, new `_resync_plugin_lsp`, `_resync_plugin_mcp`, `session`), `packages/ziro-cli/src/ziro_cli/commands/session.py` (`ChatSession` field, `_make_config`, `rebuild_for_agent`, new `_resync_plugin_lsp`, `_resync_plugin_mcp`), `packages/ziro-cli/src/ziro_cli/commands/builtins.py` (`_plugin_hotload_coro`)
- Test: `tests/test_lsp_wiring.py`

**Interfaces:**
- Consumes: Tasks 4, 6, 7; `ziro.plugins.discovery.effective_active_ids`; `ToolRegistry.register` / `unregister_namespace` / `namespaces`.
- Produces:
  - `ziro.lsp.wiring.sync_session_lsp(manager: LspManager | None, registry: ToolRegistry, *, thread_id: str | None, gate: PluginConfig | None, headless: bool, workspace: Path, fs_cfg: FsConfig | None) -> LspManager | None`: builds specs with `plugin_lsp_servers(headless=headless, active_ids=effective_active_ids(thread_id, gate=gate), workspace=workspace)`; returns `None` (and creates nothing) when there is no manager and no spec; else creates the manager when there is none, `configure(specs)`, unregisters namespace `lsp`, and registers `make_lsp_tools(manager)` under `lsp` when `manager.has_servers()`. Never raises (logs a warning and returns the manager it was given).
  - `TurnRunner.lsp_manager: LspManager | None`, `TurnRunner._resync_plugin_lsp() -> None`; `ChatSession.lsp_manager`, `ChatSession._resync_plugin_lsp() -> None`; configurable key `lsp_manager` in both configs.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_lsp_wiring.py
from types import SimpleNamespace

from tests.lsp_support import _lsp_isolated_home, fake_spec  # noqa: F401
from tests.test_at_refs_integration import _llm, _sandbox  # noqa: F401  (autouse fixture)
import ziro.lsp.wiring as w
from ziro.tools.registry import ToolRegistry

_SEVEN = ["lsp:call_hierarchy", "lsp:definition", "lsp:document_symbols", "lsp:hover",
          "lsp:implementation", "lsp:references", "lsp:workspace_symbols"]


def _sync(manager, reg, tmp_path, **kw):
    return w.sync_session_lsp(manager, reg, thread_id="t", gate=None, headless=False,
                              workspace=tmp_path, fs_cfg=None, **kw)


def test_no_specs_is_zero_cost(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "plugin_lsp_servers", lambda **kw: [])
    reg = ToolRegistry()
    assert _sync(None, reg, tmp_path) is None and "lsp" not in reg.namespaces()


def test_registers_tools_then_unregisters_when_gone(tmp_path, monkeypatch):
    specs = [fake_spec(tmp_path)]
    monkeypatch.setattr(w, "plugin_lsp_servers", lambda **kw: list(specs))
    reg = ToolRegistry()
    m = _sync(None, reg, tmp_path)
    try:
        assert m is not None
        assert sorted(d.qualified_name for d in reg.all_descriptors() if d.namespace == "lsp") == _SEVEN
        specs.clear()
        assert _sync(m, reg, tmp_path) is m
        assert "lsp" not in reg.namespaces() and m.status() == ()
    finally:
        m.shutdown()


def test_passes_gate_headless_and_active_ids(tmp_path, monkeypatch):
    seen: dict = {}
    monkeypatch.setattr(w, "plugin_lsp_servers", lambda **kw: seen.update(kw) or [])
    monkeypatch.setattr(w, "effective_active_ids", lambda tid, gate=None: {"local/x"} if tid == "t" else set())
    w.sync_session_lsp(None, ToolRegistry(), thread_id="t", gate=None, headless=True,
                       workspace=tmp_path, fs_cfg=None)
    assert seen == {"headless": True, "active_ids": {"local/x"}, "workspace": tmp_path}


def test_never_raises(tmp_path, monkeypatch):
    def boom(**kw):
        raise RuntimeError("bad registry")

    monkeypatch.setattr(w, "plugin_lsp_servers", boom)
    assert _sync(None, ToolRegistry(), tmp_path) is None


def test_runner_config_carries_lsp_manager(monkeypatch):
    from tests.test_runner import _make_runner

    r = _make_runner(monkeypatch)
    assert "lsp_manager" not in r._build_config()["configurable"]
    sentinel = object()
    r.lsp_manager = sentinel
    assert r._build_config()["configurable"]["lsp_manager"] is sentinel


async def test_runner_resync_reconciles_lsp(monkeypatch):
    from tests.test_runner import _make_runner

    r = _make_runner(monkeypatch)
    calls: list = []
    monkeypatch.setattr("ziro.lsp.sync_session_lsp", lambda mgr, reg, **kw: calls.append(kw) or "MGR")
    r._registry = ToolRegistry()
    await r._resync_plugin_mcp()
    assert r.lsp_manager == "MGR" and calls[0]["thread_id"] == "t"


async def test_session_teardown_shuts_lsp_down():
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.store.memory import InMemoryStore

    from ziro.profiles.spec_profile import SpecProfile
    from ziro.runtime.runner import TurnRunner
    from ziro.spec import AgentSpec

    shut: list = []
    runner = TurnRunner("alice", agent=None, thread_id=None, interactive=False,
                        profile=SpecProfile(AgentSpec(name="t", system_prompt="s")),
                        model="claude-sonnet-5-5", llm=_llm(), store=InMemoryStore(), checkpointer=MemorySaver())
    async with runner.session():
        assert runner.lsp_manager is None  # no LSP plugins: nothing built
        runner.lsp_manager = SimpleNamespace(shutdown=lambda: shut.append(1))
    assert shut == [1]


def test_chat_session_config_and_resync(monkeypatch):
    import asyncio

    from tests.test_commands import make_session

    s = make_session()
    sentinel = object()
    s.lsp_manager = sentinel
    assert s._make_config()["configurable"]["lsp_manager"] is sentinel
    calls: list = []
    monkeypatch.setattr("ziro.lsp.sync_session_lsp", lambda mgr, reg, **kw: calls.append(kw) or "MGR")
    s.tool_registry = ToolRegistry()
    asyncio.run(s._resync_plugin_mcp())
    assert s.lsp_manager == "MGR" and calls[0]["headless"] is False


def test_plugin_hotload_resyncs_lsp(monkeypatch):
    import asyncio

    import ziro.skills.loader as loader
    from ziro_cli.commands.builtins import _plugin_hotload_coro

    monkeypatch.setattr(loader, "reindex_skills", lambda **kw: {})
    hits: list = []
    session = SimpleNamespace(mcp_manager=None, profile=None, commands=None,
                              _resync_plugin_lsp=lambda: hits.append(1))
    asyncio.run(_plugin_hotload_coro(session, SimpleNamespace(print=lambda *a, **k: None)))
    assert hits == [1]
```

- [x] **Step 2: Run** `uv run pytest tests/test_lsp_wiring.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.lsp.wiring'`.
- [x] **Step 3: Implement.**
  - `ziro/lsp/wiring.py`:

```python
"""One reconcile entry point for a session's LSP servers and the ``lsp:*`` tools
(TurnRunner, ChatSession, the plugin hot-load)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from ziro.lsp.config import plugin_lsp_servers
from ziro.lsp.manager import LspManager
from ziro.lsp.tools import make_lsp_tools
from ziro.plugins.discovery import effective_active_ids

if TYPE_CHECKING:
    from ziro.fs.models import FsConfig
    from ziro.spec import PluginConfig
    from ziro.tools.registry import ToolRegistry


def sync_session_lsp(
    manager: LspManager | None,
    registry: "ToolRegistry",
    *,
    thread_id: str | None,
    gate: "PluginConfig | None",
    headless: bool,
    workspace: Path,
    fs_cfg: "FsConfig | None",
) -> LspManager | None:
    """Reconcile the LSP servers with the thread's trusted, active plugins and
    (un)register the read-only ``lsp:*`` tools to match. Zero cost (no manager,
    no thread) when no plugin declares a usable server. Never raises."""
    try:
        specs = plugin_lsp_servers(headless=headless, active_ids=effective_active_ids(thread_id, gate=gate),
                                   workspace=workspace)
        if manager is None and not specs:
            registry.unregister_namespace("lsp")
            return None
        if manager is None:
            manager = LspManager(workspace=workspace, fs_cfg=fs_cfg)
        manager.configure(specs)
        registry.unregister_namespace("lsp")
        if manager.has_servers():
            for tool in make_lsp_tools(manager):
                registry.register(tool, "lsp")
    except Exception as exc:  # noqa: BLE001 - LSP is optional; never break a build
        logger.warning("LSP setup skipped: {}", exc)
    return manager
```

    `ziro/lsp/__init__.py`: add `from ziro.lsp.wiring import sync_session_lsp` and extend `__all__` to `["LspManager", "make_lsp_tools", "sync_session_lsp"]`. Check import order for cycles: `ziro.lsp.wiring` imports `ziro.plugins.discovery` at module level; `discovery` must not import `ziro.lsp` (it does not).
  - `ziro/runtime/runner.py`:
    - `TurnRunner.__init__`: before `self._config = self._build_config()` add `self.lsp_manager: "LspManager | None" = None  # PR 8: plugin LSP servers (ziro/lsp/)` with `LspManager` imported under `TYPE_CHECKING`.
    - `_build_config`: after the `"plugin_gate"` entry is built (before the mode block), add `lsp = getattr(self, "lsp_manager", None)` and `if lsp is not None: cfg["configurable"]["lsp_manager"] = lsp`.
    - `_rebuild`: right after `registry = build_local_registry(self._store, profile=self.profile)`, add:

```python
        # PR 8: plugin LSP servers + the read-only lsp:* tools. One manager per
        # session, reconciled on every rebuild (an unchanged server keeps running).
        from ziro.lsp import sync_session_lsp

        self.lsp_manager = sync_session_lsp(
            self.lsp_manager, registry, thread_id=self.thread_id, gate=self.plugin_gate,
            headless=self._build_config()["configurable"].get("plugins_headless", True) is not False,  # D66
            workspace=resolve_workspace_root(), fs_cfg=self.fs_cfg)
```

    - New method next to `_resync_plugin_mcp`:

```python
    def _resync_plugin_lsp(self) -> None:
        """Reconcile LSP servers to THIS thread's active plugin set (thread switch,
        plugin toggle, hot-load). Best-effort, defensive for config-only stubs."""
        registry = getattr(self, "_registry", None)
        if registry is None:
            return
        from ziro.lsp import sync_session_lsp

        self.lsp_manager = sync_session_lsp(
            getattr(self, "lsp_manager", None), registry, thread_id=self.thread_id,
            gate=getattr(self, "plugin_gate", None),
            headless=self._build_config()["configurable"].get("plugins_headless", True) is not False,  # D66
            workspace=resolve_workspace_root(), fs_cfg=getattr(self, "fs_cfg", None))
        self._config = self._build_config()
```

    - `_resync_plugin_mcp`: make `self._resync_plugin_lsp()` its first statement (before the `if mgr is None or prof is None: return` early return).
    - `session()`: in the `finally` block, after the `close_all_bash_sessions()` / `close_all_subagent_bg()` try block and before `await self._cancel_mcp_task()`, add:

```python
                if self.lsp_manager is not None:
                    try:
                        await asyncio.to_thread(self.lsp_manager.shutdown)
                    except Exception:  # noqa: BLE001 - never raise during teardown
                        pass
```

  - `ziro_cli/commands/session.py` (`ChatSession`):
    - Field after `mcp_manager`: `lsp_manager: "LspManager | None" = None` (`LspManager` imported under the existing `TYPE_CHECKING` block from `ziro.lsp.manager`).
    - `_make_config`: after building `cfg`, `if self.lsp_manager is not None: cfg["configurable"]["lsp_manager"] = self.lsp_manager`.
    - `rebuild_for_agent`: right after `self.tool_registry = build_local_registry(self.store, profile=profile)`, call `self._resync_plugin_lsp()` (the following `_bind_graph()` rebuilds `self.config`).
    - New method:

```python
    def _resync_plugin_lsp(self) -> None:
        """PR 8: reconcile plugin LSP servers + lsp:* tools for this thread. Headless is
        PR 2's run-config key (D66; False for the REPL); the manager's atexit hook stops
        the servers."""
        if self.tool_registry is None:
            return
        from ziro.core.paths import resolve_workspace_root
        from ziro.lsp import sync_session_lsp

        loader = getattr(self.profile, "load_fs_config", None)
        self.lsp_manager = sync_session_lsp(
            self.lsp_manager, self.tool_registry, thread_id=self.thread_id, gate=self.plugin_gate,
            headless=self._make_config()["configurable"].get("plugins_headless", True) is not False,  # D66
            workspace=resolve_workspace_root(), fs_cfg=loader() if loader else None)
```

    - `_resync_plugin_mcp`: its first two statements become `self._resync_plugin_lsp()` and `self.config = self._make_config()` (before the `mgr is None` early return), so the new manager rides the config.
  - `ziro_cli/commands/builtins.py::_plugin_hotload_coro._do`: after the MCP `if mgr is not None and prof is not None:` block and before the prompt-macro block, add:

```python
        resync_lsp = getattr(session, "_resync_plugin_lsp", None)
        if callable(resync_lsp):
            try:
                resync_lsp()  # PR 8: newly trusted/enabled plugins' LSP servers + lsp:* tools
            except Exception:  # noqa: BLE001
                pass
```

- [x] **Step 4: Run** `uv run pytest tests/test_lsp_wiring.py tests/test_runner.py tests/test_commands.py tests/test_at_refs_integration.py tests/test_session_coupling.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(lsp): wire LspManager into TUI, -p and REPL sessions with teardown` (trailer).

### Task 10: `/lsp` command and the TUI badge

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/commands/builtins.py` (`SAFE_WHILE_BUSY_COMMANDS`, new `_lsp_command_text`, `_lsp`, `register_builtins`), `packages/ziro-cli/src/ziro_cli/tui/messages.py` (new `LspChanged`), `packages/ziro-cli/src/ziro_cli/tui/store.py` (`UIStore.lsp_servers`), `packages/ziro-cli/src/ziro_cli/tui/widgets.py` (`SidePane._bind_store`, `SidePane.update_state`), `packages/ziro-cli/src/ziro_cli/tui/app.py` (import `LspChanged`, `on_lsp_changed`, `_refresh_lsp_badge`, calls in `_refresh_plugin_sidebar` and `_finalize_turn`)
- Test: `tests/test_lsp_command.py`

**Interfaces:**
- Consumes: Task 6 `LspManager.status()` / `LspServerStatus`; Task 9 `lsp_manager` attribute on `TurnRunner` and `ChatSession`.
- Produces: `/lsp [server]` (registry command, category `tools`, in `SAFE_WHILE_BUSY_COMMANDS`); `_lsp_command_text(manager: LspManager | None, arg: str) -> str`; `LspChanged(servers: list[tuple[str, str]])`; `UIStore.lsp_servers: reactive[list]`; `SidePane.update_state(todos, active_tools, active_plugins=(), lsp_servers=())`; `ZiroTUI._refresh_lsp_badge() -> None`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_lsp_command.py
from types import SimpleNamespace

from ziro.lsp.manager import LspServerStatus
from ziro_cli.commands.builtins import SAFE_WHILE_BUSY_COMMANDS, _lsp_command_text


def _st(**kw):
    base = dict(label="pyright-lsp:pyright", plugin_id="claude-plugins-official/pyright-lsp", name="pyright",
                state="running", restarts=0, max_restarts=3, extensions=(".py", ".pyi"),
                command="pyright-langserver", pid=42, last_error="", stderr_tail=())
    return LspServerStatus(**{**base, **kw})


class _Mgr:
    def __init__(self, *statuses):
        self._s = statuses

    def status(self):
        return self._s


def test_no_manager_or_no_servers():
    msg = "No LSP servers. They come from trusted, active plugins that declare lspServers."
    assert _lsp_command_text(None, "") == msg and _lsp_command_text(_Mgr(), "") == msg


def test_table_and_detail():
    m = _Mgr(_st(), _st(label="ts:typescript", name="typescript", state="missing", pid=None, extensions=(),
                        command="typescript-language-server",
                        last_error='Executable not found in $PATH: "typescript-language-server"'))
    assert _lsp_command_text(m, "").splitlines() == [
        "LSP servers:",
        "  pyright-lsp:pyright  running  restarts 0/3  .py .pyi",
        "  ts:typescript  missing  restarts 0/3  (no files)"]
    detail = _lsp_command_text(m, "typescript")
    assert detail.splitlines()[0] == "ts:typescript  (missing, restarts 0/3)"
    assert 'last error: Executable not found in $PATH: "typescript-language-server"' in detail
    assert _lsp_command_text(m, "nope") == "Unknown LSP server: nope"


def test_registered_and_safe_while_busy():
    from ziro_cli.commands.builtins import register_builtins
    from ziro_cli.commands.registry import CommandRegistry

    r = CommandRegistry()
    register_builtins(r)
    assert r.get("lsp") is not None and r.get("lsp").category == "tools"
    assert "lsp" in SAFE_WHILE_BUSY_COMMANDS


def test_sidepane_lsp_section_only_when_servers_exist():
    from ziro_cli.tui.widgets import SidePane

    pane = SidePane()
    pane.update = lambda text: setattr(pane, "last_text", text)
    pane.update_state([], [], [])
    assert "LSP" not in pane.last_text
    pane.update_state([], [], [], [("pyright-lsp:pyright", "running"), ("ts:typescript", "failed")])
    assert "LSP" in pane.last_text and "pyright-lsp:pyright" in pane.last_text and "failed" in pane.last_text


def test_refresh_lsp_badge_posts_states():
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.messages import LspChanged

    posted: list = []
    app = SimpleNamespace(runner=SimpleNamespace(lsp_manager=_Mgr(_st())), post_message=posted.append)
    ZiroTUI._refresh_lsp_badge(app)
    assert isinstance(posted[0], LspChanged) and posted[0].servers == [("pyright-lsp:pyright", "running")]
    app2 = SimpleNamespace(runner=None, post_message=posted.append)
    ZiroTUI._refresh_lsp_badge(app2)
    assert posted[1].servers == []
```

- [x] **Step 2: Run** `uv run pytest tests/test_lsp_command.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name '_lsp_command_text'`.
- [x] **Step 3: Implement.**
  - `builtins.py`: add `"lsp"` to `SAFE_WHILE_BUSY_COMMANDS`. Under `TYPE_CHECKING` import `from ziro.lsp.manager import LspManager`. After `_mcp`:

```python
def _lsp_command_text(manager: "LspManager | None", arg: str) -> str:
    """Pure text for ``/lsp`` (unit-testable): the session's plugin LSP servers,
    or one server's detail (plugin, command, files, pid, last error, stderr)."""
    statuses = manager.status() if manager is not None else ()
    if not statuses:
        return "No LSP servers. They come from trusted, active plugins that declare lspServers."
    name = arg.strip()
    if not name:
        rows = ["LSP servers:"]
        for s in statuses:
            rows.append(f"  {s.label}  {s.state}  restarts {s.restarts}/{s.max_restarts}  "
                        f"{' '.join(s.extensions) or '(no files)'}")
        return "\n".join(rows)
    st = next((s for s in statuses if name in (s.label, s.name)), None)
    if st is None:
        return f"Unknown LSP server: {name}"
    lines = [f"{st.label}  ({st.state}, restarts {st.restarts}/{st.max_restarts})",
             f"  plugin: {st.plugin_id}", f"  command: {st.command}",
             f"  files: {' '.join(st.extensions) or '(none)'}"]
    if st.pid:
        lines.append(f"  pid: {st.pid}")
    if st.last_error:
        lines.append(f"  last error: {st.last_error}")
    if st.stderr_tail:
        lines += ["  stderr (last lines):", *(f"    {line}" for line in st.stderr_tail[-10:])]
    return "\n".join(lines)


def _lsp(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/lsp [server]: list plugin LSP servers (state, restarts, files). Read-only."""
    console.print(_lsp_command_text(getattr(session, "lsp_manager", None), arg), markup=False)
    return CommandResult()
```

    In `register_builtins`, after the `mcp` registration: `registry.register(Command("lsp", "Show plugin LSP servers (state, restarts).", _lsp, usage="/lsp [server]", category="tools"))`.
  - `messages.py`, after `PluginsChanged`:

```python
class LspChanged(Message):
    """Plugin LSP server states changed (pushed at attach, plugin refresh points
    and turn end; never from the LSP thread)."""

    def __init__(self, *, servers: list[tuple[str, str]]) -> None:
        self.servers = servers
        super().__init__()
```

  - `store.py`: after `active_plugins`, `lsp_servers: reactive[list] = reactive(list)  # (label, state) of plugin LSP servers -> SidePane`.
  - `widgets.py` `SidePane`: `_repaint` passes `list(store.lsp_servers)` as the fourth argument and adds `self.watch(store, "lsp_servers", _repaint, init=False)`. `update_state` gains `lsp_servers: "Sequence[tuple[str, str]]" = ()` and, after the "Active plugins" block and before `text = ...`:

```python
        if lsp_servers:
            colors = {"running": p.secondary, "starting": p.primary, "crashed": p.error,
                      "failed": p.error, "missing": p.error}
            lines += ["", f"[b][{p.secondary}]LSP[/{p.secondary}][/b]"]
            for label, state in lsp_servers:
                color = colors.get(state)
                badge = f"[{color}]{state}[/{color}]" if color else f"[dim]{state}[/dim]"
                lines.append(f"  [dim]-[/dim] {label}  {badge}")
```

  - `app.py`: add `LspChanged` to the `from ziro_cli.tui.messages import (...)` list. Next to `on_plugins_changed`: `def on_lsp_changed(self, msg: LspChanged) -> None: self.store.lsp_servers = msg.servers`. New method next to `_refresh_plugin_sidebar`:

```python
    def _refresh_lsp_badge(self) -> None:
        """Post the plugin LSP servers' states to the store (SidePane badge). Reads a
        thread-safe snapshot; best-effort, never breaks the UI."""
        servers: list[tuple[str, str]] = []
        try:
            mgr = getattr(self.runner, "lsp_manager", None)
            if mgr is not None:
                servers = [(s.label, s.state) for s in mgr.status()]
        except Exception:  # noqa: BLE001
            servers = []
        self.post_message(LspChanged(servers=servers))
```

    Call `self._refresh_lsp_badge()` as the last statement of `_refresh_plugin_sidebar` and as the last statement of `_finalize_turn`.
- [x] **Step 4: Run** `uv run pytest tests/test_lsp_command.py tests/test_sidepane_plugins.py tests/test_commands.py tests/test_tui.py tests/test_tui_theme.py tests/test_themes.py -q -p no:cacheprovider`. Expected: PASS. On Linux also `uv run pytest tests/test_tui_snapshots.py -q -p no:cacheprovider`: PASS unchanged (no fixture has an LSP server). `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(lsp): /lsp command and TUI side-pane LSP badge` (trailer).

### Task 11 (optional, live): real `pyright-langserver` acceptance

Not a pytest test and not committed code. It may read the real installed plugins (outside pytest only).

- [x] **Step 1:** `command -v pyright-langserver || npm i -g pyright`; then `command -v pyright-langserver`. If it is still absent, write "pyright acceptance not run: pyright-langserver unavailable; manual follow-up" into `.nightly/pr8-live.txt`, skip to Task 12.
- [x] **Step 2:** Run (no trust is recorded; the spec is built directly, so the user's trust decisions are untouched):

```bash
uv run python - <<'EOF' | tee .nightly/pr8-live.txt
import asyncio, tempfile
from pathlib import Path
from ziro.lsp.config import build_spec
from ziro.lsp.manager import LspManager
from ziro.plugins.models import Plugin

ws = Path(tempfile.mkdtemp())
(ws / "bad.py").write_text('x: int = "s"\n', encoding="utf-8")
raw = {"command": "pyright-langserver", "args": ["--stdio"], "extensionToLanguage": {".py": "python", ".pyi": "python"}}
spec, notes = build_spec(Plugin(id="claude-plugins-official/pyright-lsp", name="pyright-lsp", origin="claude-code"), ws, "pyright", raw, workspace=ws)
assert spec is not None and not spec.missing, notes
m = LspManager(workspace=ws)
m.configure([spec])
async def main():
    assert await m.ensure_for(ws / "bad.py")
    print(await m.diagnostics_after_edit(ws / "bad.py"))
try:
    asyncio.run(main())
finally:
    m.shutdown()
print("status:", [(s.label, s.state) for s in m.status()])
EOF
```

  Expected: an `LSP diagnostics:` block with an `error bad.py:1:10 ...` line naming the `int` assignment (pyright `reportAssignmentType`), then `status: [('pyright-lsp:pyright', 'stopped')]`. If the block is empty, re-run once (a cold pyright can exceed the 2,000 ms window); a second empty result is recorded as a finding in the PR body, not fixed here.
- [x] **Step 3:** If the machine has the real pyright-lsp plugin installed (`~/.claude/plugins`), also record `uv run python -c "from ziro.plugins import discovery; r = discovery.reload_registry(); print([(p.id, [c.name for c in p.components if c.kind == 'lsp_server']) for p in r.plugins() if any(c.kind == 'lsp_server' for c in p.components)])"` in `.nightly/pr8-live.txt` (shows PR 1 surfaces the real plugins' LSP components). Manual follow-up for the PR body: trust pyright-lsp in the TUI, ask the agent to write a Python file with a type error, confirm the `LSP diagnostics:` lines in the same turn and the `/lsp` row.

### Task 12: Gates, AGENTS.md, push and PR

**Files:** `AGENTS.md`; fixes only where a gate fails inside this plan's changes.

- [x] **Step 1:** `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider 2>&1 | tee .nightly/pr8-suite.log`; `grep -E "^(FAILED|ERROR) " .nightly/pr8-suite.log | sed 's/ - .*//' | sort > .nightly/pr8-failures.txt`; `comm -13 .nightly/baseline-failures.txt .nightly/pr8-failures.txt` prints nothing.
- [x] **Step 2:** `uv run mypy .`: `Success: no issues found`; `git diff <PR 8 start commit> -- packages | grep -n "^+.*\bAny\b"` prints nothing.
- [x] **Step 3:** `uv run ziro schema --check` exits 0 (no config model changed, so no `--write`; if `--check` reports drift, run `uv run ziro schema --write`, inspect, commit the regenerated `apps/web/public/schemas/v1/*.schema.json`).
- [x] **Step 4:** `python scripts/plugins_cc_scan.py --json > .nightly/scan-pr8.json`; `diff .nightly/scan-pr7.json .nightly/scan-pr8.json` (outside pytest; the diff goes into the PR body).
- [x] **Step 5: AGENTS.md.**
  - "Tools available to the LLM" table, after the `write_file`/`edit_file` row: `| lsp:definition / references / hover / document_symbols / workspace_symbols / implementation / call_hierarchy | Deferred (lsp) | Read-only code intelligence from trusted plugin LSP servers; registered only when a server owns an extension |`.
  - "Plugins - Track J" section, new bullet after "Trust": `- **LSP (PR 8, ziro/lsp/)**: trusted, active plugins' lspServers run as stdio servers on the LspManager's own ziro-lsp loop thread (lsprotocol types + a small JSON-RPC client; 64 KiB header / 32 MiB body caps; non-protocol stdout = crash; lazy restart up to maxRestarts). After a successful write_file/edit_file, dynamic_tool_node appends up to 20 errors/warnings (4,000 chars) as "LSP diagnostics:" lines (2,000 ms wait). First registered server owns an extension. /lsp lists servers; the TUI side pane shows a badge. Servers never inherit stdio. Shut down in TurnRunner.session() teardown (REPL: atexit).`
  - "Key modules" table row: `| ziro/lsp/ | Plugin LSP client: LspManager (ensure_for / diagnostics_after_edit / shutdown), make_lsp_tools, sync_session_lsp |`.
  - No em-dashes in the added text.
- [x] **Step 6:** `uv run pytest tests/test_cli_readme_sync.py -q -p no:cacheprovider` (README untouched, so PASS) and commit `docs(agents): document the plugin LSP client` (trailer) with AGENTS.md and this plan's ticked boxes.
- [x] **Step 7: Review gate** (runbook "Review gate"): one code-review subagent and one security-review subagent over `git diff feat/plugins-cc-7-validator...HEAD` (process spawn and its trust gate, stdio never inherited, the JSON-RPC caps, user-config values reaching only the child, shutdown bounds, nothing written to stdout or stderr from the graph or `ziro-lsp` thread). Fix every finding rated important or higher (with a test for a behavior bug), re-run Steps 1 to 3; lower findings go to the PR body under "Known follow-ups". Run note: per-task reviews (Opus, Sonnet), then a PR-level Opus security review and Sonnet code review; 8 fix batches (`.nightly/pr8-fixbatch{1..8}.md`) closed every critical and important finding; live pyright acceptance passed and was re-run on HEAD `f101c75` (gates: 7693 passed, mypy clean, schema up to date, snapshots green). PR 8 implementation and reviews ran on Claude Max; this closing step ran on the Alt account because Max access was disabled by the organisation at the time.
- [x] **Step 8: Run log.** Append the PR 8 entry to `docs/superpowers/plans/2026-10-18-plugins-cc-log.md` (tasks, commits, decisions, deviations, gate results, review findings, scan before/after, Task 11 outcome) and commit it with the ticked plan: `docs(nightly): PR 8 log` (trailer). Optional, not a gate: `uv run pytest tests/e2e -m e2e -q -p no:cacheprovider` once, result recorded in the log and the PR body.
- [ ] **Step 9: Push and PR.** `git push -u origin feat/plugins-cc-8-lsp`. Write `.nightly/pr8-body.md` with: summary (D57, D72, D73, D83, D97 in one paragraph; D97: the `lsp:*` tools are original scope), the "Decisions made where the spec is open" list from this plan (numbers and one line each), the impact scan before/after (`.nightly/scan-pr7.json`, `.nightly/scan-pr8.json`), gate results (suite counts, mypy, schema check), review findings fixed and "Known follow-ups", Task 11 output (`.nightly/pr8-live.txt`) or the manual follow-up line, manual follow-ups (TUI turn with trusted pyright-lsp; UI badge check), then the line `🤖 Generated with [Claude Code](https://claude.com/claude-code)`. Then `gh pr create --base feat/plugins-cc-7-validator --head feat/plugins-cc-8-lsp --title "feat(plugins-cc): PR 8 LSP client (ziro/lsp, diagnostics after edits, lsp tools)" --body-file .nightly/pr8-body.md`. `gh` acts as the account the operator configured (runbook); the run never reads or prints a token. Never merge, never force-push, never push to `feat/plugins-cc-parity` or `master`.
- [ ] **Step 10: Final log section.** Add the PR 8 URL to its log entry, then append the final section the runbook asks for: all eight PR URLs in merge order and the user's merge procedure from spec section 9 (bottom-up squash merges, retarget PR k+1 to `feat/plugins-cc-parity`, `git rebase --onto feat/plugins-cc-parity <PR k branch> <PR k+1 branch>`). Commit `docs(nightly): PR 8 URL and run summary` (trailer) and push it to the same branch.
